"""Opens a filled-in email in your pinned Gmail app (Chrome, already signed in). open_compose() never sends.

Exception: send_now() presses Gmail's Send for the e-mails the lab sends by itself (follow-ups, updates and
first contacts under outreach_policy.json; user 2026-12-02: the taskbar Gmail is the one that is signed in, use
it for the automation). It reads the compose window through Windows UI Automation, presses Send only when
the recipient, the subject and the body are exactly the ones it was given, and reports "sent" only when Gmail
said so. No keys are typed, so it does not need the window in front.

  * Uses the same Chrome (and profile) as the "Gmail" shortcut pinned to the taskbar, so there is no
    separate browser profile and no extra sign-in.
  * To / Subject / Body come in through Gmail's compose link.
  * The PDF is put on the clipboard as a file and pasted into the message once the compose window is
    ready (Ctrl+V). Keys are only sent when that new Gmail window is in front; otherwise you press
    Ctrl+V yourself. You read it and press Send.

  python gmail_app.py --test     compose a test email to yourself with the BSD report attached

Standard library + ctypes only, so the desktop .exe can run it in-process.
"""
import base64
import ctypes
import ctypes.wintypes as wintypes
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import outreach  # noqa: E402

PINNED_GMAIL = (
    Path(os.environ.get("APPDATA", ""))
    / "Microsoft" / "Internet Explorer" / "Quick Launch" / "User Pinned" / "TaskBar" / "Gmail.lnk"
)
CHROME_CANDIDATES = [
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
]
WINDOW_WAIT_S = 30
EDITOR_SETTLE_S = 3.0
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TITLE = "Millennium Dashboard"

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32


def _message(text, warn=False):
    flags = 0x30 if warn else 0x40
    user32.MessageBoxW(None, text, TITLE, flags | 0x40000)


def _pinned_shortcut():
    """(target exe, extra profile args) of the pinned Gmail shortcut, or (None, [])."""
    if not PINNED_GMAIL.exists():
        return None, []
    script = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:GMAIL_LNK); "
        "$s.TargetPath; $s.Arguments"
    )
    try:
        output = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=NO_WINDOW,
            env={**os.environ, "GMAIL_LNK": str(PINNED_GMAIL)},
        ).stdout.splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return None, []
    target = Path(output[0].strip()) if output and output[0].strip() else None
    arguments = output[1] if len(output) > 1 else ""
    profile = [part for part in arguments.split() if part.startswith("--profile-directory")]
    return target, profile


# Chrome lends its page tree to UI Automation only after it notices a reader is asking, and on a busy PC a
# fresh Gmail window often never showed it inside a read's wait (2026-12-28: "the page is not readable yet").
# With this flag every Gmail window the lab opens is readable from the first second.
ACCESSIBILITY_FLAG = "--force-renderer-accessibility"


def chrome_command():
    """The pinned Gmail shortcut's Chrome (plus its profile args) with its page tree kept readable."""
    target, profile = _pinned_shortcut()
    if target and target.exists():
        return [str(target)] + profile + [ACCESSIBILITY_FLAG]
    for candidate in CHROME_CANDIDATES:
        if candidate.exists():
            return [str(candidate), ACCESSIBILITY_FLAG]
    return None


def _copy_file_to_clipboard(path):
    result = subprocess.run(
        ["powershell", "-NoProfile", "-STA", "-Command", "Set-Clipboard -LiteralPath $env:CLIP_FILE"],
        capture_output=True,
        timeout=20,
        creationflags=NO_WINDOW,
        env={**os.environ, "CLIP_FILE": str(path)},
    )
    return result.returncode == 0


def _process_name(hwnd):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        buffer = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buffer))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return Path(buffer.value).name.lower()
        return ""
    finally:
        kernel32.CloseHandle(handle)


def _title(hwnd):
    length = user32.GetWindowTextLengthW(hwnd)
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    return buffer.value


def _chrome_windows():
    found = {}
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def collect(hwnd, _):
        if user32.IsWindowVisible(hwnd) and _process_name(hwnd) == "chrome.exe":
            found[hwnd] = _title(hwnd)
        return True

    user32.EnumWindows(callback_type(collect), 0)
    return found


