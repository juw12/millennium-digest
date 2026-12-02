"""Checks that a failed Gmail check puts one short line on the dashboard, not the whole error.

    python tests/test_gmail_note_line.py

On 2026-12-02 the note of a failed check was a browser error of 3,456 characters with the browser's whole
command line in it. The dashboard printed all of it in "Needs you" and the page became 392 px wider than a
1280 px window (1,222 px wider on a phone). Nothing here touches the lab's real files.

Exit code 0 = all checks passed, 1 = at least one failed (each failure is printed).
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import dashboard_extras  # noqa: E402
import gmail_inbox  # noqa: E402

FAILURES = []


def check(condition, name, detail=""):
    print(("ok   " if condition else "FAIL ") + name + (f": {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def main():
    browser_error = ("BrowserType.launch_persistent_context: Target page, context or browser has been closed\n"
                     "Browser logs:\n\n<launching> msedge.exe " + "--disable-something-long " * 130)
    first = dashboard_extras._first_line(browser_error)
    check(first == "BrowserType.launch_persistent_context: Target page, context or browser has been closed",
          "a browser error is shown by its first line", first[:120])
    check(len(dashboard_extras._first_line("x" * 3000)) <= 203, "one very long line is cut")
    check(dashboard_extras._first_line("") == "" and dashboard_extras._first_line(None) == "",
          "no note gives an empty text")
    check(dashboard_extras._first_line("\n\n  signed out  \nmore") == "signed out",
          "empty lines before the text are skipped")

    real_state = gmail_inbox.load_state
    gmail_inbox.load_state = lambda: {"at": "2026-12-02T11:25:18", "ok": False, "note": browser_error}
    try:
        line = dashboard_extras._gmail_check_line()
    finally:
        gmail_inbox.load_state = real_state
    check(line.startswith("Gmail check failed at 02 Dec 11:25: BrowserType") and len(line) < 260
          and "msedge.exe" not in line, "the dashboard line of a failed check is short", line[:200])

    print(f"{'all checks passed' if not FAILURES else str(len(FAILURES)) + ' failed'}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
