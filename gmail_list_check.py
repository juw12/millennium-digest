"""Looks for replies in the pinned Gmail app (Chrome on the taskbar) when the Edge helper is signed out.

gmail_inbox.py calls check() when its own browser, the Edge helper profile, is signed out. This check
reads only the result LIST of a Gmail search, through Windows UI Automation, in the Chrome that the
taskbar "Gmail" shortcut uses and that is already signed in.

What one check does:
  * one search for mail FROM the watched contacts: one Gmail window on top for about 10 seconds;
  * a row that was not seen before is a reply. One more search per contact finds whose it is. The ledger
    entry becomes "replied" (so no follow-up goes to someone who answered), the dashboard shows it and a
    notice e-mail goes to you;
  * the new reply is then opened once and read (read_reply), so gmail_inbox.py can save its text and queue
    the answer as the full check does. Gmail shows the e-mail as read after that; the notice e-mail to you
    carries its text.
What it cannot do (the full check after the Edge sign-in does these): notice e-mails you sent by hand,
save drafts inside a thread, read arXiv's mail.

Safety rules. On 2026-12-03 a conversation that had been left open showed an old draft in its reply box,
and that draft was sent. So this check
  * opens search pages, and from one only the conversation of a reply that is new; never a conversation
    whose row shows a draft, never a compose window; a conversation that shows a reply box is not read;
  * presses nothing in Gmail except the link of that one row, and types no key;
  * always closes the window it opened, also after an error.

    python gmail_list_check.py     look now and print what would be reported; changes nothing

Standard library + ctypes only.
"""
import base64
import ctypes
import ctypes.wintypes as wintypes
import datetime as dt
import hashlib
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gmail_app  # noqa: E402
import history  # noqa: E402
import outreach  # noqa: E402

GMAIL = "https://mail.google.com/mail/u/0/"
LOG = HERE / "gmail_inbox.log"
SEARCH_DAYS = 180
LOAD_WAIT_S = 45
CLOSE_WAIT_S = 5
NUDGE_EVERY_S = 2.0
ADDRESSES_PER_SEARCH = 12
READ_TRIES = 3  # checks that try to open a new reply before it stays "first words only"
SEARCH_TRIES = 3  # windows per search: one slow or half-loaded Gmail window must not fail the check
RETRY_PAUSE_S = 2
ROW_WORDS = 60  # this much of a row's first words finds the row again
NOTICE_TEXT = 4000  # characters of a reply in the notice e-mail
WATCHED_STATES = {"drafted", "sent", "replied"}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
# the date cell of a row: "07:51", "7:51 PM", "6 Nov", "Nov 6", "6 Nov 2025", "06/11/2025"; Gmail puts
# notes such as "has attachment," in front of it
ROW_DATE = re.compile(
    r"^(?:.*, ?)?(\d{1,2}:\d{2}(?:\s?[AaPp][Mm])?|\d{1,2} [A-Za-z]{3}(?: \d{4})?|[A-Za-z]{3} \d{1,2}(?:, \d{4})?"
    r"|\d{1,2}/\d{1,2}/\d{2,4})$"
)

