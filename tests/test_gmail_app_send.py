"""Checks the automatic send through the pinned Gmail app without Chrome, Edge or Gmail.

    python tests/test_gmail_app_send.py

Chrome, the windows and the UI Automation check are replaced by recorders; nothing is opened or sent.
Exit code 0 = all checks passed, 1 = at least one failed.
"""
import sys
import tempfile
import types
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import gmail_app  # noqa: E402
import gmail_compose  # noqa: E402
import outreach  # noqa: E402

FAILURES = []
MAIL = ("new@example.org", "A question", "Dear Dr Example,\n\nIs the bound known?\n")


def check(name, passed, detail=""):
    print(("ok   " if passed else "FAIL ") + name + (f"  [{detail}]" if detail and not passed else ""))
    if not passed:
        FAILURES.append(name)


def app_with(answer, window=77, chrome=("chrome.exe",), account="lab@example.org"):
    """gmail_app with Chrome and the window check replaced; returns what was opened, checked and closed."""
    seen = {"opened": [], "asked": [], "shown": [], "closed": []}
    outreach.GMAIL_ACCOUNT = account
    gmail_app.chrome_command = lambda: list(chrome) if chrome else None
    gmail_app._chrome_windows = lambda: {}
    gmail_app._wait_for_compose_window = lambda before: window
    gmail_app._show_without_keyboard = lambda hwnd: seen["shown"].append(hwnd)
    gmail_app._ask_compose_window = lambda hwnd, to, subject, body, press: seen["asked"].append((hwnd, to, press)) or answer
    gmail_app.subprocess = types.SimpleNamespace(Popen=lambda command: seen["opened"].append(command))
    gmail_app.user32 = types.SimpleNamespace(
        IsWindow=lambda hwnd: True,
        PostMessageW=lambda hwnd, message, w, l: seen["closed"].append((hwnd, message)),
    )
    return seen


def compose_with(app_answer, helper_open=False):
    """gmail_compose with the Gmail app and the Edge helper replaced; returns the calls that were made."""
    calls = {"app": [], "edge": []}
    fake_app = types.ModuleType("gmail_app")
    fake_app.send_now = lambda to, subject, body: calls["app"].append(to) or app_answer
    sys.modules["gmail_app"] = fake_app
    gmail_compose.helper_signed_in = lambda: helper_open
    gmail_compose._send_with_edge_helper = lambda to, subject, body: calls["edge"].append(to) or True
    return calls


