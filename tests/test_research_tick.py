"""Checks the nightly tick and the empty-queue start on a made-up lab.

    python tests/test_research_tick.py

Nothing real is queued: the four steps are lists, the log and the result file live in a temporary folder,
and the queue start is read through a temporary research folder. Exit code 0 = all checks passed, 1 = one failed.
"""
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import lab  # noqa: E402
import lab_ideas  # noqa: E402
import research_tick  # noqa: E402
import slot_balance  # noqa: E402

FAILURES = []


def check(name, passed, detail=""):
    print(("ok   " if passed else "FAIL ") + name + (f": {detail}" if detail and not passed else ""))
    if not passed:
        FAILURES.append(name)


def in_temp_logs(folder):
    """Point the tick's files at a temporary folder and give back what it had."""
    was = {name: getattr(research_tick, name) for name in ("LOG_DIR", "LOG", "RESULT", "LOCK")}
    research_tick.LOG_DIR = folder
    research_tick.LOG = folder / "research_tick.log"
    research_tick.RESULT = folder / "research_tick.json"
    research_tick.LOCK = folder / "research_tick.lock"
    return was


def test_tick():
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        was = in_temp_logs(folder)
        try:
            asked = []

            def plan():
                asked.append("plan")
                return ["lab_erdos_261217_1"]

            def hand():
                asked.append("hand")
                return ["daily_20261217"]

            def state():
                asked.append("state")
                return []

            out = research_tick.tick(steps={"plan": plan, "hand": hand, "state": state})
            check("every step runs in order", asked == ["plan", "hand", "state"], str(asked))
            check("the queued jobs are reported", out["queued"] == ["lab_erdos_261217_1"], str(out))
            check("the handed-over jobs are reported", out["bridged"] == ["daily_20261217"], str(out))
            check("a good tick has no errors", out["errors"] == {}, str(out["errors"]))
            written = json.loads((folder / "research_tick.json").read_text(encoding="utf-8"))
            check("the result file keeps what happened", written["queued"] == ["lab_erdos_261217_1"], str(written))
            log = (folder / "research_tick.log").read_text(encoding="utf-8")
            check("the log has one line per step", log.count("  ") >= 3 and "plan: queued" in log, log)
        finally:
            for name, value in was.items():
                setattr(research_tick, name, value)


def test_one_broken_step():
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        was = in_temp_logs(folder)
        try:
            def boom():
                raise OSError("[Errno 28] No space left on device")

            seen = []

            def hand():
                seen.append("hand")
                return []

            out = research_tick.tick(steps={"plan": boom, "hand": hand, "state": lambda: []})
            check("a broken step is named", "plan" in out["errors"] and "No space" in out["errors"]["plan"],
                  str(out["errors"]))
            check("the steps after it still run", seen == ["hand"], str(seen))
            check("a broken step does not claim success", "plan" not in out["ok"], str(out["ok"]))
            log = (folder / "research_tick.log").read_text(encoding="utf-8")
            check("the traceback is in the log for the next repair",
                  "ERROR plan" in log and "research_tick.py" in log and "OSError: [Errno 28]" in log, log)
        finally:
            for name, value in was.items():
                setattr(research_tick, name, value)


def test_missing_queue_starts_one():
    """A research folder with no research_queue.json is not a lab whose departments are all busy."""
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        queue = root / "research_queue.json"
        departments = root / "departments.json"
        departments.write_text(json.dumps({"departments": [
            {"id": "erdos", "name": "Erdos Bench", "bot": "Paul", "slots": 1},
        ]}), encoding="utf-8")
        was = {name: getattr(lab, name) for name in ("QUEUE", "DEPARTMENTS")}
        was_ideas = {name: getattr(lab_ideas, name) for name in ("reconcile", "_load_quiet", "claim")}
        was_slots = {name: getattr(slot_balance, name) for name in ("ensure_today", "apply", "internal_cap")}
        was_plan = lab.plan_job
        try:
            lab.QUEUE, lab.DEPARTMENTS = queue, departments
            lab_ideas.reconcile = lambda jobs: None
            lab_ideas._load_quiet = lambda: {"cards": []}
            lab_ideas.claim = lambda card_id, job_id: None
            slot_balance.ensure_today = lambda config, jobs, today, dry_run: None
            slot_balance.apply = lambda config, today: None
            slot_balance.internal_cap = lambda config: None
            lab.plan_job = lambda dept, jobs, today, number, config, frontier_only=False: {
                "id": f"lab_{dept['id']}_{today:%y%m%d}_{number}", "dept": dept["id"], "status": "needs_ai",
                "title": "a made-up job", "dept_name": dept["name"], "bot": dept["bot"],
            }
            created = lab.ensure_jobs()
            check("a missing queue is filled, not read as busy", created == ["lab_erdos_261217_1"] or
                  (len(created) == 1 and created[0].startswith("lab_erdos_")), str(created))
            check("the queue file now exists", queue.exists())
            saved = json.loads(queue.read_text(encoding="utf-8")) if queue.exists() else {}
            check("the new job is in the queue", [job["id"] for job in saved.get("jobs", [])] == created, str(saved))
        finally:
            lab.QUEUE, lab.DEPARTMENTS = was["QUEUE"], was["DEPARTMENTS"]
            lab.plan_job = was_plan
            for name, value in was_ideas.items():
                setattr(lab_ideas, name, value)
            for name, value in was_slots.items():
                setattr(slot_balance, name, value)


