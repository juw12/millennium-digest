"""Checks the reply check through the pinned Gmail app without Chrome or Gmail.

    python tests/test_gmail_list_check.py

Chrome, the windows, the UI Automation read and the notice e-mail are replaced by recorders; nothing is
opened, pressed or sent, and no real ledger is read. Exit code 0 = all checks passed, 1 = at least one failed.
"""
import copy
import datetime as dt
import json
import sys
import tempfile
import types
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import gmail_app  # noqa: E402
import gmail_inbox  # noqa: E402
import gmail_list_check  # noqa: E402
import outreach  # noqa: E402

FAILURES = []
TODAY = dt.date(2026, 12, 3)
OLD_ROW = "me , Ada 3 , A question about bounds , has attachment, 6 Nov , Hi, I think this is predicted by the paper"
NEW_ROW = "unread, me , Ben 2 , Re: Another question , 07:51 , Dear sender, thank you, the effect is known since 1999"


# A conversation page as UI Automation shows it: an older e-mail of the lab (closed), the reply (open, with a
# link, a bullet point and the quoted e-mail under it) and the lab's answer (open).
CONVERSATION_TITLE = "Re: Another question - lab@example.org - Gmail"
CONVERSATION = [
    ("Button", "Back to Search Results"), ("Button", "Print all"), ("Text", "Re: Another question"),
    ("ListItem", "Lab Fri 20 Nov, 12:21 Dear Professor Example, I have a question"),
    ("DataItem", "Lab"), ("DataItem", "Fri 20 Nov, 12:21"), ("CheckBox", "Not starred"),
    ("Group", "Dear Professor Example, I have a question"),
    ("ListItem", "Ben Example 07:51 (2 hours ago) to me Dear sender, thank you"),
    ("Group", "Ben Example"), ("Text", "Ben Example"), ("DataItem", "Ben Example"),
    ("Group", "07:51 (2 hours ago) Not starred"), ("DataItem", "07:51 (2 hours ago)"), ("CheckBox", "Not starred"),
    ("Button", "Reply"), ("Button", "More message options"), ("Group", "to me Show details"),
    ("Text", "to"), ("Text", "me"), ("Button", "Show details"),
    ("Text", "Dear sender,"), ("Text", ""), ("Text", "thank you, the effect is known since 1999, see"),
    ("Hyperlink", "arXiv:9901.00001"), ("Text", "and two points:"),
    ("ListItem", "Section 4 has the proof"), ("Text", "Section 4 has the proof"), ("Text", ""),
    ("Text", "Best,"), ("Text", "Ben"), ("Text", ""),
    ("Text", "On Fri, 20 Nov 2026 at 12:21, Lab wrote:"), ("Text", "Dear Professor Example, I have a question"),
    ("ListItem", "Lab lab@example.org 08:40 (1 hour ago) to Ben Thank you"),
    ("Text", "Lab lab@example.org"), ("DataItem", "Lab lab@example.org"), ("DataItem", "08:40 (1 hour ago)"),
    ("Button", "Reply"), ("Group", "to Ben Show details"), ("Button", "Show details"),
    ("Text", "Thank you very much."), ("Button", "Show trimmed content"),
    ("Hyperlink", "Reply"), ("Hyperlink", "Forward"), ("Group", "Side panel"), ("TabItem", "Calendar"),
]
REPLY = {"from": "ben@example.org", "name": "Ben Example", "date": dt.datetime(2026, 12, 3, 7, 51),
         "text": "Dear sender,\n\nthank you, the effect is known since 1999. Is section 4 what you mean?",
         "subject": "Re: Another question", "answered": False}


def check(name, passed, detail=""):
    print(("ok   " if passed else "FAIL ") + name + (f"  [{detail}]" if detail and not passed else ""))
    if not passed:
        FAILURES.append(name)


def ledger():
    return {"contacts": [
        {"to": "ada@example.org", "name": "Ada Example", "state": "replied", "date": "2026-11-01",
         "replied_date": "2026-11-06", "answer_sent_date": "2026-11-07"},
        {"to": "ben@example.org", "name": "Ben Example", "state": "sent", "date": "2026-11-20",
         "sent_date": "2026-11-20"},
        {"to": "cyd@example.org", "name": "Cyd Example", "state": "declined", "date": "2026-11-02"},
    ]}


