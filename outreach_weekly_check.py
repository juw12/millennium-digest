"""Read-only weekly outreach review helper (the tool the w48 review used, rebuilt after the 2026-12-17 wipe).

Prints the whole review in one report: this week's outreach job, the send caps against the ledger, what the
daily queue would do right now, the Review Panel verdicts of the last 7 days, and the lab results that could
carry ONE question to ONE researcher. Changes nothing. Run from anywhere:  python outreach_weekly_check.py
"""
import datetime as dt
import json
import re
import sys
from pathlib import Path

import outreach

TODAY = dt.date.today()


def _jobs():
    try:
        return json.loads(outreach.RESEARCH_QUEUE.read_text(encoding="utf-8")).get("jobs", [])
    except (OSError, ValueError):
        return []


def weekly_job_line():
    year, week, _ = TODAY.isocalendar()
    job_id = f"outreach_weekly_{year}w{week:02d}"
    job = next((j for j in _jobs() if j.get("id") == job_id), None)
    if job is None:
        return f"- {job_id}: not queued yet (the daily queue creates it on its next run)"
    return f"- {job_id}: status {job.get('status')}" + (f" | result: {str(job.get('result'))[:200]}" if job.get("result") else "")


def ledger_lines():
    ledger = outreach.load_ledger()
    contacts = ledger.get("contacts", [])
    if not contacts:
        return ["- ledger is EMPTY: the contact log was lost in the 2026-12-17 wipe and not rebuilt.",
                "  The send caps below therefore all read 0 and cannot protect anyone; do NOT rebuild the",
                "  ledger from guesses (fabricated 'declined'/'replied' states are worse than none)."]
    lines = [f"- ledger has {len(contacts)} contact(s)"]
    for days, limit in ((7, outreach.POLICY.get("max_new_contacts_per_7_days")),
                        (30, outreach.POLICY.get("max_new_drafts_per_30_days"))):
        if limit is None:
            continue
        used = len(outreach.new_contacts(ledger, days))
        lines.append(f"- new contacts last {days} days: {used} of {limit}")
    return lines


def queue_lines():
    return [f"- {line}" for line in outreach.run_queue(status_only=True)] or ["- nothing is waiting in outbox/outreach/"]


def panel_verdict_lines(days=7):
    """Review Panel verdicts written in the last `days` days, read from review_panel/*.md tables."""
    rows = []
    cutoff = TODAY - dt.timedelta(days=days)
    for md in sorted((outreach.ROOT / "review_panel").glob("*.md")):
        modified = dt.date.fromtimestamp(md.stat().st_mtime)
        if modified < cutoff:
            continue
        try:
            text = md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():  # table rows: | result | `job_id` | class | **verdict** |
            job = re.search(r"`(lab_[a-z]+_\d{6}_\d+)`", line)
            verdict = re.search(r"\*\*(pass|fix|fail)\*\*", line, re.IGNORECASE)
            if job and verdict and not line.lower().startswith("| result |"):
                rows.append((md.stem, job.group(1), verdict.group(1).lower(), modified.isoformat()))
    if not rows:
        return [f"- no Review Panel verdicts in the last {days} days"]
    seen = set()
    out = []
    for panel, job, verdict, date in sorted(rows, key=lambda r: (r[3], r[1])):
        if (job, verdict) in seen:  # the same verdict appears in the summary table and the detail section
            continue
        seen.add((job, verdict))
        out.append(f"- {job} reviewed by {panel} ({date}): **{verdict}**")
    return out


def _panel_verdicts():
    """Latest Review Panel verdict per lab job, read from review_panel/*.md tables (file mtime order)."""
    verdicts = {}
    for md in sorted((outreach.ROOT / "review_panel").glob("*.md"), key=lambda p: p.stat().st_mtime):
        try:
            text = md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            job = re.search(r"`(lab_[a-z]+_\d{6}_\d+)`", line)
            verdict = re.search(r"\*\*(pass|fix|fail)\*\*", line, re.IGNORECASE)
            if job and verdict and not line.lower().startswith("| result |"):
                verdicts[job.group(1)] = verdict.group(1).lower()
    return verdicts


