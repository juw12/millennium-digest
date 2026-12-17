"""The lab's daily tick: today's plan, handed to the workers, and one line of proof in a log.

- Daily at 02:00 (scheduled task "Millennium research tick", working folder = the research folder).
- Create or replace that task once: python research_tick.py install
- Is it still good? python research_tick.py status   (task, last result, queue, protocol, whoever runs the jobs)
- Run by hand: python research_tick.py        (or --dry-run: say what it would queue, change nothing)

Why it is a file in this repo (2026-12-17): the tick used to live only in the research folder, outside git.
When that folder lost its scripts and state on 2026-12-16 nothing could be restored, and five nightly runs
ended with result 1 without leaving a single line behind. So the tick is code here now, it writes a log and a
result file every night, and a step that breaks records its traceback instead of dying quietly.

What it does, in order. Each step stands on its own: a broken one is logged and the next still runs.

    plan    lab.ensure_jobs()      one open job for every department that has a free slot
    hand    ai_bridge.bridge()     jobs that need an AI go to the Cairn autopilot queue
    state   lab.write_state()      the live lab page reads what was queued
    log     logs/research_tick.log one line per step; logs/research_tick.json the last result

Exit code: 0 when every step ran (even if nothing was due), 1 when a step raised.
"""
import datetime as dt
import json
import os
import subprocess
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
LOG_DIR = HERE / "logs"
LOG = LOG_DIR / "research_tick.log"
RESULT = LOG_DIR / "research_tick.json"
LOCK = LOG_DIR / "research_tick.lock"
STALE_HOURS = 6  # a lock older than this is a dead run, not a busy one
TASK_NAME = "Millennium research tick"
TASK_AT = "02:00"        # the night's plan is ready before the 02:00 pool workers wake
TASK_LIMIT_MINUTES = 30
POOL_TASK = "Millennium lab pool"   # the task that runs the jobs the tick queues
PROTOCOL = ROOT / "AI_JOB_PROTOCOL.md"
OPEN = ("needs_ai", "running")
FINE_RESULTS = {0}


def log(text):
    LOG_DIR.mkdir(exist_ok=True)
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(f"{dt.datetime.now():%Y-%m-%d %H:%M}  {text}\n")


def _hold():
    """True when a run is already going. The task never starts two at once; a hand run might."""
    try:
        age = dt.datetime.now() - dt.datetime.fromtimestamp(LOCK.stat().st_mtime)
        if age.total_seconds() < STALE_HOURS * 3600:
            return True
    except OSError:
        pass
    LOG_DIR.mkdir(exist_ok=True)
    LOCK.write_text(dt.datetime.now().isoformat(timespec="seconds"), encoding="utf-8")
    return False


def _release():
    try:
        LOCK.unlink()
    except OSError:
        pass


def tick(today=None, dry_run=False, steps=None):
    """One nightly tick. `steps` lets the test hand in its own four functions."""
    import ai_bridge
    import lab

    steps = steps or {
        "plan": lambda: lab.ensure_jobs(today, dry_run),
        "hand": lambda: ai_bridge.bridge(today) if not dry_run else [],
        "state": lambda: lab.write_state(today) and [],
    }
    done, errors, out = [], {}, {"queued": [], "bridged": []}
    would = "would " if dry_run else ""
    give = "give" if dry_run else "gave"
    for name in ("plan", "hand", "state"):
        try:
            made = steps[name]() or []
        except Exception as error:  # one broken step must not silence the others, and it must be readable next time
            errors[name] = f"{type(error).__name__}: {error}"
            log(f"ERROR {name}: {errors[name]}")
            for line in traceback.format_exc().rstrip().splitlines()[-6:]:
                log(f"      {line}")
            continue
        done.append(name)
        if name == "plan":
            out["queued"] = list(made)
            log(f"{would}plan: {would}queued {', '.join(made) if made else 'nothing (every department busy)'}")
        elif name == "hand":
            out["bridged"] = list(made)
            log(f"{would}hand: {give} the agent {', '.join(made) if made else 'nothing (nothing due)'}")
        else:
            log(f"{would}state: {would}give the lab page today's plan" if dry_run
                else "state: the lab page has today's plan")
    out.update({"ok": done, "errors": errors, "dry_run": dry_run,
                "at": dt.datetime.now().isoformat(timespec="seconds")})
    if not dry_run:
        LOG_DIR.mkdir(exist_ok=True)
        temp = RESULT.with_name(RESULT.name + ".tmp")
        temp.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        temp.replace(RESULT)
    return out


def task_script(runner, script=None, folder=None):
    """The PowerShell that creates the task, replacing an older one of the same name.

    The same recipe as selfupdate.py: replaced in place, caught up after sleep (-StartWhenAvailable), never two
    at once, ended after 30 minutes, and it runs on battery because the lab's PC is a laptop. A task made with
    plain `schtasks /Create` would stop on battery power.
    """
    script = str(script or Path(__file__).resolve())
    folder = str(folder or HERE)

    def quoted(value):
        return "'" + str(value).replace("'", "''") + "'"  # PowerShell: a quote inside single quotes is doubled

    return f"""
$action = New-ScheduledTaskAction -Execute {quoted(runner)} -Argument {quoted(f'"{script}"')} -WorkingDirectory {quoted(folder)}
$daily = New-ScheduledTaskTrigger -Daily -At {quoted(TASK_AT)}
$logon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes {TASK_LIMIT_MINUTES}) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName {quoted(TASK_NAME)} -Action $action -Trigger @($daily, $logon) -Settings $settings `
    -Description 'Plans the Millennium lab day at 02:00: one job per free department, jobs for the agent, the lab page. Logs every step.' -Force | Out-Null
Get-ScheduledTask -TaskName {quoted(TASK_NAME)} | Select-Object TaskName, State
"""


