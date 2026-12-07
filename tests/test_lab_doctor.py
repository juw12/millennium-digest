"""Checks the lab doctor on a made-up lab: when it orders a repair, and when it must stay quiet.

    python tests/test_lab_doctor.py

Nothing real is asked or posted: pool.log lines and scheduled tasks are handed in, the state file lives in a
temporary folder and the poster is a list. Exit code 0 = all checks passed, 1 = at least one failed.
"""
import datetime as dt
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import lab_doctor  # noqa: E402

FAILURES = []
NOW = dt.datetime(2026, 12, 7, 12, 55)
FULL = "drive nearly full: no new jobs until the disk guard has freed space"
RUNNING = 0x41301


def check(name, passed, detail=""):
    print(("ok   " if passed else "FAIL ") + name + (f": {detail}" if detail and not passed else ""))
    if not passed:
        FAILURES.append(name)


def pool_lines(texts, last=NOW, step=10):
    """One pool.log line per text, `step` minutes apart, the last one at `last`."""
    first = last - dt.timedelta(minutes=step * (len(texts) - 1))
    return [f"{first + dt.timedelta(minutes=step * index):%Y-%m-%d %H:%M}  {text}" for index, text in enumerate(texts)]


def task(name, result, last_run):
    return {"name": name, "result": result, "last_run": last_run}


def new_state():
    return {"tasks": {}, "posted": {}}


def test_pool():
    start = "start lab_erdos_261203_1 on opencode (pid 1)"
    problem = lab_doctor.pool_problem(pool_lines([start] + [FULL] * 9), NOW)
    check("an hour of refusals is a pause", bool(problem) and problem["key"] == "pool")
    check("the pause is dated from its first refusal", bool(problem) and "since 2026-12-07 11:35" in problem["text"],
          str(problem))
    check("the reason is quoted", bool(problem) and "drive nearly full" in problem["text"])
    check("five refusals are not yet a pause", lab_doctor.pool_problem(pool_lines([start] + [FULL] * 5), NOW) is None)
    check("a started job ends the pause", lab_doctor.pool_problem(pool_lines([FULL] * 8 + [start]), NOW) is None)
    unreachable = ["model unreachable: no OpenCode job started"] * 9
    check("an unreachable model is not a pause the doctor can cure",
          lab_doctor.pool_problem(pool_lines(unreachable), NOW) is None)
    errors = ["pool error: OSError: [Errno 28] No space left on device"] * 7
    check("a row of pool errors is a pause", lab_doctor.pool_problem(pool_lines(errors), NOW) is not None)
    old = pool_lines([FULL] * 9, last=NOW - dt.timedelta(hours=3))
    check("an old tail is history", lab_doctor.pool_problem(old, NOW) is None)
    burst = pool_lines([FULL] * 9, step=1)
    check("nine refusals inside ten minutes are not an hour", lab_doctor.pool_problem(burst, NOW) is None)
    check("an empty log is no problem", lab_doctor.pool_problem([], NOW) is None)


def test_tasks():
    state = new_state()
    first = lab_doctor.task_problems([task("Millennium backup", 1, "2026-11-30T12:30:00")], state)
    check("one failed run is not a problem", first == [])
    again = lab_doctor.task_problems([task("Millennium backup", 1, "2026-11-30T12:30:00")], state)
    check("the same run is not counted twice", again == [] and state["tasks"]["Millennium backup"]["fails"] == 1)
    running = lab_doctor.task_problems([task("Millennium backup", RUNNING, "2026-12-07T12:30:00")], state)
    check("a run in progress changes nothing", running == [] and state["tasks"]["Millennium backup"]["fails"] == 1)
    second = lab_doctor.task_problems([task("Millennium backup", 1, "2026-12-07T12:30:00")], state)
    check("two failed runs in a row are a problem", len(second) == 1 and second[0]["key"] == "task:Millennium backup")
    check("the evidence names the task and the result",
          bool(second) and '"Millennium backup" failed 2 runs in a row' in second[0]["text"] and "result 1" in second[0]["text"])
    passed = lab_doctor.task_problems([task("Millennium backup", 0, "2026-12-08T12:30:00")], state)
    check("a good run clears the count", passed == [] and state["tasks"]["Millennium backup"]["fails"] == 0)
    state = new_state()
    for run in ("2026-12-06T07:05:00", "2026-12-06T19:05:00"):
        quiet = lab_doctor.task_problems([task("Millennium updates", 0x41303, run)], state)
    check("Task Scheduler's own status codes are not failures", quiet == [])
    check("a task that never ran is skipped", lab_doctor.task_problems([task("Millennium new", 1, "")], new_state()) == [])


def test_round(folder):
    lab_doctor.STATE = folder / "lab_doctor.json"
    told = []
    lab_doctor._tell_juwen = lambda problem: told.append(problem["key"])
    posted = []

    def poster(goal):
        posted.append(goal)
        return True

    paused = pool_lines([FULL] * 9)
    failing = [task("Millennium squares search", 3, "2026-12-05T23:00:00")]
    lab_doctor.check(now=NOW, pool_lines=[], tasks=failing, poster=poster)
    failing = [task("Millennium squares search", 3, "2026-12-06T23:00:00")]

    dry = lab_doctor.check(dry_run=True, now=NOW, pool_lines=paused, tasks=failing, poster=poster)
    check("a dry run reports both problems", len(dry) == 2 and all("would order" in line for line in dry), str(dry))
    check("a dry run posts nothing", posted == [])

    lines = lab_doctor.check(now=NOW, pool_lines=paused, tasks=failing, poster=poster)
    check("both repairs are ordered", len(posted) == 2 and len(lines) == 2, str(lines))
    check("the goal carries the evidence and the rules",
          "no job since" in posted[0] and "REPAIR.md" in posted[0] and "Millennium squares search" in posted[1])
    check("the goal is one line", all("\n" not in goal for goal in posted))

    later = NOW + dt.timedelta(hours=2)
    lab_doctor.check(now=later, pool_lines=pool_lines([FULL] * 9, last=later), tasks=failing, poster=poster)
    check("the same problems are not ordered again inside the cooldown", len(posted) == 2)

    next_day = NOW + dt.timedelta(hours=25)
    lab_doctor.check(now=next_day, pool_lines=pool_lines([FULL] * 9, last=next_day), tasks=failing, poster=poster)
    check("a pause that outlives a day is ordered again, the task not yet", len(posted) == 3 and "no job since" in posted[2])

    after_three_days = NOW + dt.timedelta(hours=73)
    lab_doctor.check(now=after_three_days, pool_lines=[], tasks=failing, poster=poster)
    check("a task that still fails after three days is ordered again", len(posted) == 4)

    lab_doctor.STATE = folder / "refused.json"
    lab_doctor.check(now=NOW, pool_lines=[], tasks=[task("Millennium backup", 1, "2026-11-30T12:30:00")], poster=poster)
    refused = lab_doctor.check(now=NOW, pool_lines=[], tasks=[task("Millennium backup", 1, "2026-12-07T12:30:00")],
                               poster=lambda goal: False)
    check("a refused goal reaches Juwen instead", told == ["task:Millennium backup"] and "Juwen notified" in refused[0],
          str(refused))
    check("the repair rules exist", lab_doctor.RULES.exists())


def main():
    test_pool()
    test_tasks()
    with tempfile.TemporaryDirectory() as folder:
        test_round(Path(folder))
    print(f"\n{len(FAILURES)} failed" if FAILURES else "\nall checks passed")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
