"""Looks for replies in the pinned Gmail app (Chrome on the taskbar) when the Edge helper is signed out.

gmail_inbox.py calls check() when its own browser, the Edge helper profile, is signed out. This check
reads only the result LIST of a Gmail search, through Windows UI Automation, in the Chrome that the
taskbar "Gmail" shortcut uses and that is already signed in.

What one check does:
  * one search for mail FROM the watched contacts: one Gmail window on top for about 10 seconds;
  * a row that was not seen before is a reply. One more search per contact finds whose it is. The ledger
    entry becomes "replied" (so no follow-up goes to someone who answered), the dashboard shows it and a
    notice e-mail goes to you.
What it cannot do (the full check after the Edge sign-in does these): read more of a reply than the first
words, notice your own sent e-mails, save drafts inside a thread.

Safety rules. On 2026-12-03 a conversation that had been left open showed an old draft in its reply box,
and that draft was sent. So this check
  * opens search pages only: never a conversation, never a compose window;
  * presses nothing in Gmail and types no key;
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

def _powershell(script, hwnd, timeout):
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    environment = {
        **os.environ,
        "GMAIL_HWND": str(hwnd),
        "GMAIL_ACCOUNT": outreach.GMAIL_ACCOUNT,
        "GMAIL_LOAD_WAIT_S": str(LOAD_WAIT_S),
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
    return result.stdout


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


def read_search(query):
    """(rows, note) for one Gmail search in the pinned Gmail app. rows is a list of row texts, empty when
    nothing matched, and None when Gmail could not be read (the note says why)."""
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
    answer = "NOT_READY: the check stopped"
    rows = []
    done = threading.Event()
    try:
        gmail_app._show_without_keyboard(hwnd)
        threading.Thread(target=_keep_readable, args=(hwnd, done), daemon=True).start()
        answer, rows = _read_window(hwnd)
    finally:
        done.set()
        # NOT_SEARCH: another part of the lab opened a Gmail window in the same second and this is that one
        if not answer.startswith("NOT_SEARCH") and not _close(hwnd):
            log(f"list check: the Gmail window {hwnd} did not close ({answer})")
    if answer == "ROWS":
        return rows, ""
    if answer == "EMPTY":
        return [], ""
    if answer == "SIGNED_OUT":
        return None, "the pinned Gmail app is signed out"
    return None, answer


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


def check(ledger, dry_run=False, search=None, today=None):
    """Marks new replies in `ledger` (the caller saves it). Returns (events, note): events is a list of
    lines, or None when Gmail could not be read, and then the note says why."""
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
    return events, ""


def notify(events):
    """One notice e-mail to Juwen per check that found a reply (the relay only writes to his own address)."""
    replies = [line for line in events if " replied on " in line]
    if not replies:
        return False
    import notify_juwen

    text = "\n\n".join(replies) + (
        "\n\nOpen Gmail to read it. Only the first words were read (through the taskbar Gmail). "
        "The full text is saved and your answer is drafted after the Edge helper window is signed in once."
    )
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