def searches(rows_for):
    """A search function that answers from {address: [row texts]} and records the queries."""
    asked = []

    def search(query):
        asked.append(query)
        return [row for address, rows in rows_for.items() if address in query for row in rows], ""

    return search, asked


def reading_checks():
    row = gmail_list_check.parse_row(OLD_ROW)
    check("row: date, first words and sender part are read",
          row and row["date"] == "6 Nov" and row["snippet"].startswith("Hi, I think") and row["head"].startswith("me , Ada 3"), str(row))
    row = gmail_list_check.parse_row(NEW_ROW)
    check("row: an unread row with a time is read", row and row["date"] == "07:51" and row["unread"] is True, str(row))
    row = gmail_list_check.parse_row("me , Ada , Bounds , old and new , 6 Nov , Hello , again")
    check("row: commas in the subject and in the first words do not break it",
          row and row["date"] == "6 Nov" and row["snippet"] == "Hello , again", str(row))
    check("row: a list cell that is not a conversation row is ignored",
          gmail_list_check.parse_row("A question about bounds - Hi, I think this is predicted") is None)
    tomorrow = OLD_ROW.replace("has attachment, 6 Nov", "06/11/2026").replace("me , Ada 3", "me , Ada , me 4")
    check("key: the same e-mail keeps its key when the date is shown differently or you answered",
          gmail_list_check.row_key(gmail_list_check.parse_row(OLD_ROW)) == gmail_list_check.row_key(gmail_list_check.parse_row(tomorrow)))
    check("key: another e-mail has another key",
          gmail_list_check.row_key(gmail_list_check.parse_row(OLD_ROW)) != gmail_list_check.row_key(gmail_list_check.parse_row(NEW_ROW)))
    days = {text: gmail_list_check.row_day(text, TODAY) for text in ("07:51", "6 Nov", "Nov 6", "24 Dec", "6 Nov 2025", "06/11/2025", "??")}
    check("day: a time is today, a day is the latest such day, a year is kept", days == {
        "07:51": TODAY, "6 Nov": dt.date(2026, 11, 6), "Nov 6": dt.date(2026, 11, 6), "24 Dec": dt.date(2025, 12, 24),
        "6 Nov 2025": dt.date(2025, 11, 6), "06/11/2025": dt.date(2025, 11, 6), "??": TODAY}, str(days))


def conversation_checks():
    times = {text: gmail_list_check.message_time(text, TODAY) for text in (
        "Sat 7 Nov, 00:30", "07:51 (2 hours ago)", "7 Nov 2025, 23:05", "Nov 7, 2026, 12:30 AM", "Nov 7, 2026, 1:05 PM", "??")}
    check("message time: day and time are read, a time alone is today", times == {
        "Sat 7 Nov, 00:30": dt.datetime(2026, 11, 7, 0, 30), "07:51 (2 hours ago)": dt.datetime(2026, 12, 3, 7, 51),
        "7 Nov 2025, 23:05": dt.datetime(2025, 11, 7, 23, 5), "Nov 7, 2026, 12:30 AM": dt.datetime(2026, 11, 7, 0, 30),
        "Nov 7, 2026, 1:05 PM": dt.datetime(2026, 11, 7, 13, 5), "??": dt.datetime(2026, 12, 3)}, str(times))

    found = gmail_list_check.parse_conversation(CONVERSATION_TITLE, CONVERSATION, "lab@example.org", "Dear sender, thank you", TODAY)
    check("conversation: the reply is found with its sender, time and subject",
          found and found["name"] == "Ben Example" and found["date"] == dt.datetime(2026, 12, 3, 7, 51)
          and found["subject"] == "Re: Another question", str(found))
    text = found["text"] if found else ""
    check("conversation: its lines, the blank lines and a link inside a line are kept",
          text.startswith("Dear sender,\n\nthank you, the effect is known since 1999, see arXiv:9901.00001 and two points:\n"), text)
    check("conversation: a bullet point inside the e-mail does not end it",
          "Section 4 has the proof\n\nBest,\nBen" in text, text)
    check("conversation: the lab's own e-mails are not part of it", "Thank you very much." not in text and "I have a question" in text, text)
    check("conversation: the quoted e-mail is cut off by the Gmail check",
          gmail_inbox._strip_quote(text).endswith("Best,\nBen"), gmail_inbox._strip_quote(text))
    check("conversation: an answer from the account after the reply is noticed", found and found["answered"] is True, str(found))
    unanswered = CONVERSATION[:CONVERSATION.index(("ListItem", "Lab lab@example.org 08:40 (1 hour ago) to Ben Thank you"))]
    found = gmail_list_check.parse_conversation(CONVERSATION_TITLE, unanswered, "lab@example.org", "", TODAY)
    check("conversation: without the first words the last open e-mail of the other side is taken",
          found and found["answered"] is False and found["text"].startswith("Dear sender,"), str(found))
    last = CONVERSATION.index(("ListItem", "Lab lab@example.org 08:40 (1 hour ago) to Ben Thank you"))
    only_mine = CONVERSATION[:8] + CONVERSATION[last:]
    check("conversation: no open e-mail of the other side is 'not found', not the lab's own text",
          gmail_list_check.parse_conversation(CONVERSATION_TITLE, only_mine, "lab@example.org", "Dear sender", TODAY) is None)
    no_address = [(kind, text.replace("Lab lab@example.org", "Lab")) for kind, text in only_mine]
    check("conversation: an own e-mail that shows no address is known by whom it went to",
          gmail_list_check.parse_conversation(CONVERSATION_TITLE, no_address, "lab@example.org", "", TODAY) is None)


