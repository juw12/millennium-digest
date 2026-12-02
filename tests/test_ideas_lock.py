"""Checks that two programs changing the idea bank at the same time both keep their change.

    python tests/test_ideas_lock.py

The pool and lab.py each read lab_ideas.json, change it and save it. Without a turn the later save puts back
the bank it read before the other program's change, and that change is lost with no error. On 2026-12-02 the
two saved in the same second (see lab_ideas.save); the shared temporary file was fixed that day, the lost
change is what this file checks. Nothing here touches the lab's real files: every path points into a
temporary folder.

Exit code 0 = all checks passed, 1 = at least one failed (each failure is printed).
"""
import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import lab_ideas  # noqa: E402

FAILURES = []
PROGRAMS, CARDS_EACH = 4, 25

# one program: waits for the start file, then claims its own cards one by one
PROGRAM = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import lab_ideas
folder, me = Path(sys.argv[2]), sys.argv[3]
lab_ideas.IDEAS = folder / "lab_ideas.json"
while not (folder / "start").exists():
    time.sleep(0.01)
claimed = sum(lab_ideas.claim(f"{me}-{number}", f"job-{me}-{number}") for number in range(int(sys.argv[4])))
print(claimed)
"""


def check(name, passed, detail=""):
    print(("ok   " if passed else "FAIL ") + name + (f": {detail}" if detail and not passed else ""))
    if not passed:
        FAILURES.append(name)


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def test_programs_do_not_lose_each_others_changes(folder):
    names = [f"p{index}" for index in range(PROGRAMS)]
    cards = [{"id": f"{name}-{number}", "status": "open"} for name in names for number in range(CARDS_EACH)]
    (folder / "lab_ideas.json").write_text(json.dumps({"cards": cards}), encoding="utf-8")
    programs = [subprocess.Popen([sys.executable, "-c", PROGRAM, str(HERE), str(folder), name, str(CARDS_EACH)],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for name in names]
    time.sleep(1.5)  # every program is up and waiting
    (folder / "start").write_text("go", encoding="utf-8")
    ended = [program.communicate(timeout=180) for program in programs]
    said = [out.strip() for out, err in ended]
    errors = " | ".join(err.strip().splitlines()[-1] for out, err in ended if err.strip())
    check(f"{PROGRAMS} programs: each one's {CARDS_EACH} claims went through",
          said == [str(CARDS_EACH)] * PROGRAMS and not errors, f"{said} {errors}")
    bank = read(folder / "lab_ideas.json")
    kept = sum(1 for card in bank["cards"] if card.get("status") == "claimed"
               and card.get("claimed_by") == f"job-{card['id']}")
    check(f"{PROGRAMS} programs: the bank holds all {PROGRAMS * CARDS_EACH} claims",
          kept == PROGRAMS * CARDS_EACH, f"{kept} of {PROGRAMS * CARDS_EACH}")
    left = sorted(path.name for path in folder.iterdir())
    check("the folder holds the bank, its lock file and nothing half-written",
          left == ["lab_ideas.json", "lab_ideas.lock", "start"], str(left))


def test_one_turn_at_a_time(folder):
    real_bank, real_wait = lab_ideas.IDEAS, lab_ideas.LOCK_WAIT
    lab_ideas.IDEAS = folder / "lab_ideas.json"
    lab_ideas.IDEAS.write_text(json.dumps({"cards": [{"id": "one", "status": "open"}]}), encoding="utf-8")
    try:
        with lab_ideas.changing():
            with lab_ideas.changing():  # a changing function that calls another one must not wait for itself
                inner = True
        check("a turn inside a turn does not wait", inner)
        # another program holds the turn and never gives it back: after LOCK_WAIT the change is made, and said
        other = open(lab_ideas.IDEAS.with_suffix(".lock"), "a+b")
        lab_ideas._take_turn(other)
        lab_ideas.LOCK_WAIT = 0.3
        said = io.StringIO()
        began = time.monotonic()
        with contextlib.redirect_stderr(said):
            claimed = lab_ideas.claim("one", "job-one")
        waited = time.monotonic() - began
        lab_ideas._end_turn(other)
        check("a turn that never comes: the program waits LOCK_WAIT, then changes the bank and says so",
              claimed and 0.3 <= waited < 5 and "without one" in said.getvalue()
              and read(lab_ideas.IDEAS)["cards"][0].get("claimed_by") == "job-one",
              f"claimed={claimed} waited={waited:.2f} said={said.getvalue()!r}")
        lab_ideas.LOCK_WAIT = real_wait
        began = time.monotonic()
        released = lab_ideas.release({"id": "job-one", "idea_id": "one"})
        check("the turn is free again once the other program lets go",
              released == "open" and time.monotonic() - began < 5, f"{released}")
    finally:
        lab_ideas.IDEAS, lab_ideas.LOCK_WAIT = real_bank, real_wait
    source = (HERE / "lab_ideas.py").read_text(encoding="utf-8")
    blocks = re.split(r"\n{3,}", source)  # one block per function, with its decorator
    bare = [block.split("(", 1)[0] for block in blocks
            if "    save(bank)" in block and not block.startswith("@changes_bank\n")]
    check("every function that saves the bank takes a turn", not bare, str(bare))


if __name__ == "__main__":
    for test in (test_programs_do_not_lose_each_others_changes, test_one_turn_at_a_time):
        with tempfile.TemporaryDirectory() as temporary:
            try:
                test(Path(temporary))
            except Exception as error:  # a check that cannot even run is a failure, not a crash
                check(test.__name__, False, repr(error))
    print(f"{len(FAILURES)} failed" if FAILURES else "all checks passed")
    sys.exit(1 if FAILURES else 0)