def _wait_for_compose_window(before):
    deadline = time.time() + WINDOW_WAIT_S
    while time.time() < deadline:
        for hwnd, title in _chrome_windows().items():
            if hwnd not in before and "gmail" in title.lower():
                return hwnd
        time.sleep(0.5)
    return None


def _press_ctrl_v():
    vk_control, vk_v, key_up = 0x11, 0x56, 0x2
    user32.keybd_event(vk_control, 0, 0, 0)
    user32.keybd_event(vk_v, 0, 0, 0)
    user32.keybd_event(vk_v, 0, key_up, 0)
    user32.keybd_event(vk_control, 0, key_up, 0)


def _bring_to_front(hwnd):
    """Windows only lets the active app move focus; a tap of Alt lifts that lock for this call."""
    vk_menu, key_up = 0x12, 0x2
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.keybd_event(vk_menu, 0, 0, 0)
    user32.SetForegroundWindow(hwnd)
    user32.keybd_event(vk_menu, 0, key_up, 0)


def _paste_attachment(hwnd):
    """Ctrl+V into the compose window, only if it is the window in front."""
    time.sleep(EDITOR_SETTLE_S)
    _bring_to_front(hwnd)
    time.sleep(0.4)
    if user32.GetForegroundWindow() != hwnd:
        return False
    _press_ctrl_v()
    return True


def open_compose(to, subject, body, attachment=None, wait=False):
    """Open the email in the Gmail app. Runs in a background thread unless wait=True."""
    command = chrome_command()
    if command is None:
        return False

    def run():
        attachment_path = Path(attachment) if attachment else None
        has_file = bool(attachment_path and attachment_path.exists())
        clipboard_ok = has_file and _copy_file_to_clipboard(attachment_path)
        before = _chrome_windows()
        subprocess.Popen(command + ["--app=" + outreach.gmail_compose_url(to, subject, body)])
        if not has_file:
            return
        hwnd = _wait_for_compose_window(before)
        pasted = bool(hwnd and clipboard_ok and _paste_attachment(hwnd))
        if not pasted:
            note = (
                "The PDF is on your clipboard: click into the message and press Ctrl+V."
                if clipboard_ok
                else f"Attach the PDF yourself:\n{attachment_path}"
            )
            _message("Gmail is open with the email filled in.\n\n" + note)

    if wait:
        run()
    else:
        threading.Thread(target=run, daemon=False).start()
    return True


# ------------------------------------------------------------------ sending without the user
SEND_LOAD_WAIT_S = 120
SEND_CONFIRM_WAIT_S = 40
FOCUS_WAIT_S = 3
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = -1
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
WM_CLOSE, WM_SYSCOMMAND, SC_MINIMIZE = 0x0010, 0x0112, 0xF020

