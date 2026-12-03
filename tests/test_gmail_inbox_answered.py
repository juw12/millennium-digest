"""Checks what the Gmail check does with a reply, without Gmail and without the real ledger.

    python tests/test_gmail_inbox_answered.py

A reply that was already answered from the account gets no generated draft: only a "read it" job.
A reply nobody has answered gets its draft and the usual job. A reply that the list check
(gmail_list_check.py) already read is not handled twice; one it only saw in the list is still handled.
Exit code 0 = all checks passed.
"""
import datetime as dt
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import gmail_inbox  # noqa: E402

FAILURES = []
PERSON = "person@example.org"


def check(name, passed, detail=""):
    print(("ok   " if passed else "FAIL ") + name + (f": {detail}" if detail and not passed else ""))
    if not passed:
        FAILURES.append(name)


def message(sender, when, words):
    return {"from": sender, "name": sender, "date": when, "text": words}


def run(messages, **fields):
    """One sync of one contact against a faked thread. Returns (entry, events, drafts saved, jobs queued).
    fields: ledger fields that replace the plain "sent, checked before" entry; None removes one."""
    drafts, jobs = [], []
    thread = {"id": "t1", "subject": "A question", "messages": messages}
    gmail_inbox.read_threads = lambda context, address: [thread]
    gmail_inbox.save_incoming = lambda entry, incoming, subject: Path("inbox") / "reply.txt"
    gmail_inbox.write_answer = lambda entry, incoming, subject: (Path("outbox") / "answer.txt", "thanks", True)
    gmail_inbox.save_thread_draft = lambda context, thread_id, body: drafts.append(body) or True
    gmail_inbox._queue_ai_answer = lambda name, entry, path, answered=False: jobs.append((str(path), answered))
    gmail_inbox.history.record = lambda *arguments, **more: None
    entry = {"to": PERSON, "name": "A Person", "topic": "T", "state": "sent", "date": "2026-11-25",
             "seen_messages": []}
    entry.update(fields)
    entry = {name: value for name, value in entry.items() if value is not None}
    events = gmail_inbox.sync_contact(None, {"contacts": [entry]}, entry)
    return entry, events, drafts, jobs


def main():
    asked = message(gmail_inbox.ME, dt.datetime(2026, 11, 25, 16, 21), "my question")
    reply = message(PERSON, dt.datetime(2026, 11, 26, 9, 34), "their answer")
    by_hand = message(gmail_inbox.ME, dt.datetime(2026, 11, 26, 9, 41), "thanks, written by hand")

    entry, events, drafts, jobs = run([asked, reply])
    check("a reply nobody answered: a draft is saved and the answer job is queued",
          len(drafts) == 1 and jobs == [(str(Path("outbox") / "answer.txt"), False)]
          and entry["state"] == "replied" and not entry.get("answer_sent_date"), str((drafts, jobs, entry)))

    entry, events, drafts, jobs = run([asked, reply, by_hand])
    check("a reply already answered from the account: no draft",
          drafts == [] and "reply_draft" not in entry, str((drafts, entry)))
    check("... a job to read it, pointing at the saved reply, marked as answered",
          jobs == [(str(Path("inbox") / "reply.txt"), True)], str(jobs))
    check("... and the ledger knows the reply and the day it was answered",
          entry["state"] == "replied" and entry.get("answer_sent_date") == "2026-11-26", str(entry))

    # The Edge helper was signed out and the list check took over; later the helper is signed in again.
    replied = {"state": "replied", "replied_date": "2026-11-26"}
    in_list = {"at": "2026-11-26T10:00:00", "date": "26 Nov", "first_words": "their answer"}

    entry, events, drafts, jobs = run(
        [asked, reply], **replied, reply_seen_in_list={**in_list, "read": True, "message_at": "2026-11-26T09:34"})
    check("a reply the list check read and saved: no second event, draft or job",
          events == [] and drafts == [] and jobs == [], str((events, drafts, jobs)))
    check("... and it is remembered, so the next check skips it too", len(entry["seen_messages"]) == 1, str(entry))

    entry, events, drafts, jobs = run([asked, reply], **replied, seen_messages=None, reply_seen_in_list=in_list)
    check("a reply only seen in the list (never read), first full check: it is handled now",
          len(drafts) == 1 and len(jobs) == 1 and any("replied on 26 Nov 09:34" in line for line in events),
          str((events, drafts, jobs)))

    entry, events, drafts, jobs = run([asked, reply], **replied, seen_messages=None)
    check("a reply the ledger had before any check existed: still left alone",
          events == [] and drafts == [] and jobs == [], str((events, drafts, jobs)))

    later = message(PERSON, dt.datetime(2026, 11, 28, 14, 5), "one more thing")
    entry, events, drafts, jobs = run(
        [asked, reply, later], **replied,
        reply_seen_in_list={**in_list, "read": True, "message_at": "2026-11-26T09:34"})
    check("a later reply from the same person is still news",
          len(drafts) == 1 and any("replied on 28 Nov 14:05" in line for line in events), str((events, drafts)))

    print()
    print("FAILED: " + ", ".join(FAILURES) if FAILURES else "all checks passed")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