def reply_checks():
    """The check opens a new reply once, in a real run only, and tries again when that fails."""
    def book_with_reply(reader, dry_run=False, on_reply=None):
        book = ledger()
        search, asked = searches({"ben@example.org": [NEW_ROW]})
        events, note = gmail_list_check.check(book, dry_run=dry_run, search=search, today=TODAY, reader=reader, on_reply=on_reply)
        return book, events

    opened = []

    def reader(address, first_words):
        opened.append((address, first_words))
        return dict(REPLY), ""

    kept = []
    book, events = book_with_reply(reader, on_reply=lambda entry, message: kept.append((entry["to"], message["text"])) or ["  saved"])
    ben = book["contacts"][1]
    check("read: the new reply is opened once, found by its address and first words",
          opened == [("ben@example.org", "Dear sender, thank you, the effect is known since 1999")], str(opened))
    check("read: the event shows the time and the text; the caller's lines follow it",
          events == ["Ben Example replied on 03 Dec 07:51: " + repr(REPLY["text"][:120]), "  saved"], str(events))
    check("read: the ledger knows it was read and when the e-mail was sent",
          ben["state"] == "replied" and ben["reply_seen_in_list"].get("read") is True
          and ben["reply_seen_in_list"].get("message_at") == "2026-12-03T07:51" and kept == [("ben@example.org", REPLY["text"])], str(ben))
    search, asked = searches({"ben@example.org": [NEW_ROW]})
    events, note = gmail_list_check.check(book, search=search, today=TODAY, reader=reader)
    check("read: a reply that was read is not opened again", events == [] and len(opened) == 1, str(opened))

    opened.clear()
    book, events = book_with_reply(reader, dry_run=True)
    check("read: a dry run opens no conversation", opened == [] and len(events) == 1 and "seen in the Gmail list only" in events[0], str(events))
    book, events = book_with_reply(None)
    check("read: without a reader the conversation stays closed", len(events) == 1 and "seen in the Gmail list only" in events[0], str(events))

    tries = []

    def broken(address, first_words):
        tries.append(address)
        return None, "the conversation holds a draft, so it was not opened"

    book, events = book_with_reply(broken)
    ben = book["contacts"][1]
    check("unreadable: the reply is still reported with its first words and the contact is replied",
          len(events) == 1 and "seen in the Gmail list only" in events[0] and ben["state"] == "replied"
          and not ben["reply_seen_in_list"].get("read"), str(events))
    for _ in range(4):
        search, asked = searches({"ben@example.org": [NEW_ROW]})
        events, note = gmail_list_check.check(book, search=search, today=TODAY, reader=broken)
    check("unreadable: three checks try, then no more Gmail windows for it", len(tries) == 3 and events == [], str(tries))

    book, events = book_with_reply(broken)
    search, asked = searches({"ben@example.org": [NEW_ROW]})
    events, note = gmail_list_check.check(book, search=search, today=TODAY, reader=reader)
    check("unreadable: a later check that can read it reports the text",
          len(events) == 1 and events[0].startswith("Ben Example replied on 03 Dec 07:51") and book["contacts"][1]["reply_seen_in_list"]["read"] is True, str(events))

    def raises(address, first_words):
        raise OSError("the window broke")

    book, events = book_with_reply(raises)
    check("unreadable: a reader that breaks does not undo the check", len(events) == 1 and book["contacts"][1]["state"] == "replied", str(events))