# Reads one Gmail compose window through UI Automation and, if asked, presses Send. Its last line is the
# answer: READY, SENT: <how Gmail confirmed>, NOT_READY: <window title>, MISMATCH: <what>, NOT_CONFIRMED.
# It prints PRESSING just before it presses Send and PRESSED right after, so a check that dies at or after
# the press is never read as "not sent".
PRESS_SEND_SCRIPT = r"""
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$element_type = [System.Windows.Automation.AutomationElement]
$descendants = [System.Windows.Automation.TreeScope]::Descendants
$everything = [System.Windows.Automation.Condition]::TrueCondition
$document_condition = New-Object System.Windows.Automation.PropertyCondition(
    $element_type::ControlTypeProperty, [System.Windows.Automation.ControlType]::Document)

function Squash([string]$text) {
    return (($text -replace "\s+", " ").Trim())
}

function Read-Value($element) {
    $pattern = $null
    if ($element.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$pattern)) {
        return $pattern.Current.Value
    }
    return ""
}

function Read-Compose([IntPtr]$handle) {
    $window = $element_type::FromHandle($handle)
    $found = @{ title = $window.Current.Name; before_subject = @(); addresses = @()
                subject = $null; body = $null; send = $null }
    $document = $window.FindFirst($descendants, $document_condition)
    if (-not $document) { return $found }
    foreach ($element in $document.FindAll($descendants, $everything)) {
        $type = $element.Current.ControlType.ProgrammaticName
        $name = $element.Current.Name
        if ($type -eq "ControlType.Edit" -and $name -eq "Subject") { $found.subject = $element; continue }
        if ($type -eq "ControlType.Edit" -and $name -eq "Message Body") { $found.body = $element; continue }
        if ($type -eq "ControlType.Button" -and $name -like "Send*" -and -not $found.send) { $found.send = $element; continue }
        if (-not $found.subject -and $name) { $found.before_subject += $name }
    }
    # the recipients are the e-mail addresses shown above the Subject field
    $found.addresses = @($found.before_subject |
        ForEach-Object { [regex]::Matches($_.ToLower(), "[^\s<>()""',;]+@[^\s<>()""',;]+") } |
        ForEach-Object { $_.Value } | Sort-Object -Unique)
    return $found
}

$handle = [IntPtr][int64]$env:GMAIL_HWND
$account = $env:GMAIL_ACCOUNT.ToLower()
$to = $env:GMAIL_TO.ToLower()
$compose = $null
$deadline = (Get-Date).AddSeconds([int]$env:GMAIL_LOAD_WAIT_S)
while ((Get-Date) -lt $deadline) {
    try { $compose = Read-Compose $handle } catch { $compose = $null }
    # Gmail fills the fields one after another: wait until the recipient and the body are in as well
    if ($compose -and $compose.subject -and $compose.body -and $compose.send -and
        $compose.addresses.Count -gt 0 -and (Read-Value $compose.body)) { break }
    Start-Sleep -Milliseconds 700
}
if (-not $compose) { "NOT_READY: the Gmail window is gone"; exit 0 }
if (-not ($compose.subject -and $compose.body -and $compose.send)) { "NOT_READY: " + $compose.title; exit 0 }
if (-not ($compose.title -like "Compose Mail*" -and $compose.title.ToLower().Contains($account))) {
    "NOT_READY: " + $compose.title; exit 0
}

if ((Read-Value $compose.subject) -cne $env:GMAIL_SUBJECT) { "MISMATCH: subject"; exit 0 }
if ((Squash (Read-Value $compose.body)) -cne (Squash $env:GMAIL_BODY)) { "MISMATCH: body"; exit 0 }
if ($compose.addresses.Count -ne 1 -or $compose.addresses[0] -ne $to) {
    "MISMATCH: recipients " + ($compose.addresses -join " "); exit 0
}

if ($env:GMAIL_PRESS_SEND -ne "1") { "READY"; exit 0 }

$send_button = $compose.send.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
"PRESSING"
$send_button.Invoke()
"PRESSED"
$deadline = (Get-Date).AddSeconds([int]$env:GMAIL_SEND_WAIT_S)
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 500
    try {
        $window = $element_type::FromHandle($handle)
        $document = $window.FindFirst($descendants, $document_condition)
    } catch { "SENT: Gmail closed the compose window"; exit 0 }
    if (-not $document) { continue }
    foreach ($element in $document.FindAll($descendants, $everything)) {
        if ($element.Current.Name -like "Message sent*") { "SENT: Gmail said Message sent"; exit 0 }
    }
}
"NOT_CONFIRMED"
"""