# Reads one Gmail search window. First line: ROWS, EMPTY, SIGNED_OUT, NOT_SEARCH: <address> (the window
# shows something other than a search, so it is not ours) or NOT_READY: <window title>. After ROWS, one
# "ROW | <text>" line per list row. It presses nothing.
READ_LIST_SCRIPT = r"""
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$element_type = [System.Windows.Automation.AutomationElement]
$descendants = [System.Windows.Automation.TreeScope]::Descendants
$everything = [System.Windows.Automation.Condition]::TrueCondition
$document_condition = New-Object System.Windows.Automation.PropertyCondition(
    $element_type::ControlTypeProperty, [System.Windows.Automation.ControlType]::Document)
$address_condition = New-Object System.Windows.Automation.PropertyCondition(
    $element_type::NameProperty, "Address and search bar")

$handle = [IntPtr][int64]$env:GMAIL_HWND
$account = $env:GMAIL_ACCOUNT.ToLower()
$deadline = (Get-Date).AddSeconds([int]$env:GMAIL_LOAD_WAIT_S)
$title = ""
$problem = ""
$rows_before = -1
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 900
    try { $window = $element_type::FromHandle($handle) } catch { "NOT_READY: the Gmail window is gone"; exit 0 }
    $rows = @()
    $empty = $false
    try {
        $title = $window.Current.Name
        $bar = $window.FindFirst($descendants, $address_condition)
        if ($bar) {
            $pattern = $null
            $address = ""
            if ($bar.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$pattern)) {
                $address = $pattern.Current.Value
            }
            if ($address -like "*accounts.google.com*") { "SIGNED_OUT"; exit 0 }
            if ($address -and $address -notlike "*#search/*") { "NOT_SEARCH: " + $address; exit 0 }
        }
        $document = $window.FindFirst($descendants, $document_condition)
        if (-not $document) { $problem = "the page is not readable yet"; continue }
        foreach ($element in $document.FindAll($descendants, $everything)) {
            try {  # Gmail swaps parts of the page all the time: an element that is gone is skipped
                $name = $element.Current.Name
                $type = $element.Current.ControlType.ProgrammaticName
            } catch { continue }
            if (-not $name) { continue }
            if ($name -like "No messages matched your search*") { $empty = $true }
            if ($type -eq "ControlType.DataItem") { $rows += (($name -replace "\s+", " ").Trim()) }
        }
    } catch { $problem = $_.Exception.Message; continue }
    # only a finished search page of the lab's own account counts
    if (-not ($title -like "Search results*" -and $title.ToLower().Contains($account))) {
        $problem = "not a search page of " + $account
        continue
    }
    $problem = "the list did not settle"
    if ($empty -and $rows.Count -eq 0) { "EMPTY"; exit 0 }
    if ($rows.Count -gt 0 -and $rows.Count -eq $rows_before) {
        "ROWS"
        $rows | Sort-Object -Unique | ForEach-Object { "ROW | " + $_ }
        exit 0
    }
    $rows_before = $rows.Count
}
"NOT_READY: " + $title + " (" + $problem + ")"
"""