def ledger_checks():
    gmail_list_check.history = types.SimpleNamespace(record=lambda kind, text, **extra: None)

    book = ledger()
    search, asked = searches({"ada@example.org": [OLD_ROW]})
    events, note = gmail_list_check.check(book, search=search, today=TODAY)
    ada, ben = book["contacts"][0], book["contacts"][1]
    check("first look: a reply the ledger already has is not news", events == [] and ada["state"] == "replied"
          and ada.get("answer_sent_date") == "2026-11-07" and len(ada["seen_list_rows"]) == 1, str(events))
    check("first look: the declined contact is not searched", all("cyd@" not in query for query in asked), str(asked))
    check("first look: one search for all, then only the contact with the earlier reply",
          len(asked) == 2 and "ada@example.org" in asked[0] and "ben@example.org" in asked[0]
          and asked[1] == "from:ada@example.org newer_than:180d", str(asked))

    search, asked = searches({"ada@example.org": [OLD_ROW]})
    events, note = gmail_list_check.check(book, search=search, today=TODAY)
    check("no news: one Gmail window, no events", events == [] and len(asked) == 1, str(asked))

    search, asked = searches({"ada@example.org": [OLD_ROW], "ben@example.org": [NEW_ROW]})
    events, note = gmail_list_check.check(book, search=search, today=TODAY)
    check("reply: reported with the name, the day and the first words",
          len(events) == 1 and events[0].startswith("Ben Example replied on 03 Dec") and "known since 1999" in events[0], str(events))
    check("reply: the ledger entry becomes replied, so no follow-up goes out",
          ben["state"] == "replied" and ben["replied_date"] == "2026-12-03"
          and ben["reply_seen_in_list"]["first_words"].startswith("Dear sender"), str(ben))
    check("reply: the contact a reply is awaited from is asked first and nobody after it",
          asked[1:] == ["from:ben@example.org newer_than:180d"], str(asked))

    answered = NEW_ROW.replace("unread, me , Ben 2", "me , Ben , me 3").replace("07:51", "3 Dec")
    search, asked = searches({"ada@example.org": [OLD_ROW], "ben@example.org": [answered]})
    events, note = gmail_list_check.check(book, search=search, today=TODAY + dt.timedelta(days=1))
    check("reply: the same e-mail is not reported again after you read and answered it",
          events == [] and len(asked) == 1, str(events))

    second = "me , Ben , me 4 , Re: Another question , 3 Dec , PS: see also section 4 of the same paper"
    search, asked = searches({"ben@example.org": [answered, second]})
    events, note = gmail_list_check.check(book, search=search, today=TODAY)
    check("reply: a second e-mail on the same day is news", len(events) == 1 and "PS: see also" in events[0], str(events))

    book = ledger()
    before = copy.deepcopy(book)
    search, asked = searches({"ben@example.org": [NEW_ROW]})
    events, note = gmail_list_check.check(book, dry_run=True, search=search, today=TODAY)
    check("dry run: the reply is reported and the ledger is not touched", len(events) == 1 and book == before, str(events))

    book = ledger()
    early = "me , Ben 2 , An older exchange , 2 Nov , Thanks, I will look at it"
    search, asked = searches({"ben@example.org": [early]})
    events, note = gmail_list_check.check(book, search=search, today=TODAY)
    check("an e-mail from before this contact was written to is not a reply",
          events == [] and book["contacts"][1]["state"] == "sent" and len(book["contacts"][1]["seen_list_rows"]) == 1, str(events))

    book = ledger()
    events, note = gmail_list_check.check(book, search=lambda query: (None, "the pinned Gmail app is signed out"), today=TODAY)
    check("Gmail that cannot be read is an error, not 'no news'", events is None and "signed out" in note, str(events))

    calls = []

    def fails_on_second(query):
        calls.append(query)
        return ([NEW_ROW], "") if len(calls) == 1 else (None, "NOT_READY: Gmail")

    events, note = gmail_list_check.check(ledger(), search=fails_on_second, today=TODAY)
    check("a search that fails half way is an error too", events is None and note == "NOT_READY: Gmail", str(events))
    check("no watched contact: no Gmail window",
          gmail_list_check.check({"contacts": []}, search=lambda query: 1 / 0) == ([], ""))