def install():
    """Create or replace the scheduled task. Returns the exit code: 0 when Task Scheduler shows the task."""
    if os.name != "nt":
        print("The scheduled task is made with Windows Task Scheduler. Nothing was installed on this computer.")
        return 1
    hidden = Path(sys.executable).with_name("pythonw.exe")  # no console window at 02:00
    runner = hidden if hidden.exists() else Path(sys.executable)
    created = subprocess.run(["powershell", "-NoProfile", "-Command", task_script(runner)],
                             capture_output=True, text=True)
    print((created.stdout or created.stderr).strip() or f"powershell exit {created.returncode}")
    return created.returncode


def _powershell(script, timeout=90):
    """Whatever PowerShell printed, or "" when it could not be asked."""
    try:
        done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout or ""


def scheduled(family="Millennium*"):
    """[{name, state, result, last_run, next_run}] for the lab's tasks; [] when Task Scheduler cannot be asked.

    The same query as lab_doctor.scheduled_tasks(), one filter wider so `status` can see the pool as well.
    """
    script = (
        f"Get-ScheduledTask -TaskName '{family}' -ErrorAction SilentlyContinue | ForEach-Object {{ "
        "$i = $_ | Get-ScheduledTaskInfo; "
        "[pscustomobject]@{ name = $_.TaskName; state = [string]$_.State; result = [int64]$i.LastTaskResult; "
        "last_run = $(if ($i.LastRunTime) { $i.LastRunTime.ToString('s') } else { '' }); "
        "next_run = $(if ($i.NextRunTime) { $i.NextRunTime.ToString('s') } else { '' }) } } | ConvertTo-Json -Compress"
    )
    try:
        found = json.loads(_powershell(script) or "[]")
    except ValueError:
        return []
    return found if isinstance(found, list) else [found]


def _json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def status(tasks=None, jobs=None, last=None, protocol=None):
    """The tick in plain lines: is its task registered and did it pass, what waits in the queue, what it last did.

    `tasks`, `jobs`, `last` and `protocol` let a test hand in a made-up lab.
    """
    tasks = scheduled() if tasks is None else tasks
    if jobs is None:
        jobs = _json(ROOT / "research_queue.json").get("jobs", [])
    last = _json(RESULT) if last is None else last
    protocol = PROTOCOL.exists() if protocol is None else protocol
    tick = next((task for task in tasks if task.get("name") == TASK_NAME), None)
    pool = next((task for task in tasks if task.get("name") == POOL_TASK), None)
    lines = ["Millennium research tick"]
    if tick:
        result = int(tick.get("result") or 0)
        verdict = "fine" if result in FINE_RESULTS else f"FAILED (result {result}: read {LOG.name})"
        lines.append(f"  task      {tick.get('state') or 'unknown state'}, last run {tick.get('last_run') or 'never'}"
                     f" -> {verdict}, next run {tick.get('next_run') or 'not scheduled'}")
    else:
        lines.append(f"  task      not registered: run `python {Path(__file__).name} install`")
    if last:
        queued = len(last.get("queued") or [])
        errors = last.get("errors") or {}
        state = f"{len(last.get('ok') or [])} steps ok" + (f", failed {', '.join(errors)}" if errors else "")
        lines.append(f"  last tick {last.get('at') or '?'}: {state}, {queued} queued")
    else:
        lines.append(f"  last tick no result file yet ({RESULT.name}): it has not run in this folder")
    open_jobs = [job for job in jobs if job.get("status") in OPEN]
    lines.append(f"  queue     {len(open_jobs)} open of {len(jobs)} jobs in research_queue.json")
    lines.append(f"  protocol  {'AI_JOB_PROTOCOL.md is there' if protocol else 'AI_JOB_PROTOCOL.md is MISSING: the workers have no rules to follow'}")
    if not jobs and not open_jobs:
        lines.append("  workers   nothing is queued, so nothing is waiting")
    elif pool:
        lines.append(f"  workers   {pool.get('name')}: {pool.get('state') or '?'}, last run {pool.get('last_run') or 'never'}")
    else:
        lines.append(f"  workers   no \"{POOL_TASK}\" task: {len(open_jobs)} queued jobs wait for a worker")
    others = [task.get("name") for task in tasks if task.get("name") not in (TASK_NAME, POOL_TASK)]
    if others:
        lines.append("  also      " + ", ".join(sorted(others)))
    return lines


def main():
    if sys.argv[1:2] == ["install"]:
        return install()
    if sys.argv[1:2] == ["status"]:
        print("\n".join(status()))
        return 0
    dry_run = "--dry-run" in sys.argv

    if not dry_run and _hold():
        log("skipped: a tick is already running")
        print("a tick is already running")
        return 0
    try:
        out = tick(dry_run=dry_run)
    finally:
        if not dry_run:
            _release()
    print(("would queue: " if dry_run else "queued: ") + (", ".join(out["queued"]) or "nothing (every department busy)"))
    print("handed to the agent: " + (", ".join(out["bridged"]) or "nothing (nothing due)"))
    for step, text in out["errors"].items():
        print(f"step {step} failed: {text} (see {LOG})")
    return 0 if not out["errors"] else 1


if __name__ == "__main__":
    sys.exit(main())