def test_dry_run_says_so():
    """A dry run in the log must not read like a real night: the next repair relies on that log."""
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        was = in_temp_logs(folder)
        try:
            out = research_tick.tick(dry_run=True, steps={"plan": lambda: ["lab_erdos_261217_1"],
                                                          "hand": lambda: [], "state": lambda: []})
            log = (folder / "research_tick.log").read_text(encoding="utf-8")
            check("a dry run writes no result file", not (folder / "research_tick.json").exists(), log)
            check("the log says the night was not run", "would plan: would queue" in log, log)
            check("a dry run still reports what it found", out["queued"] == ["lab_erdos_261217_1"], str(out))
        finally:
            for name, value in was.items():
                setattr(research_tick, name, value)


def test_status():
    """`status` is what the next repair reads first: it must say out loud when the lab cannot run."""
    tick = {"name": research_tick.TASK_NAME, "state": "Ready", "result": 0,
            "last_run": "2026-12-17T09:25:25", "next_run": "2026-12-18T02:00:00"}
    jobs = [{"id": "a", "status": "needs_ai"}, {"id": "b", "status": "running"}, {"id": "c", "status": "done"}]
    last = {"at": "2026-12-17T09:25:25", "ok": ["plan", "hand", "state"], "errors": {}, "queued": ["a", "b"]}
    text = "\n".join(research_tick.status(tasks=[tick], jobs=jobs, last=last, protocol=True))
    check("a passing task is called fine", "fine" in text and "FAILED" not in text, text)
    check("the next run is shown", "2026-12-18T02:00:00" in text, text)
    check("the queue counts the open jobs only", "2 open of 3 jobs" in text, text)
    check("the last tick is shown", "3 steps ok" in text and "2 queued" in text, text)

    failed = dict(tick, result=1)
    text = "\n".join(research_tick.status(tasks=[failed], jobs=jobs, last=last, protocol=True))
    check("a failed run is called failed", "FAILED (result 1" in text, text)
    check("the log to read is named", "research_tick.log" in text, text)

    text = "\n".join(research_tick.status(tasks=[], jobs=jobs, last={}, protocol=False))
    check("a missing task says how to make it", "not registered" in text and "install" in text, text)
    check("a missing protocol is called out", "MISSING" in text, text)
    check("no result file is said plainly", "has not run in this folder" in text, text)
    check("queued jobs with no worker are called out", "wait for a worker" in text, text)

    quiet = "\n".join(research_tick.status(tasks=[tick], jobs=[], last=last, protocol=True))
    check("an empty queue says nothing waits", "nothing is queued" in quiet, quiet)


def test_dashboard_shows_the_tick():
    """The dashboard's "Last nightly tick" tile is how a failed night becomes visible without reading a log."""
    import dashboard

    was = dashboard.TICK_RESULT
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        good, bad, missing = folder / "good.json", folder / "bad.json", folder / "none.json"
        good.write_text(json.dumps({"at": "2026-12-17T09:25:40", "ok": ["plan", "hand", "state"],
                                    "errors": {}, "queued": ["a", "b"]}), encoding="utf-8")
        bad.write_text(json.dumps({"at": "2026-12-15T02:00:07", "ok": ["hand", "state"],
                                   "errors": {"plan": "OSError: [Errno 28] No space left on device"},
                                   "queued": []}), encoding="utf-8")
        try:
            dashboard.TICK_RESULT = good
            value, note, tone = dashboard.last_tick_summary()
            check("a good night reads OK on the dashboard", value == "OK" and tone == "good", f"{value}/{tone}/{note}")
            check("the dashboard says what the night queued", "2 jobs queued" in note, note)
            dashboard.TICK_RESULT = bad
            value, note, tone = dashboard.last_tick_summary()
            check("a failed night says check the log", value == "Check log" and tone == "bad", f"{value}/{tone}")
            check("the dashboard names the step that failed", "plan failed" in note, note)
            dashboard.TICK_RESULT = missing
            check("no result file means no tile, not a false OK", dashboard.last_tick_summary() is None)
        finally:
            dashboard.TICK_RESULT = was


def test_install_script():
    """The task the repair registers: daily at 02:00, this script, pythonw, on battery, never two at once."""
    script = research_tick.task_script(r"C:\Python313\pythonw.exe", script=r"E:\lab\automation\research_tick.py")
    check("the task keeps its name", "'Millennium research tick'" in script, script)
    check("it runs daily at 02:00", "-Daily -At '02:00'" in script, script)
    check("it runs this script with pythonw", "pythonw.exe" in script and "research_tick.py" in script, script)
    check("it catches up after a missed night", "-StartWhenAvailable" in script, script)
    check("it runs on a laptop's battery", "-AllowStartIfOnBatteries" in script, script)
    check("it never runs twice at once", "-MultipleInstances IgnoreNew" in script, script)


if __name__ == "__main__":
    test_tick()
    test_one_broken_step()
    test_missing_queue_starts_one()
    test_status()
    test_dashboard_shows_the_tick()
    test_install_script()
    print(f"\n{len(FAILURES)} failed" if FAILURES else "\nall checks passed")
    sys.exit(1 if FAILURES else 0)