def _ask_compose_window(hwnd, to, subject, body, press):
    """Runs PRESS_SEND_SCRIPT on one compose window and returns its one-line answer."""
    environment = {
        **os.environ,
        "GMAIL_HWND": str(hwnd),
        "GMAIL_ACCOUNT": outreach.GMAIL_ACCOUNT,
        "GMAIL_TO": to,
        "GMAIL_SUBJECT": subject,
        "GMAIL_BODY": body,
        "GMAIL_PRESS_SEND": "1" if press else "0",
        "GMAIL_LOAD_WAIT_S": str(SEND_LOAD_WAIT_S),
        "GMAIL_SEND_WAIT_S": str(SEND_CONFIRM_WAIT_S),
    }
    encoded = base64.b64encode(PRESS_SEND_SCRIPT.encode("utf-16-le")).decode("ascii")  # one block: an error stops it
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
            capture_output=True,
            text=True,
            timeout=SEND_LOAD_WAIT_S + SEND_CONFIRM_WAIT_S + 60,
            creationflags=NO_WINDOW,
            env=environment,
        )
    except subprocess.TimeoutExpired:
        return "NOT_CONFIRMED: the check did not finish"  # Send may have been pressed
    except OSError as error:
        return f"NOT_READY: the check could not start ({error})"
    return _answer(result.stdout, result.stderr)


def _answer(stdout, stderr=""):
    """The script's last line; a script that stopped after pressing Send counts as pressed, not as unsent."""
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    if not lines:
        return "NOT_READY: the check gave no answer " + " ".join(stderr.split())[:200]
    if lines[-1] in ("PRESSING", "PRESSED"):
        return "NOT_CONFIRMED: the check stopped after pressing Send"
    return lines[-1]


def _show_without_keyboard(hwnd):
    """Keeps the compose window on screen and gives the keyboard back to the window you were typing in.

    Gmail finishes loading only in a window that can be seen (a covered or minimised one stays on its
    loading screen), so the window is put on top of the others. Chrome makes a new window the active one a
    moment after creating it. Asking the window to minimise itself hands the keyboard back to the window
    before it (Windows refuses a plain "activate that one" from a program that is not in front); it is then
    shown again without being activated. No key is typed."""
    deadline = time.time() + FOCUS_WAIT_S
    while time.time() < deadline and user32.GetForegroundWindow() != hwnd:
        time.sleep(0.1)
    if user32.GetForegroundWindow() == hwnd:
        user32.PostMessageW(hwnd, WM_SYSCOMMAND, SC_MINIMIZE, 0)
        deadline = time.time() + FOCUS_WAIT_S
        while time.time() < deadline and not user32.IsIconic(hwnd):
            time.sleep(0.1)
        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
    user32.SetWindowPos(
        wintypes.HWND(hwnd), wintypes.HWND(HWND_TOPMOST), 0, 0, 0, 0, SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
    )


def send_now(to, subject, body, press=True):
    """Sends one e-mail from the pinned Gmail app and returns (sent, note).

    sent is True only when Gmail itself confirmed the send. The note starts with SENT, NOT_READY (Chrome is
    missing, Gmail did not load or is signed out: nothing was pressed), MISMATCH (the window did not show
    exactly this recipient, subject and body: nothing was pressed) or NOT_CONFIRMED (Send was pressed and
    Gmail did not confirm: do not send it a second time). press=False checks the window and stops (READY).
    """
    command = chrome_command()
    if command is None:
        return False, "NOT_READY: Chrome was not found"
    if not outreach.GMAIL_ACCOUNT:
        return False, "NOT_READY: no Gmail address in the settings, so the window cannot be checked"
    before = _chrome_windows()
    subprocess.Popen(command + ["--app=" + outreach.gmail_compose_url(to, subject, body)])
    hwnd = _wait_for_compose_window(before)
    if hwnd is None:
        return False, "NOT_READY: no Gmail window opened"
    _show_without_keyboard(hwnd)
    note = _ask_compose_window(hwnd, to, subject, body, press)
    if note.startswith("NOT_READY") and user32.IsWindow(hwnd):
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)  # a sign-in or error page, not a draft
    return note.startswith("SENT"), note


def main():
    if "--test" in sys.argv:
        from settings import EMAIL

        report = HERE.parent / "bsd_project" / "report" / "Murmuration_amplitude_report.pdf"
        opened = open_compose(
            EMAIL,
            "Test: Gmail app compose with attachment",
            "Test from gmail_app.py. Delete me; nothing was sent.\n",
            report,
            wait=True,
        )
        print("opened" if opened else "Chrome / pinned Gmail app not found")


if __name__ == "__main__":
    main()