def window_with(answer, rows=(), window=77, chrome=("chrome.exe",), stays_open=0, raises=False):
    """gmail_list_check with Chrome, the windows and the read replaced; returns what was opened and closed."""
    seen = {"opened": [], "shown": [], "closed": [], "leave": 0, "open": stays_open}
    outreach.GMAIL_ACCOUNT = "lab@example.org"
    gmail_app.chrome_command = lambda: list(chrome) if chrome else None
    gmail_app._chrome_windows = lambda: {}
    gmail_app._wait_for_compose_window = lambda before: window
    gmail_app._show_without_keyboard = lambda hwnd: seen["shown"].append(hwnd)

    def is_window(hwnd):
        seen["open"] -= 1
        return seen["open"] >= 0 if seen["closed"] else True

    gmail_app.user32 = types.SimpleNamespace(
        IsWindow=is_window, PostMessageW=lambda hwnd, message, w, l: seen["closed"].append((hwnd, message)))

    def read(hwnd):
        if raises:
            raise OSError("the read broke")
        return answer, list(rows)

    def powershell(script, hwnd, timeout):
        seen["leave"] += script is gmail_list_check.PRESS_LEAVE_SCRIPT
        return ""

    gmail_list_check._read_window = read
    gmail_list_check._powershell = powershell
    gmail_list_check.CLOSE_WAIT_S = 0.3
    gmail_list_check.subprocess = types.SimpleNamespace(Popen=lambda command: seen["opened"].append(command))
    return seen


def window_checks(folder):
    gmail_list_check.LOG = Path(folder) / "gmail_inbox.log"
    gmail_list_check.RETRY_PAUSE_S = 0
    seen = window_with("ROWS", [OLD_ROW])
    answer = gmail_list_check.read_search("from:ada@example.org newer_than:180d")
    url = seen["opened"][0][-1] if seen["opened"] else ""
    check("window: the rows are returned", answer == ([OLD_ROW], ""), str(answer))
    check("window: only a search page is opened, never a conversation or a compose window",
          url.startswith("--app=https://mail.google.com/mail/u/0/#search/from%3Aada%40example.org")
          and "#all/" not in url and "view=cm" not in url, url)
    check("window: it is closed again and no key is asked for", seen["closed"] == [(77, gmail_app.WM_CLOSE)] and seen["leave"] == 0, str(seen))
    seen = window_with("EMPTY")
    check("window: nothing matched is an empty list", gmail_list_check.read_search("x") == ([], "") and len(seen["closed"]) == 1)
    seen = window_with("SIGNED_OUT")
    answer = gmail_list_check.read_search("x")
    check("window: a signed-out Gmail is an error and the window is closed",
          answer == (None, "the pinned Gmail app is signed out") and len(seen["closed"]) == 1, str(answer))
    seen = window_with("NOT_READY: Gmail")
    check("window: Gmail that did not load is tried in fresh windows and then is an error",
          gmail_list_check.read_search("x") == (None, "NOT_READY: Gmail")
          and len(seen["closed"]) == gmail_list_check.SEARCH_TRIES, str(seen))
    seen = window_with("NOT_READY: Gmail")
    answers = [("NOT_READY: Search results - lab@example.org - Gmail (the page is not readable yet)", []),
               ("ROWS", [OLD_ROW])]
    gmail_list_check._read_window = lambda hwnd: answers.pop(0)
    check("window: a half-loaded window is replaced by a fresh one and the rows come back",
          gmail_list_check.read_search("x") == ([OLD_ROW], "") and len(seen["opened"]) == 2 and len(seen["closed"]) == 2,
          str(seen))
    seen = window_with("NOT_SEARCH: mail.google.com/mail/?view=cm")
    answer = gmail_list_check.read_search("x")
    check("window: a window that is not a search page is not ours and is left alone",
          answer[0] is None and seen["closed"] == [], str(seen))
    seen = window_with("ROWS", raises=True)
    try:
        gmail_list_check.read_search("x")
        raised = False
    except OSError:
        raised = True
    check("window: it is closed also when the read breaks", raised and len(seen["closed"]) == 1, str(seen))
    seen = window_with("ROWS", [OLD_ROW], stays_open=10 ** 6)
    gmail_list_check.read_search("x")
    log_text = gmail_list_check.LOG.read_text(encoding="utf-8") if gmail_list_check.LOG.exists() else ""
    check("window: one that stays open gets Chrome's Leave answered and is written to the log",
          seen["leave"] == 1 and "did not close" in log_text, str(seen))
    seen = window_with("ROWS", chrome=None)
    check("window: without Chrome nothing is opened", gmail_list_check.read_search("x")[0] is None and seen["opened"] == [])
    seen = window_with("ROWS", window=None)
    check("window: no Gmail window is an error", gmail_list_check.read_search("x") == (None, "no Gmail window opened"))