# Opens the conversation of one row of a Gmail search page and prints what the conversation shows. The row
# is the one whose text contains GMAIL_ROW_WORDS (the first row when that is empty). First line: OPENED,
# DRAFT (the row or the conversation shows a draft: nothing was read), SIGNED_OUT, NOT_SEARCH: <address>
# or NOT_READY: <window title>. After OPENED: "TITLE | <window title>", then one "EL | <type> | <text>"
# line per element, in page order. The only thing it presses is the link of that row.
OPEN_REPLY_SCRIPT = r"""
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$element_type = [System.Windows.Automation.AutomationElement]
$control_type = [System.Windows.Automation.ControlType]
$descendants = [System.Windows.Automation.TreeScope]::Descendants
$everything = [System.Windows.Automation.Condition]::TrueCondition
$walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
$document_condition = New-Object System.Windows.Automation.PropertyCondition(
    $element_type::ControlTypeProperty, $control_type::Document)
$checkbox_condition = New-Object System.Windows.Automation.PropertyCondition(
    $element_type::ControlTypeProperty, $control_type::CheckBox)
$link_condition = New-Object System.Windows.Automation.PropertyCondition(
    $element_type::ControlTypeProperty, $control_type::Hyperlink)
$address_condition = New-Object System.Windows.Automation.PropertyCondition(
    $element_type::NameProperty, "Address and search bar")

function Squash([string]$text) {
    return (($text -replace "\s+", " ").Trim())
}

$handle = [IntPtr][int64]$env:GMAIL_HWND
$account = $env:GMAIL_ACCOUNT.ToLower()
$words = Squash $env:GMAIL_ROW_WORDS
$link = $null
$title = ""
$problem = "the page is not readable yet"
$deadline = (Get-Date).AddSeconds([int]$env:GMAIL_LOAD_WAIT_S)
while ((Get-Date) -lt $deadline -and -not $link) {
    Start-Sleep -Milliseconds 900
    try { $window = $element_type::FromHandle($handle) } catch { "NOT_READY: the Gmail window is gone"; exit 0 }
    try {
        $title = $window.Current.Name
        $bar = $window.FindFirst($descendants, $address_condition)
        if ($bar) {
            $pattern = $null
            $address = ""
            if ($bar.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$pattern)) {
                $address = $pattern.Current.Value
            }
            if ($address -like "*accounts.google.com*") { "SIGNED_OUT"; exit 0 }
            if ($address -and $address -notlike "*#search/*") { "NOT_SEARCH: " + $address; exit 0 }
        }
        if (-not ($title -like "Search results*" -and $title.ToLower().Contains($account))) {
            $problem = "not a search page of " + $account
            continue
        }
        $document = $window.FindFirst($descendants, $document_condition)
        if (-not $document) { continue }
        $problem = "the row was not found"
        foreach ($box in $document.FindAll($descendants, $checkbox_condition)) {
            $name = Squash $box.Current.Name
            if (-not $name) { continue }  # the box that selects every row
            $head = $name
            if ($words) {
                $at = $name.IndexOf($words)
                if ($at -lt 0) { continue }
                $head = $name.Substring(0, $at)
            }
            if ($head -cmatch "\bDrafts?\b") { "DRAFT"; exit 0 }
            # the link of this row: looked for inside the row only, never in the whole list
            $part = $walker.GetParent($box)
            while ($part -and $part.Current.ControlType -eq $control_type::DataItem -and -not $link) {
                $link = $part.FindFirst($descendants, $link_condition)
                $part = $walker.GetParent($part)
            }
            break
        }
        if ($link -and $words) {
            $start = $words.Substring(0, [Math]::Min(30, $words.Length))
            if (-not (Squash $link.Current.Name).Contains($start)) {
                $link = $null
                $problem = "the link of the row was not found"
            }
        }
    } catch { $problem = $_.Exception.Message; $link = $null; continue }
}
if (-not $link) { "NOT_READY: " + $title + " (" + $problem + ")"; exit 0 }

$link.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
$problem = "the conversation did not open"
$lines_before = -1
$deadline = (Get-Date).AddSeconds([int]$env:GMAIL_LOAD_WAIT_S)
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 900
    try { $window = $element_type::FromHandle($handle) } catch { "NOT_READY: the Gmail window is gone"; exit 0 }
    $lines = @()
    $has_message = $false
    $reply_box = $false
    try {
        $title = $window.Current.Name
        if ($title -like "Search results*") { continue }
        $document = $window.FindFirst($descendants, $document_condition)
        if (-not $document) { continue }
        foreach ($element in $document.FindAll($descendants, $everything)) {
            try {  # Gmail swaps parts of the page all the time: an element that is gone is skipped
                $name = $element.Current.Name
                $type = $element.Current.ControlType.ProgrammaticName -replace "ControlType\.", ""
            } catch { continue }
            if ($type -eq "Edit" -and $name -eq "Message Body") { $reply_box = $true }
            if (-not $name) { continue }
            if ($type -eq "ListItem") { $has_message = $true }
            $lines += "EL | " + $type + " | " + (Squash $name)
        }
    } catch { $problem = $_.Exception.Message; continue }
    if ($reply_box) { "DRAFT"; exit 0 }
    $problem = "the conversation did not settle"
    if ($has_message -and $lines.Count -eq $lines_before) {
        "OPENED"
        "TITLE | " + $title
        $lines
        exit 0
    }
    $lines_before = $lines.Count
}
"NOT_READY: " + $title + " (" + $problem + ")"
"""

# Chrome asks "Leave site?" when a page has unsaved text. A search page has none, so this is a safety net.
PRESS_LEAVE_SCRIPT = r"""
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$element_type = [System.Windows.Automation.AutomationElement]
try { $window = $element_type::FromHandle([IntPtr][int64]$env:GMAIL_HWND) } catch { exit 0 }
$leave = New-Object System.Windows.Automation.AndCondition(
    (New-Object System.Windows.Automation.PropertyCondition(
        $element_type::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button)),
    (New-Object System.Windows.Automation.PropertyCondition($element_type::NameProperty, "Leave")))
$button = $window.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $leave)
if ($button) { $button.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke() }
"""