def main():
    real_app = sys.modules["gmail_app"]
    with tempfile.TemporaryDirectory() as folder:
        gmail_compose.LOG_FILE = Path(folder) / "gmail_compose.log"

        # ---- gmail_app.send_now: what it reports for each answer of the window check
        seen = app_with("SENT: Gmail said Message sent")
        check("app: a confirmed send is reported as sent", gmail_app.send_now(*MAIL) == (True, "SENT: Gmail said Message sent"))
        check("app: the compose link carries recipient, subject and body",
              len(seen["opened"]) == 1 and seen["opened"][0][-1].startswith("--app=https://mail.google.com/")
              and "to=new%40example.org" in seen["opened"][0][-1] and "su=A%20question" in seen["opened"][0][-1],
              str(seen["opened"]))
        check("app: the window is shown without taking the keyboard, then checked with Send allowed",
              seen["shown"] == [77] and seen["asked"] == [(77, "new@example.org", True)], str(seen))
        check("app: a window that sent is not closed by the script", seen["closed"] == [])

        seen = app_with("MISMATCH: recipients other@example.org")
        check("app: another recipient in the window is not a send", gmail_app.send_now(*MAIL)[0] is False)
        check("app: a draft that did not match stays open for Juwen", seen["closed"] == [])

        seen = app_with("NOT_CONFIRMED")
        check("app: Send pressed without Gmail's note is not a send", gmail_app.send_now(*MAIL) == (False, "NOT_CONFIRMED"))

        seen = app_with("NOT_READY: Gmail")
        check("app: Gmail that did not load is not a send", gmail_app.send_now(*MAIL) == (False, "NOT_READY: Gmail"))
        check("app: the window that never became a draft is closed", seen["closed"] == [(77, gmail_app.WM_CLOSE)])

        seen = app_with("SENT: x", window=None)
        check("app: no window means nothing was pressed",
              gmail_app.send_now(*MAIL) == (False, "NOT_READY: no Gmail window opened") and seen["asked"] == [])
        seen = app_with("SENT: x", chrome=None)
        check("app: without Chrome nothing is opened",
              gmail_app.send_now(*MAIL)[1].startswith("NOT_READY") and seen["opened"] == [])
        seen = app_with("SENT: x", account="")
        check("app: without the lab's own address the window cannot be checked, so nothing is opened",
              gmail_app.send_now(*MAIL)[1].startswith("NOT_READY") and seen["opened"] == [])
        seen = app_with("READY")
        check("app: a check without pressing reports ready, not sent",
              gmail_app.send_now(*MAIL, press=False) == (False, "READY") and seen["asked"][0][2] is False)

        # ---- the answer of the window check
        check("answer: the last line counts", gmail_app._answer("PRESSED\nSENT: Gmail said Message sent\n") == "SENT: Gmail said Message sent")
        check("answer: a check that stopped after pressing Send is never 'not ready'",
              gmail_app._answer("PRESSING\nPRESSED\n").startswith("NOT_CONFIRMED"))
        check("answer: a check that stopped while pressing Send is never 'not ready'",
              gmail_app._answer("PRESSING\n").startswith("NOT_CONFIRMED"))
        check("answer: no output means nothing was pressed", gmail_app._answer("", "some error").startswith("NOT_READY"))
        script = gmail_app.PRESS_SEND_SCRIPT
        check("script: subject, body and recipient are compared before Send is pressed",
              script.index("MISMATCH: subject") < script.index("MISMATCH: body") < script.index("MISMATCH: recipients")
              < script.index('"PRESSING"') < script.index(".Invoke()") < script.index('"PRESSED"'))
        check("script: the body must be the same text, not only contain it",
              "(Squash (Read-Value $compose.body)) -cne (Squash $env:GMAIL_BODY)" in script)
        check("script: exactly one recipient", "$compose.addresses.Count -ne 1" in script)
        check("script: no key is typed", "SendKeys" not in script and "keybd_event" not in script)

        # ---- gmail_compose.send_now: which way an e-mail goes
        calls = compose_with((True, "SENT: Gmail said Message sent"))
        check("route: the Gmail app sends and the Edge helper is not touched",
              gmail_compose.send_now(*MAIL) is True and calls == {"app": ["new@example.org"], "edge": []}, str(calls))
        calls = compose_with((False, "NOT_READY: Gmail"))
        check("route: Gmail app not usable -> the Edge helper is tried",
              gmail_compose.send_now(*MAIL) is True and calls["edge"] == ["new@example.org"], str(calls))
        calls = compose_with((False, "NOT_CONFIRMED"))
        check("route: Send pressed but not confirmed -> no second try, the caller drafts",
              gmail_compose.send_now(*MAIL) is False and calls["edge"] == [], str(calls))
        calls = compose_with((False, "MISMATCH: body"))
        check("route: a window with another text -> no second try",
              gmail_compose.send_now(*MAIL) is False and calls["edge"] == [], str(calls))
        calls = compose_with((True, "SENT: x"), helper_open=True)
        check("route: an Edge helper that is open and signed in keeps the e-mail",
              gmail_compose.send_now(*MAIL) is True and calls == {"app": [], "edge": ["new@example.org"]}, str(calls))
        log_text = gmail_compose.LOG_FILE.read_text(encoding="utf-8")
        check("route: every try through the Gmail app is in the log with Gmail's answer",
              log_text.count("send_now (pinned Gmail app)") == 4 and "note=NOT_CONFIRMED" in log_text, log_text)

    sys.modules["gmail_app"] = real_app
    print(f"\n{len(FAILURES)} failed" if FAILURES else "\nall checks passed")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