def reply_window_checks():
    """read_reply: one search window, the conversation script, the window closed."""
    asked = []

    def conversation(answer, title="", elements=()):
        def run(hwnd, first_words):
            asked.append((hwnd, first_words))
            return answer, title, list(elements)
        return run

    seen = window_with("ROWS")
    gmail_list_check._open_conversation = conversation("OPENED", CONVERSATION_TITLE, CONVERSATION)
    message, note = gmail_list_check.read_reply("ben@example.org", "Dear sender, thank you", TODAY)
    url = seen["opened"][0][-1] if seen["opened"] else ""
    check("reply window: the search page of that contact is opened, never a conversation link or a compose window",
          url.startswith("--app=https://mail.google.com/mail/u/0/#search/from%3Aben%40example.org") and "view=cm" not in url, url)
    check("reply window: the reply comes back with the address and the window is closed",
          message and message["from"] == "ben@example.org" and message["name"] == "Ben Example"
          and message["text"].startswith("Dear sender,") and seen["closed"] == [(77, gmail_app.WM_CLOSE)], str((message, seen)))
    check("reply window: the row is looked for by its first words", asked == [(77, "Dear sender, thank you")], str(asked))

    seen = window_with("ROWS")
    gmail_list_check._open_conversation = conversation("DRAFT")
    message, note = gmail_list_check.read_reply("ben@example.org", "Dear sender", TODAY)
    check("reply window: a conversation that holds a draft is not read, and the window is closed",
          message is None and "draft" in note and len(seen["closed"]) == 1, str((message, note)))
    seen = window_with("ROWS")
    gmail_list_check._open_conversation = conversation("NOT_READY: Gmail (the row was not found)")
    message, note = gmail_list_check.read_reply("ben@example.org", "Dear sender", TODAY)
    check("reply window: a row that is not found is an error", message is None and "row was not found" in note and len(seen["closed"]) == 1, note)
    seen = window_with("ROWS")
    gmail_list_check._open_conversation = conversation("OPENED", CONVERSATION_TITLE, CONVERSATION[:3])
    message, note = gmail_list_check.read_reply("ben@example.org", "Dear sender", TODAY)
    check("reply window: a conversation without the e-mail is an error", message is None and "not found" in note, note)
    seen = window_with("ROWS", window=None)
    check("reply window: no Gmail window is an error", gmail_list_check.read_reply("ben@example.org", "x") == (None, "no Gmail window opened"))


