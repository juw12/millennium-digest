"""Lab doctor: when the lab stands still or a scheduled task keeps failing, an AI is sent to repair it.

Why (Juwen, 2026-12-07): from 4 to 7 December the pool refused every job because one runaway output file had
filled the drive, the weekly backup failed twice and two nightly tasks failed for a week. Nothing was broken
beyond repair, but nobody was told to repair it. "If it happens again, fix it without asking."

Every 30 minutes (ai_watchdog.py calls check()) this looks for two things:

  pool paused    the last PAUSE_TICKS lines of logs/pool.log are all refusals ("... no new jobs ...") or pool
                 errors, spread over PAUSE_MINUTES or more. "model unreachable" does not count: with no model
                 there is no AI to send.
  task failing   a scheduled task named "Millennium ..." ended with an error on FAIL_RUNS runs in a row. One
                 failed run is not a problem; the next run often passes.

For each problem it posts ONE repair goal to the Cairn autopilot queue (the always-on agent that already works
the lab's other AI jobs), with the evidence in the goal and the rules in REPAIR.md. Then it stays quiet about
that problem for its cooldown, so a repair that takes a day is not ordered twice. If Cairn does not take the
goal, Juwen gets one email instead.

State: logs/lab_doctor.json (not tracked). Log lines go to the watchdog's log.

    python lab_doctor.py            check now, post what is new
    python lab_doctor.py --dry-run  print what would be posted, change nothing
"""
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
POOL_LOG = HERE / "logs" / "pool.log"
STATE = HERE / "logs" / "lab_doctor.json"
RULES = HERE / "REPAIR.md"

PAUSE_TICKS = 6          # the pool ticks every 10 minutes
PAUSE_MINUTES = 50
FRESH_MINUTES = 45       # an old tail is history, not a pause that is still going on
FAIL_RUNS = 2
COOLDOWN_HOURS = {"pool": 24, "task": 72}
TASK_FILTER = "Millennium*"
# Task Scheduler's own "nothing went wrong" answers: 0, and 0x41300-0x41306 (ready, running, disabled,
# has not run yet, no more runs, not scheduled, stopped by the user).
FINE_RESULTS = {0} | set(range(0x41300, 0x41307))
RUNNING = 0x41301


def _read_state():
    try:
        state = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    state.setdefault("tasks", {})
    state.setdefault("posted", {})
    return state


def _write_state(state):
    STATE.parent.mkdir(exist_ok=True)
    temp = STATE.with_suffix(".tmp")
    temp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    temp.replace(STATE)


def _stamp(line):
    try:
        return dt.datetime.strptime(line[:16], "%Y-%m-%d %H:%M")
    except ValueError:
        return None


def _refusal(line):
    text = line[16:].strip()
    return "no new jobs" in text or text.startswith("pool error")


def pool_problem(lines, now):
    """The pause that is going on right now, or None. `lines`: pool.log, oldest first."""
    lines = [line for line in lines if _stamp(line)]
    tail = lines[-PAUSE_TICKS:]
    if len(tail) < PAUSE_TICKS or not all(_refusal(line) for line in tail):
        return None
    if (now - _stamp(tail[-1])).total_seconds() > FRESH_MINUTES * 60:
        return None
    if (_stamp(tail[-1]) - _stamp(tail[0])).total_seconds() < PAUSE_MINUTES * 60:
        return None
    since = _stamp(tail[0])
    for line in reversed(lines):
        if not _refusal(line):
            break
        since = _stamp(line)
    reason = tail[-1][16:].strip()[:160]
    return {
        "key": "pool",
        "kind": "pool",
        "text": f"the lab pool has started no job since {since:%Y-%m-%d %H:%M}; logs/pool.log says: {reason}",
    }