def log(text):
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(f"{stamp}  {text}\n")


# ---------------------------------------------------------------- reading one search page

def _powershell(script, hwnd, timeout, **settings):
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    environment = {
        **os.environ,
        "GMAIL_HWND": str(hwnd),
        "GMAIL_ACCOUNT": outreach.GMAIL_ACCOUNT,
        "GMAIL_LOAD_WAIT_S": str(LOAD_WAIT_S),
        **settings,
    }
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=NO_WINDOW,
            env=environment,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"NOT_READY: the window could not be read ({type(error).__name__})"
    return result.stdout or ""


def _read_window(hwnd):
    """(answer, rows) of READ_LIST_SCRIPT for one window."""
    lines = [line.strip() for line in _powershell(READ_LIST_SCRIPT, hwnd, LOAD_WAIT_S + 30).splitlines() if line.strip()]
    if not lines:
        return "NOT_READY: the window gave no answer", []
    return lines[0], [line[len("ROW | "):] for line in lines[1:] if line.startswith("ROW | ")]


def _keep_readable(hwnd, done):
    """Moves the window one pixel and back every 2 seconds until `done` is set. Nothing is activated.

    Chrome does not finish a page, and UI Automation cannot read it, in a window Chrome believes is covered.
    A window that opened behind the one you are working in stays "covered" for Chrome after it is put on
    top, until a window moves (seen on 2026-12-03: unreadable for 13 s, readable 1 s after another window
    came to the front)."""
    user32 = gmail_app.user32
    flags = gmail_app.SWP_NOSIZE | gmail_app.SWP_NOACTIVATE
    while not done.wait(NUDGE_EVERY_S):
        if not user32.IsWindow(hwnd) or user32.IsIconic(hwnd):
            continue
        rect = wintypes.RECT()
        if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
            continue
        for shift in (1, 0):
            user32.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(gmail_app.HWND_TOPMOST),
                                rect.left + shift, rect.top, 0, 0, flags)
            time.sleep(0.1)


def _wait_closed(hwnd):
    deadline = time.time() + CLOSE_WAIT_S
    while time.time() < deadline:
        if not gmail_app.user32.IsWindow(hwnd):
            return True
        time.sleep(0.2)
    return not gmail_app.user32.IsWindow(hwnd)


def _close(hwnd):
    """Closes the window this check opened. True when it is gone."""
    gmail_app.user32.PostMessageW(hwnd, gmail_app.WM_CLOSE, 0, 0)
    if _wait_closed(hwnd):
        return True
    _powershell(PRESS_LEAVE_SCRIPT, hwnd, 30)
    return _wait_closed(hwnd)


def _open_search(query):
    """(window, note) of a new window of the pinned Gmail app with this search; the window is None when
    there is none, and the note says why."""
    command = gmail_app.chrome_command()
    if command is None:
        return None, "Chrome was not found"
    if not outreach.GMAIL_ACCOUNT:
        return None, "no Gmail address in the settings, so the window cannot be checked"
    before = gmail_app._chrome_windows()
    subprocess.Popen(command + ["--app=" + GMAIL + "#search/" + quote(query, safe="")])
    hwnd = gmail_app._wait_for_compose_window(before)
    if hwnd is None:
        return None, "no Gmail window opened"
    return hwnd, ""


def _read_and_close(hwnd, read):
    """read(hwnd) for a window this check opened. The window is closed afterwards, whatever happened.
    `read` returns a tuple that starts with the answer line."""
    answer = "NOT_READY: the check stopped"
    done = threading.Event()
    try:
        gmail_app._show_without_keyboard(hwnd)
        threading.Thread(target=_keep_readable, args=(hwnd, done), daemon=True).start()
        result = read(hwnd)
        answer = result[0]
        return result
    finally:
        done.set()
        # NOT_SEARCH: another part of the lab opened a Gmail window in the same second and this is that one
        if not answer.startswith("NOT_SEARCH") and not _close(hwnd):
            log(f"list check: the Gmail window {hwnd} did not close ({answer})")