def candidate_lines():
    """Finished lab results of the last 7 days that passed the Review Panel, and no outreach spec yet.

    Outreach may mention only results with a Review Panel verdict `pass` (AI_JOB_PROTOCOL.md), so a Referee
    pass alone is not a candidate.
    """
    cutoff = (TODAY - dt.timedelta(days=7)).isoformat()
    panel_verdicts = _panel_verdicts()
    specs_text = ""
    for path in outreach.QUEUE_DIR.glob("*.json"):
        if path.name.endswith("EVIDENCE.json"):
            continue
        try:
            specs_text += path.read_text(encoding="utf-8").lower()
        except OSError:
            pass
    lines = []
    for job in _jobs():
        if job.get("dept") in ("collab", "panel", "review", "director", "scout", "writer"):
            continue  # service jobs and co-work offers are not results to ask a researcher about
        finished = str(job.get("finished") or "")
        source = job
        if not finished:
            result_file = outreach.ROOT / "lab_results" / f"{job['id']}.json"  # pool has not merged it yet
            if result_file.exists():
                stamp = dt.date.fromtimestamp(result_file.stat().st_mtime).isoformat()
                if stamp >= cutoff:
                    finished = stamp
                    try:
                        source = {**job, **json.loads(result_file.read_text(encoding="utf-8"))}
                    except (OSError, ValueError):
                        continue
                else:
                    continue
            else:
                continue
        if finished[:10] < cutoff:
            continue
        verdicts = []
        if str(source.get("referee") or "").lower().startswith("pass"):
            verdicts.append("referee pass")
        pv = source.get("panel_verdict") or {}
        if isinstance(pv, dict):
            verdicts += [f"panel {k}: pass" for k, v in pv.items() if outreach._passed(v)]
        elif outreach._passed(pv):
            verdicts.append("panel pass")
        panel = panel_verdicts.get(job["id"])
        if panel == "pass" and "panel pass" not in verdicts:
            verdicts.append("panel pass")
        if not verdicts:
            continue
        if panel != "pass":
            lines.append(f"- {job['id']}: {', '.join(verdicts)}, panel verdict {panel or 'none yet'}"
                         " - not sendable (outreach needs a Review Panel pass)")
            continue
        if source.get("novelty") == "internal" or "internal" in str(source.get("claimed_novelty", "")).lower():
            lines.append(f"- {job['id']}: {', '.join(verdicts)} but class internal (a confirmation: does not clear the 'new checked result' bar)")
            continue
        if job["id"].lower() in specs_text:
            lines.append(f"- {job['id']}: {', '.join(verdicts)}, already the topic of a spec in outbox/outreach/")
        else:
            note = " (result file exists, queue row not merged yet)" if source is not job else ""
            lines.append(f"- CANDIDATE {job['id']}: {', '.join(verdicts)}{note}; no spec yet - one question to one researcher is allowed")
    return lines or ["- no finished lab result of the last 7 days carries a pass verdict"]


def pending_verdict_lines():
    """Jobs finished but still waiting for a Referee or Panel word (next week's candidates)."""
    lines = []
    for job in _jobs():
        if (job.get("dept") or job.get("project")) in ("collab", "panel", "review", "director", "scout", "writer", "outreach"):
            continue
        result = job
        if not job.get("finished"):
            result_file = outreach.ROOT / "lab_results" / f"{job['id']}.json"
            if not result_file.exists():
                continue
            try:
                result = {**job, **json.loads(result_file.read_text(encoding="utf-8"))}
            except (OSError, ValueError):
                continue
        if result.get("finished") and not result.get("referee") and not result.get("panel_verdict"):
            lines.append((str(result["finished"]), f"- {job['id']}: finished {str(result['finished'])[:10]}, no Referee/Panel verdict yet"))
    lines.sort(reverse=True)  # newest first: today's result is the one to check next week
    return [line for _, line in lines[:5]]


def main():
    print(f"# Weekly outreach check, {TODAY.isoformat()} (read-only)")
    print("\n## This week's review job")
    for line in [weekly_job_line()]:
        print(line)
    print("\n## Send caps (ledger)")
    for line in ledger_lines():
        print(line)
    print("\n## Daily queue would now")
    for line in queue_lines():
        print(line)
    print("\n## Review Panel verdicts, last 7 days")
    for line in panel_verdict_lines():
        print(line)
    print("\n## Candidates (new checked result, nobody asked yet)")
    cands = candidate_lines()
    for line in cands:
        print(line)
    pending = pending_verdict_lines()
    if pending:
        print("\n## Waiting for a verdict (check again next week)")
        for line in pending:
            print(line)
    hint = "candidate found: write the spec, the daily queue sends it under the rules" \
        if any(line.startswith("- CANDIDATE") for line in cands) else "nothing new: set the job done with result 'nothing new'"
    print(f"\nHint: {hint}")
    return 0


if __name__ == "__main__":
    sys.exit(main())