def scheduled_tasks():
    """[{name, result, last_run}] for the lab's scheduled tasks; [] when Task Scheduler cannot be asked."""
    script = (
        f"Get-ScheduledTask -TaskName '{TASK_FILTER}' | ForEach-Object {{ $i = $_ | Get-ScheduledTaskInfo; "
        "[pscustomobject]@{ name = $_.TaskName; result = [int64]$i.LastTaskResult; "
        "last_run = $(if ($i.LastRunTime) { $i.LastRunTime.ToString('s') } else { '' }) } } | ConvertTo-Json -Compress"
    )
    try:
        done = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        found = json.loads(done.stdout or "[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    return found if isinstance(found, list) else [found]


def task_problems(tasks, state):
    """Counts failed runs in a row per task (in `state`) and returns the tasks at FAIL_RUNS or more."""
    problems = []
    for task in tasks:
        name, last_run = str(task.get("name") or ""), str(task.get("last_run") or "")
        if not name or not last_run:
            continue
        result = int(task.get("result") or 0)
        if result == RUNNING:  # the run has no verdict yet: count it when it has ended
            continue
        seen = state["tasks"].setdefault(name, {"last_run": "", "fails": 0})
        failed = result not in FINE_RESULTS
        if last_run != seen["last_run"]:  # a run this program has not counted yet
            seen["fails"] = seen["fails"] + 1 if failed else 0
            seen["last_run"] = last_run
        elif not failed:
            seen["fails"] = 0
        if failed and seen["fails"] >= FAIL_RUNS:
            problems.append({
                "key": f"task:{name}",
                "kind": "task",
                "text": (f'the scheduled task "{name}" failed {seen["fails"]} runs in a row '
                         f'(last run {last_run}, result {task.get("result")})'),
            })
    return problems


def _due(problem, state, now):
    posted = state["posted"].get(problem["key"])
    if not posted:
        return True
    try:
        age = now - dt.datetime.fromisoformat(posted)
    except ValueError:
        return True
    return age.total_seconds() >= COOLDOWN_HOURS[problem["kind"]] * 3600


def goal_text(problem):
    return (
        f"Millennium lab self-repair: {problem['text']}. Find the cause, repair it so that it does not come back, "
        f"and check the repair on the live lab. Read {RULES} first and keep to its rules."
    )


def post(goal):
    """Hands the goal to the Cairn autopilot queue. True when Cairn took it."""
    import ai_bridge

    try:
        done = subprocess.run(
            [str(ai_bridge.PYTHON), "-m", "cairn", "--root", str(ai_bridge.VAULT), "autopilot", "add",
             "--workdir", str(HERE), goal],
            cwd=ai_bridge.CAIRN_APP, capture_output=True, text=True, encoding="utf-8", timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def _tell_juwen(problem):
    try:
        import notify_juwen

        notify_juwen.notify(
            f"lab_doctor:{problem['key']}", "Millennium lab needs a repair",
            f"The lab doctor found a problem and could not hand it to the repair agent: {problem['text']}.",
            min_hours=24,
        )
    except Exception:  # a notice that cannot be sent must not stop the watchdog
        pass


def check(dry_run=False, now=None, pool_lines=None, tasks=None, poster=post):
    """One round. Returns the lines to log. The keyword arguments let the tests hand in a made-up lab."""
    now = now or dt.datetime.now()
    state = _read_state()
    if pool_lines is None:
        try:
            pool_lines = POOL_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]
        except OSError:
            pool_lines = []
    problems = [problem for problem in [pool_problem(pool_lines, now)] if problem]
    problems += task_problems(scheduled_tasks() if tasks is None else tasks, state)
    lines = []
    for problem in problems:
        if not _due(problem, state, now):
            continue
        if dry_run:
            lines.append(f"lab doctor would order a repair: {problem['text']}")
            continue
        if poster(goal_text(problem)):
            lines.append(f"lab doctor ordered a repair: {problem['text']}")
        else:
            _tell_juwen(problem)
            lines.append(f"lab doctor could not order a repair (Cairn refused), Juwen notified: {problem['text']}")
        state["posted"][problem["key"]] = now.isoformat(timespec="seconds")
    if not dry_run:
        _write_state(state)
    return lines


if __name__ == "__main__":
    for line in check(dry_run="--dry-run" in sys.argv) or ["lab doctor: nothing to repair"]:
        print(line)