def _worth_retrying(note):
    """A window that was slow to open or half-loaded can come back readable in a fresh window; a signed-out
    Gmail or another part's window cannot."""
    return note.startswith("NOT_READY") or note == "no Gmail window opened"


def read_search(query):
    """(rows, note) for one Gmail search in the pinned Gmail app. rows is a list of row texts, empty when
    nothing matched, and None when Gmail could not be read (the note says why). A window that did not open
    or read in time is closed and replaced by a fresh one, SEARCH_TRIES times."""
    note = ""
    for attempt in range(1, SEARCH_TRIES + 1):
        hwnd, note = _open_search(query)
        if hwnd is not None:
            answer, rows = _read_and_close(hwnd, _read_window)
            if answer == "ROWS":
                return rows, ""
            if answer == "EMPTY":
                return [], ""
            if answer == "SIGNED_OUT":
                return None, "the pinned Gmail app is signed out"
            note = answer
        if not _worth_retrying(note) or attempt == SEARCH_TRIES:
            return None, note
        log(f"list check: the search window was not ready ({note[:120]}), try {attempt + 1} of {SEARCH_TRIES}")
        time.sleep(RETRY_PAUSE_S)
    return None, note


# ---------------------------------------------------------------- reading one reply

def _open_conversation(hwnd, first_words):
    """(answer, title, elements) of OPEN_REPLY_SCRIPT for one search window; elements are (type, text)."""
    output = _powershell(OPEN_REPLY_SCRIPT, hwnd, 2 * LOAD_WAIT_S + 30, GMAIL_ROW_WORDS=first_words[:ROW_WORDS])
    lines = [line.rstrip("\r\n") for line in output.splitlines() if line.strip()]
    if not lines:
        return "NOT_READY: the window gave no answer", "", []
    title = ""
    elements = []
    for line in lines[1:]:
        if line.startswith("TITLE | "):
            title = line[len("TITLE | "):].strip()
        elif line.startswith("EL | "):
            kind, _, text = line[len("EL | "):].partition(" | ")
            elements.append((kind.strip(), text.strip()))
    return lines[0].strip(), title, elements


def message_time(text, today=None):
    """When a message was sent, from its date cell: "Sat 7 Nov, 00:30", "7 Nov 2025, 00:30",
    "09:12 (3 hours ago)", "Nov 7, 2026, 12:30 AM". Midnight of the day when no time is shown."""
    today = today or dt.date.today()
    text = re.sub(r"\(.*?\)", "", text.replace("\u202f", " ")).strip()
    clock = re.search(r"(\d{1,2}):(\d{2})(?:\s?([AaPp])[Mm])?", text)
    hour = minute = 0
    if clock:
        hour, minute = int(clock.group(1)), int(clock.group(2))
        half = (clock.group(3) or "").lower()
        if half == "p" and hour < 12:
            hour += 12
        if half == "a" and hour == 12:
            hour = 0
        text = text[:clock.start()] + text[clock.end():]
    day = row_day(text.strip(" ,"), today)
    try:
        return dt.datetime(day.year, day.month, day.day, hour, minute)
    except ValueError:
        return dt.datetime(day.year, day.month, day.day)


def _message_blocks(elements):
    """The elements of each message of a conversation page. A message starts at a list item that is soon
    followed by a date cell; a bullet point inside an e-mail is a list item too, without one."""
    starts = []
    for index, (kind, text) in enumerate(elements):
        if kind != "ListItem":
            continue
        ahead = elements[index + 1:index + 14]
        stop = next((number for number, (other, _) in enumerate(ahead) if other == "ListItem"), len(ahead))
        if any(other == "DataItem" and re.search(r"\d{1,2}:\d{2}", words) for other, words in ahead[:stop]):
            starts.append(index)
    return [elements[start:end] for start, end in zip(starts, starts[1:] + [len(elements)])]