def keeper_checks(folder):
    """gmail_inbox does for a reply read in the pinned Gmail app what the full check does, without a thread draft."""
    jobs = []
    gmail_inbox.INBOX_DIR = Path(folder) / "inbox"
    gmail_inbox.OUTBOX_DIR = Path(folder) / "outbox"
    gmail_inbox.OUTBOX_DIR.mkdir()
    gmail_inbox._queue_ai_answer = lambda name, entry, path, answered=False: jobs.append((Path(path).name, answered))
    gmail_inbox.history = types.SimpleNamespace(record=lambda kind, text, **extra: None)
    book = ledger()
    book["contacts"][1].update(topic="T", hold_until="2026-12-20")
    ben = book["contacts"][1]
    read = []
    quoted = {**REPLY, "text": REPLY["text"] + "\n\nOn Fri, 20 Nov 2026 at 12:21, Lab wrote:\nmy question"}
    lines = gmail_inbox._reply_keeper(book, read)(ben, quoted)
    saved = sorted(path.name for path in gmail_inbox.INBOX_DIR.glob("*.txt"))
    answers = sorted(path.name for path in gmail_inbox.OUTBOX_DIR.glob("*.txt"))
    incoming = (gmail_inbox.INBOX_DIR / saved[0]).read_text(encoding="utf-8") if saved else ""
    check("keeper: the reply is saved with sender, time and subject, without the quoted e-mail",
          saved == ["T_Example_20261203-0751.txt"] and "From: Ben Example <ben@example.org>" in incoming
          and "Subject: Re: Another question" in incoming and incoming.rstrip().endswith("what you mean?"), incoming)
    check("keeper: the answer is written to the outbox and queued for an AI session",
          answers == ["T_Example_reply_20261203.txt"] and jobs == [("T_Example_reply_20261203.txt", False)], str((answers, jobs)))
    check("keeper: the ledger has the draft (not in Gmail), the question mark and no hold",
          ben["reply_draft"]["gmail"] is False and ben["reply_draft"]["question"] is True and "hold_until" not in ben
          and len(ben["seen_messages"]) == 1, str(ben))
    check("keeper: the text goes to the notice and the lines say where things are",
          read == [("Ben Example", REPLY["text"])] and "T_Example_20261203-0751.txt" in lines[0] and "AI session" in lines[0], str(lines))

    jobs.clear()
    ben = ledger()["contacts"][1]
    lines = gmail_inbox._reply_keeper({"contacts": [ben]}, [])(ben, {**REPLY, "answered": True})
    check("keeper: a reply already answered from the account gets no draft, only a job to read it",
          "reply_draft" not in ben and jobs == [("X_Example_20261203-0751.txt", True)] and "already answered" in lines[0], str((jobs, lines)))


def inbox_with(folder, error, list_answer):
    """gmail_inbox with its own browser check failing with `error` and the list check answering `list_answer`."""
    calls = {"list": [], "saved": [], "notice": [], "reply_notice": [], "dashboard": 0}
    gmail_inbox.STATE_FILE = Path(folder) / "gmail_inbox.json"
    gmail_inbox.LOG = Path(folder) / "gmail_inbox.log"
    if gmail_inbox.STATE_FILE.exists():
        gmail_inbox.STATE_FILE.unlink()

    def full_check(dry_run=False):
        raise RuntimeError(error)

    def list_check(book, dry_run=False, reader=None, on_reply=None):
        calls["list"].append(dry_run)
        calls["reader"] = reader
        if list_answer[0] and not dry_run:
            book["contacts"][1]["state"] = "replied"
        return list_answer

    gmail_inbox.check = full_check
    gmail_inbox._rebuild_dashboard = lambda: calls.__setitem__("dashboard", calls["dashboard"] + 1)
    outreach.load_ledger = ledger
    outreach.save_ledger = lambda book: calls["saved"].append(book)
    gmail_inbox.outreach = outreach
    gmail_list_check.check = list_check
    gmail_list_check.notify = lambda events, read=(): calls["reply_notice"].append(events)
    sys.modules["notify_juwen"] = types.SimpleNamespace(gmail_sign_in_needed=lambda where: calls["notice"].append(where))
    return calls