def _message(block, account, today):
    """{'sender', 'date', 'text', 'mine', 'open'} of one message block. Only an open (expanded) message
    shows its text and whom it went to."""
    cells = [text for kind, text in block if kind == "DataItem"]
    date_text = next((text for text in cells if re.search(r"\d{1,2}:\d{2}", text)), "")
    sender = next((text for text in cells if text and text != date_text), "")
    details = next((index for index, item in enumerate(block) if item == ("Button", "Show details")), None)
    lines = []
    glue = False  # the text after a link continues the line of the link
    for kind, text in block[details + 1:] if details is not None else []:
        if (kind, text) in (("Button", "Show trimmed content"), ("Hyperlink", "Reply"), ("Hyperlink", "Forward"),
                            ("Hyperlink", "Reply all"), ("Button", "Add reaction"), ("Group", "Side panel")):
            break
        if kind == "Text" and not text:
            lines.append("")
            glue = False
        elif kind == "Text" and glue and lines:
            lines[-1] = f"{lines[-1]} {text}"
            glue = False
        elif kind == "Text":
            lines.append(text)
        elif kind == "Hyperlink":
            if lines and lines[-1]:
                lines[-1] = f"{lines[-1]} {text}"
            else:
                lines.append(text)
            glue = True
    to_line = next((text for kind, text in block if kind == "Group" and text.startswith("to ")), "")
    return {
        "sender": sender,
        "date": message_time(date_text, today),
        "text": re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip(),
        # an e-mail of the account shows its address, and "me" is not among the people it went to
        "mine": account.lower() in sender.lower() or bool(to_line and not re.search(r"\bme\b", to_line)),
        "open": details is not None,
    }


def parse_conversation(title, elements, account, first_words="", today=None):
    """The reply in a conversation page: {'name', 'date', 'text', 'subject', 'answered'}, or None.

    It is the open message, not sent from `account`, whose text starts with the first words of the row
    (the row of a from: search shows the newest message of that sender); without such a start, the last
    open message that is not from `account`. 'answered': a message from `account` comes after it."""
    messages = [_message(block, account, today) for block in _message_blocks(elements)]
    theirs = [number for number, message in enumerate(messages) if message["open"] and not message["mine"] and message["text"]]
    if not theirs:
        return None
    start = " ".join(first_words.split())[:40].lower()
    matching = [number for number in theirs if start and " ".join(messages[number]["text"].split()).lower().startswith(start)]
    number = (matching or theirs)[-1]
    message = messages[number]
    subject = title
    marker = title.lower().rfind(" - " + account.lower())
    if marker > 0:
        subject = title[:marker]
    return {
        "name": message["sender"],
        "date": message["date"],
        "text": message["text"],
        "subject": subject.strip(),
        "answered": any(later["mine"] for later in messages[number + 1:]),
    }


def read_reply(address, first_words, today=None):
    """(message, note): opens the conversation of the newest e-mail from `address` whose row starts with
    `first_words` and reads that e-mail. message is {'from', 'name', 'date', 'text', 'subject', 'answered'},
    or None when it could not be read (the note says why). Gmail shows the e-mail as read afterwards."""
    hwnd, note = _open_search(_query([address]))
    if hwnd is None:
        return None, note
    answer, title, elements = _read_and_close(hwnd, lambda window: _open_conversation(window, first_words))
    if answer == "DRAFT":
        return None, "the conversation holds a draft, so it was not opened"
    if answer == "SIGNED_OUT":
        return None, "the pinned Gmail app is signed out"
    if answer != "OPENED":
        return None, answer
    message = parse_conversation(title, elements, outreach.GMAIL_ACCOUNT, first_words, today)
    if message is None:
        return None, "the e-mail was not found in the conversation"
    return {"from": address, **message}, ""


# ---------------------------------------------------------------- what a row says

def parse_row(text):
    """{'head', 'date', 'snippet', 'unread'} of one conversation row, None for any other list cell.

    A row reads "who , who 3 , subject , has attachment, 6 Nov , first words". With a from: search the
    date and the first words are those of the newest message from that sender, also when you answered
    later in the same conversation (checked on 2026-12-03 against five saved replies)."""
    parts = [part.strip() for part in text.split(" , ")]
    for index in range(2, len(parts)):
        match = ROW_DATE.match(parts[index])
        if match:
            head = " , ".join(parts[:index])
            return {
                "head": head,
                "date": match.group(1),
                "snippet": " , ".join(parts[index + 1:]),
                "unread": head.lower().startswith("unread"),
            }
    return None


def row_key(row):
    """Stays the same when Gmail shows the date differently the next day or the row becomes read."""
    words = row["snippet"] or row["head"]  # an e-mail without text: who and subject tell it apart
    return hashlib.sha1(words[:80].lower().encode("utf-8")).hexdigest()[:16]


def row_day(text, today=None):
    """The day a row's date cell means; today when it cannot be read."""
    today = today or dt.date.today()
    text = text.strip()
    if ":" in text:
        return today
    match = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{2,4})$", text)
    if match:
        day, month, year = (int(part) for part in match.groups())
        year += 2000 if year < 100 else 0
        for candidate in ((year, month, day), (year, day, month)):  # day first, as Gmail shows "6 Nov" here
            try:
                return dt.date(*candidate)
            except ValueError:
                continue
        return today
    words = text.replace(",", " ").split()
    numbers = [int(word) for word in words if word.isdigit()]
    months = [MONTHS.index(word[:3].lower()) + 1 for word in words if word[:3].lower() in MONTHS]
    if not months or not numbers:
        return today
    year = next((number for number in numbers if number > 31), None)
    day = next((number for number in numbers if number <= 31), None)
    if day is None:
        return today
    try:
        if year:
            return dt.date(year, months[0], day)
        guess = dt.date(today.year, months[0], day)
        return guess if guess <= today else dt.date(today.year - 1, months[0], day)
    except ValueError:
        return today


def _rows_by_key(row_texts):
    found = {}
    for text in row_texts:
        row = parse_row(text)
        if row:
            found.setdefault(row_key(row), row)
    return found


# ---------------------------------------------------------------- one check

def latest_entries(ledger):
    latest = {}
    for entry in ledger["contacts"]:
        latest[entry["to"].lower()] = entry
    return [entry for entry in latest.values() if entry.get("state") in WATCHED_STATES]


def _query(addresses):
    who = addresses[0] if len(addresses) == 1 else "(" + " OR ".join(addresses) + ")"
    return f"from:{who} newer_than:{SEARCH_DAYS}d"


def _search_order(entry):
    """Whose rows are asked for first when a new row has to be matched to a contact: a contact with an
    earlier reply that this check has not looked at yet (its old rows are new to it), then the contacts a
    reply is awaited from, then the rest. Fewer Gmail windows that way."""
    if "seen_list_rows" not in entry and entry.get("replied_date"):
        return 0
    return 1 if entry.get("state") != "replied" else 2


def _record(entry, key, row, first_look, dry_run, today):
    """One row from this contact that was not seen before. Returns the event line, or None when the row
    belongs to an earlier exchange or to a reply the ledger already has (first_look: this contact's rows
    are read for the first time, so a reply up to the recorded reply date is not news)."""
    name = entry.get("name", entry["to"])
    day = row_day(row["date"], today)
    known = first_look and entry.get("replied_date") and day <= dt.date.fromisoformat(entry["replied_date"])
    old = day < dt.date.fromisoformat(entry["date"])
    if not dry_run:
        entry["seen_list_rows"] = sorted(set(entry.get("seen_list_rows", [])) | {key})
    if known or old:
        return None
    words = row["snippet"][:120]
    if not dry_run:
        entry["state"] = "replied"
        entry["replied_date"] = day.isoformat()
        entry.pop("answer_sent_date", None)
        entry["reply_seen_in_list"] = {
            "at": dt.datetime.now().isoformat(timespec="seconds"), "date": row["date"], "first_words": words,
        }
        history.record("watch", f"{name} replied (seen in the Gmail list; the text is not read yet)")
    return f"{name} replied on {day:%d %b}: {words!r} (seen in the Gmail list only)"