def inbox_checks(folder):
    signed_out = "the Gmail helper profile is signed out"
    reply = ["Ben Example replied on 03 Dec: 'Dear sender' (seen in the Gmail list only)"]

    calls = inbox_with(folder, signed_out, (reply, ""))
    code = gmail_inbox.run_once(False)
    state = gmail_inbox.load_state()
    check("inbox: signed-out helper + a reply in the list -> the check succeeds as 'replies only'",
          code == 0 and state.get("ok") is True and state.get("list_only") is True and state.get("events") == reply, str(state))
    check("inbox: the check may open a new reply", calls.get("reader") is gmail_list_check.read_reply, str(calls))
    log_text = gmail_inbox.LOG.read_text(encoding="utf-8")
    check("inbox: the log has one line for the check and no error text", "checked (taskbar Gmail)" in log_text and "Traceback" not in log_text, log_text)
    check("inbox: the ledger is saved, the dashboard rebuilt and you are told once",
          len(calls["saved"]) == 1 and calls["dashboard"] == 1 and calls["reply_notice"] == [reply] and calls["notice"] == [], str(calls))

    calls = inbox_with(folder, signed_out, ([], ""))
    code = gmail_inbox.run_once(False)
    state = gmail_inbox.load_state()
    check("inbox: no news -> state saved, ledger not rewritten, no notice",
          code == 0 and state.get("list_only") is True and calls["saved"] == [] and calls["reply_notice"] == [] and calls["dashboard"] == 0, str(calls))

    calls = inbox_with(folder, signed_out, (None, "the pinned Gmail app is signed out"))
    code = gmail_inbox.run_once(False)
    state = gmail_inbox.load_state()
    check("inbox: both Gmails unreadable -> the check fails as before and asks for the sign-in",
          code == 1 and state.get("ok") is False and "signed out" in state.get("note", "") and len(calls["notice"]) == 1, str(state))

    calls = inbox_with(folder, signed_out, (reply, ""))
    code = gmail_inbox.run_once(False, list_check=False)
    check("inbox: the runs that wait for 'sent' open no Gmail window", code == 1 and calls["list"] == [], str(calls))

    calls = inbox_with(folder, "Gmail did not load as lab@example.org", (reply, ""))
    code = gmail_inbox.run_once(False)
    check("inbox: another failure is not covered up by the list check", code == 1 and calls["list"] == [], str(calls))

    calls = inbox_with(folder, signed_out, (reply, ""))
    code = gmail_inbox.run_once(True)
    check("inbox: a dry run reports and writes nothing",
          code == 0 and calls["list"] == [True] and calls["saved"] == [] and not gmail_inbox.STATE_FILE.exists(), str(calls))

    sent = []
    sys.modules["notify_juwen"] = types.SimpleNamespace(
        notify=lambda key, subject, text, min_hours=12: sent.append((key, subject, text, min_hours)) or True)
    return sent


def main():
    reading_checks()
    conversation_checks()
    ledger_checks()
    reply_checks()
    real_notify = gmail_list_check.notify
    real_read_reply = gmail_list_check.read_reply
    with tempfile.TemporaryDirectory() as folder:
        real_command = gmail_app.chrome_command
        window_checks(folder)
        gmail_app.chrome_command = real_command
        real_pinned, real_candidates = gmail_app._pinned_shortcut, gmail_app.CHROME_CANDIDATES
        exe = Path(folder) / "chrome.exe"
        exe.write_bytes(b"")
        try:
            gmail_app.CHROME_CANDIDATES = [exe]
            gmail_app._pinned_shortcut = lambda: (exe, ["--profile-directory=Default"])
            pinned = gmail_app.chrome_command()
            gmail_app._pinned_shortcut = lambda: (None, [])
            plain = gmail_app.chrome_command()
        finally:
            gmail_app._pinned_shortcut, gmail_app.CHROME_CANDIDATES = real_pinned, real_candidates
        check("window: the Chrome it opens keeps its page tree readable to UI Automation",
              pinned == [str(exe), "--profile-directory=Default", "--force-renderer-accessibility"]
              and plain == [str(exe), "--force-renderer-accessibility"], str((pinned, plain)))
        reply_window_checks()
        keeper_checks(folder)
        sent = inbox_checks(folder)
    told = real_notify(["Ben Example replied on 03 Dec: 'Dear sender' (seen in the Gmail list only)"])
    check("notice: a reply is mailed to you once, at any hour", told is True and len(sent) == 1 and sent[0][3] == 0
          and "Ben Example replied" in sent[0][2], str(sent))
    check("notice: no reply, no e-mail", real_notify(["A new e-mail from a contact, sender not found: 'x'"]) is False and len(sent) == 1)
    check("notice: first words only -> it says so", "only the first words were read" in sent[0][2], sent[0][2])
    real_notify(["Ben Example replied on 03 Dec 07:51: 'Dear sender'"], [("Ben Example", REPLY["text"])])
    check("notice: a reply that was read is mailed with its text",
          len(sent) == 2 and "----- Ben Example wrote -----" in sent[1][2] and "what you mean?" in sent[1][2]
          and "first words" not in sent[1][2], sent[-1][2])

    print(f"\n{len(FAILURES)} failed" if FAILURES else "\nall checks passed")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