def _read_replies(entries, events, reader, on_reply, today):
    """Opens and reads the replies that were seen in the list and not read yet (at most READ_TRIES checks
    try). The event line of a reply that was read shows its time and its own first words; on_reply(entry,
    message) does the caller's bookkeeping and returns more event lines."""
    for entry in entries:
        seen = entry.get("reply_seen_in_list")
        if not seen or seen.get("read") or entry.get("state") != "replied" or seen.get("read_tries", 0) >= READ_TRIES:
            continue
        name = entry.get("name", entry["to"])
        seen["read_tries"] = seen.get("read_tries", 0) + 1
        try:
            message, note = reader(entry["to"].lower(), seen.get("first_words", ""))
        except Exception as error:  # a reply that cannot be opened must not undo the check
            message, note = None, f"{type(error).__name__}: {error}"
        if message is None:
            log(f"list check: the reply of {name} was not read ({note}), try {seen['read_tries']} of {READ_TRIES}")
            continue
        seen["read"] = True
        seen["message_at"] = message["date"].strftime("%Y-%m-%dT%H:%M")
        line = f"{name} replied on {message['date']:%d %b %H:%M}: {message['text'][:120]!r}"
        listed = [index for index, event in enumerate(events) if event.startswith(f"{name} replied on ")]
        if listed:
            events[listed[-1]] = line
        else:
            events.append(line)
        if on_reply:
            events += on_reply(entry, message)
    return events


def check(ledger, dry_run=False, search=None, today=None, reader=None, on_reply=None):
    """Marks new replies in `ledger` (the caller saves it). Returns (events, note): events is a list of
    lines, or None when Gmail could not be read, and then the note says why.

    reader: read_reply, or None to leave the conversations closed (first words only). A dry run opens none,
    because opening one marks the e-mail as read."""
    search = search or read_search
    today = today or dt.date.today()
    entries = latest_entries(ledger)
    if not entries:
        return [], ""
    by_address = {entry["to"].lower(): entry for entry in entries}
    seen = {key for entry in ledger["contacts"] for key in entry.get("seen_list_rows", [])}
    waiting = sorted(by_address, key=lambda address: _search_order(by_address[address]))
    new_rows = {}
    for start in range(0, len(waiting), ADDRESSES_PER_SEARCH):
        row_texts, note = search(_query(waiting[start:start + ADDRESSES_PER_SEARCH]))
        if row_texts is None:
            return None, note
        new_rows.update({key: row for key, row in _rows_by_key(row_texts).items() if key not in seen})
    events = []
    for address in waiting:  # whose row is it? asked only when there is a new one
        if not new_rows:
            break
        row_texts, note = search(_query([address]))
        if row_texts is None:
            return None, note
        entry = by_address[address]
        first_look = "seen_list_rows" not in entry
        for key, row in _rows_by_key(row_texts).items():
            if key in new_rows:
                del new_rows[key]
                event = _record(entry, key, row, first_look, dry_run, today)
                if event:
                    events.append(event)
        if not dry_run:
            entry.setdefault("seen_list_rows", [])
    for row in new_rows.values():
        events.append(f"A new e-mail from a contact, sender not found: {row['snippet'][:120]!r}")
    if reader and not dry_run:
        events = _read_replies(entries, events, reader, on_reply, today)
    return events, ""


def notify(events, read=()):
    """One notice e-mail to Juwen per check that found a reply (the relay only writes to his own address).
    read: (name, text) of the replies that were read; their text goes into the e-mail."""
    replies = [line for line in events if " replied on " in line]
    if not replies:
        return False
    import notify_juwen

    text = "\n\n".join(replies)
    for name, words in read:
        text += f"\n\n----- {name} wrote -----\n{words[:NOTICE_TEXT]}" + ("\n[...]" if len(words) > NOTICE_TEXT else "")
    if read:
        text += ("\n\nRead through the taskbar Gmail, so Gmail shows it as read. The text is saved in the lab's "
                 "inbox folder and an AI session is queued for the answer.")
    if len(read) < len(replies):
        text += ("\n\nOf a reply marked '(seen in the Gmail list only)' only the first words were read. "
                 "Open Gmail to read it; the lab tries to read it again at the next check.")
    return notify_juwen.notify("reply_seen_in_list", "A contact replied", text, min_hours=0)


def main():
    events, note = check(outreach.load_ledger(), dry_run=True)
    if events is None:
        print("Gmail could not be read:", note)
        return 1
    for line in events or ["no news"]:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
