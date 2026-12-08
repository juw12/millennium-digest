"""Keeps the lab from filling its drive: removes what finished jobs leave behind.

    python disk_guard.py             one pass (the scheduled task "Millennium disk guard" runs this every 20 min)
    python disk_guard.py --force     a full pass now, even if the last one was a few minutes ago
    python disk_guard.py --dry-run   print what a full pass would remove; changes nothing
    python disk_guard.py --status    free space and the limits
    (--root <folder> points it at another lab folder; the tests use that)

What a full pass removes (lab = the folder above this one). A file that git tracks is never removed, a junction
is never followed (only the link is removed), and a file that is in use is left for the next pass.

 1. Finished scratch. Scratch = a folder named .scratch_*, _scratch_*, scratch_*, *_scratch, review_scratch*,
    review_panel_scratch*, and every entry inside a folder named .scratch or scratch. It is finished when
    nothing in it was written or created for `grace_hours` (lab level) or `dossier_grace_hours` (inside
    prize_work, where a dossier keeps working files longer) and no running job is named in it. Untracked small
    text files that are not copies of a tracked file go into logs/scratch_archive/<day>_<name>.zip first
    (kept `archive_days`, at most `archive_mb` per folder, newest first).
 2. Copies inside review_panel/<job>/: an untracked file that is byte-for-byte the same as a lab file outside
    review_panel and outside scratch. Each removal is written to logs/disk_guard_removed.log.
 3. Worker logs (logs/pool_*.log) older than `log_days`, except the logs of useful jobs (lab_useful.py).
 4. Only when free space is under `low_free_gb`: the shorter `pressure_*` waiting times apply, and build
    caches that can be downloaded again (.lake folders) and were not touched for `cache_cold_days` go too.

 5. Always: a link (junction) that points at a folder it sits inside. Such a link makes every tool that follows
    links walk in a circle (2026-11-25: one panel copy tree linked back to review_panel, and git and OpenCode's
    snapshot listed 840,000 file names instead of 220,000 on every step). Only the link goes.
 6. Always: a shell output that OpenCode saved (its data folder, shell/<project>/sh_*.out) and that is larger
    than `capture_max_gb`. No worker reads that much back; it is a command that printed in a circle
    (2026-12-03: one worker's loop over a goal's ancestors never left "G1" and wrote 62 GB in 90 minutes, which
    filled the drive and paused the lab for three days). Each removal is written to logs/disk_guard_removed.log.

A pass is bounded, because the lab outgrows any fixed amount of work (2026-12-09: 400,000 files and a busy
drive made a pass run past the task's own 30-minute limit; the scheduler killed it and every later trigger was
refused while it held the lock, so the task failed run after run). After `max_minutes` the pass starts nothing
new and returns normally, after `hash_max_gb` it stops reading files to compare them, and it walks each scratch
folder once instead of twice. What a pass did not reach is done by the next one: a stopped pass asks for the
next pass after `resume_minutes` instead of `full_pass_minutes`. The task queues a trigger that arrives while a
pass still runs instead of refusing it (MultipleInstancesPolicy Queue), so a slow pass can never show up as a
failed run again; every pass also writes how long it took, so a creeping pass is visible in the log.

Under `stop_free_gb` the pool starts no new jobs (lab_pool.fill asks pool_may_start) and one e-mail is sent.
Limits live in lab_departments.json under "disk_guard"; the defaults are below.
"""
import ctypes
import datetime as dt
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DEPARTMENTS = HERE / "lab_departments.json"

DEFAULTS = {
    "grace_hours": 6,              # lab-level scratch: untouched this long = finished (a job may run 100 min)
    "dossier_grace_hours": 48,     # scratch inside prize_work/<dossier>
    "pressure_grace_hours": 2.5,   # both waiting times when free space is under low_free_gb ...
    "pressure_dossier_grace_hours": 6,
    "low_free_gb": 15,
    "stop_free_gb": 5,
    "log_days": 14,
    "archive_days": 30,
    "archive_mb": 20,
    "cache_cold_days": 3,
    "full_pass_minutes": 60,       # a full pass at most this often while there is enough room
    "resume_minutes": 15,          # a pass that ran out of its budget asks for the next one this soon
    "max_minutes": 12,             # a pass starts no new work after this (the trigger repeats every 20 minutes)
    "hash_max_gb": 2,              # bytes one pass may read to compare files; the rest waits for the next pass
    "capture_max_gb": 1,           # a saved shell output of OpenCode above this size is a runaway print loop
}
SCRATCH_PREFIXES = (".scratch_", "_scratch_", "scratch_", "review_scratch", "review_panel_scratch")
SCRATCH_PARENTS = (".scratch", "scratch")
NEVER_ENTER = {".git", ".lake", "node_modules", "automation", "pylibs", "inbox", "outbox"}
CACHE_NAMES = {".lake"}
TEXT = {".md", ".py", ".json", ".jsonl", ".txt", ".tex", ".lean", ".csv", ".log", ".out", ".cert", ".toml", ".yml",
        ".yaml", ".cfg", ".ini", ".sh", ".ps1"}
SMALL = 256 * 1024       # a "small text file" is at most this big
DEDUPE_FROM = 64 * 1024  # review_panel copies smaller than this are not worth hashing
MAX_DEPTH = 6


# ------------------------------------------------------------------ helpers

GB = 2 ** 30  # the unit Windows Explorer shows


class Budget:
    """What one pass may still spend: its minutes and the bytes it may read to compare two files.

    The lab grows; a pass does not. Once either limit is gone the pass stops starting work and returns what it
    did, and the next pass carries on (2026-12-09: an unbounded pass ran past the task's 30-minute limit)."""

    def __init__(self, limits):
        self.pass_deadline = time.monotonic() + limits["max_minutes"] * 60
        self.deadline = self.pass_deadline
        self.read_bytes = limits["hash_max_gb"] * GB
        self.stopped = None  # "time" or "read": the first limit this pass ran out of

    def phase(self, minutes):
        """Lets the current step use at most `minutes`, so a slow first step cannot eat the whole pass and leave
        the later steps (the copies in review_panel, the runaway shell outputs) undone for ever."""
        self.deadline = min(self.pass_deadline, time.monotonic() + minutes * 60)

    def rest(self):
        """Back to the whole pass: the steps left are short."""
        self.deadline = self.pass_deadline

    def out_of_time(self):
        if time.monotonic() < self.deadline:
            return False
        self.stopped = self.stopped or "time"
        return True

    def may_read(self, size):
        """False when comparing this file is more reading than the pass has left."""
        if size <= self.read_bytes:
            return True
        self.stopped = self.stopped or "read"
        return False

    def read(self, size):
        self.read_bytes -= size


def pass_due(state, limits, now=None):
    """True when a full pass is due. A pass that ran out of its budget asks again after `resume_minutes` so the
    work it left is picked up on the next trigger; a finished pass waits `full_pass_minutes`."""
    now = now if now is not None else time.time()
    gap = limits["resume_minutes"] if state.get("stopped") else limits["full_pass_minutes"]
    return now - state.get("last_pass", 0) >= gap * 60


def config():
    try:
        saved = json.loads(DEPARTMENTS.read_text(encoding="utf-8")).get("disk_guard", {})
    except (OSError, ValueError):
        saved = {}
    return {key: float(saved.get(key, default)) for key, default in DEFAULTS.items()}


def free_gb(root=ROOT):
    return shutil.disk_usage(root).free / GB


def pool_may_start(root=ROOT):
    """False when the drive is so full that a new job would only fail with "No space left"."""
    try:
        return free_gb(root) >= config()["stop_free_gb"]
    except OSError:
        return True  # cannot tell: do not stop the lab for it


def is_link(entry):
    return entry.is_junction() or entry.is_symlink()


def is_link_path(path):
    return os.path.islink(path) or os.path.isjunction(path)


def key_of(path):
    return os.path.normcase(os.path.normpath(str(path)))


def tracked_files(root):
    """Every path git tracks in the lab, or None when git cannot say (then nothing may be removed)."""
    try:
        listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, timeout=120,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return None
    if listed.returncode != 0:
        return None
    return {key_of(Path(root) / name.decode("utf-8", "replace")) for name in listed.stdout.split(b"\0") if name}


def digest(path):
    sha = hashlib.sha1()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            sha.update(block)
    return sha.hexdigest()


def walk(top):
    """(files, links, folders, newest) below top without following links. files = [(path, size, mtime)].
    newest = the latest write OR creation time of anything inside, top itself included: a byte copy keeps the
    old write times of its source, but its creation times are new."""
    files, links, folders = [], [], []
    try:
        own = os.stat(top)
        newest = max(own.st_mtime, own.st_ctime)
    except OSError:
        newest = 0.0
    stack = [str(top)]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            try:
                if is_link(entry):
                    links.append(entry.path)
                    continue
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            newest = max(newest, info.st_mtime, info.st_ctime)
            if entry.is_dir(follow_symlinks=False):
                folders.append(entry.path)
                stack.append(entry.path)
            else:
                files.append((entry.path, info.st_size, info.st_mtime))
    return files, links, folders, newest


def remove_file(path):
    """True when the file is gone. A read-only file (git pack) is made writable first; a file in use stays."""
    try:
        os.remove(path)
        return True
    except FileNotFoundError:
        return True
    except PermissionError:
        try:
            os.chmod(path, stat.S_IWRITE)
            os.remove(path)
            return True
        except OSError:
            return False
    except OSError:
        return False


def remove_link(path):
    """Removes a junction or symlink itself; what it points at is not touched."""
    for remover in (os.rmdir, os.unlink):
        try:
            remover(path)
            return True
        except OSError:
            continue
    return False


def link_loops(root, budget=None):
    """Links below root that point at one of their own parent folders (or at themselves): walking one never ends.
    realpath is only asked for a folder that holds a link: it opens the folder, which is slow over the whole lab."""
    loops = []
    stack = [str(root)]
    while stack:
        if budget and budget.out_of_time():
            break
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        home = None
        for entry in entries:
            try:
                if is_link(entry):
                    if home is None:
                        home = key_of(os.path.realpath(current)) + os.sep  # short 8.3 names, other links
                    target = key_of(os.path.realpath(entry.path))
                    if home.startswith(target + os.sep) or key_of(os.path.join(home, entry.name)) == target:
                        loops.append(entry.path)
                elif entry.is_dir(follow_symlinks=False) and entry.name not in NEVER_ENTER:
                    stack.append(entry.path)
            except OSError:
                continue
    return loops


def remove_empty(folders, top=None):
    for folder in sorted(folders, key=len, reverse=True):  # deepest first
        try:
            os.rmdir(folder)
        except OSError:
            pass
    if top:
        try:
            os.rmdir(top)
        except OSError:
            pass


def running_job_names():
    """Compact names of the jobs the pool is running now ("lab_panel_261119_16" -> "panel26111916")."""
    try:
        import pool_mode

        ids = [job["id"] for job in pool_mode.running_jobs()]
    except Exception:
        return None  # unknown: the caller then trusts the waiting time alone
    return {compact(job_id[4:] if job_id.startswith("lab_") else job_id) for job_id in ids}


def compact(text):
    return "".join(character for character in text.lower() if character.isalnum())


# ------------------------------------------------------------------ 1. finished scratch

def scratch_units(root):
    """[(path, is_dossier)] for every scratch folder, and every entry inside a .scratch / scratch folder."""
    units = []
    stack = [(str(root), 0, False)]
    while stack:
        current, depth, dossier = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            name = entry.name.lower()
            if is_link(entry) or not entry.is_dir(follow_symlinks=False) or name in NEVER_ENTER:
                continue
            inside_dossier = dossier or (depth == 0 and name == "prize_work")
            if name in SCRATCH_PARENTS:
                try:
                    units += [(child.path, inside_dossier) for child in os.scandir(entry.path)]
                except OSError:
                    pass
            elif name.startswith(SCRATCH_PREFIXES) or name.endswith("_scratch"):
                units.append((entry.path, inside_dossier))
            elif depth < MAX_DEPTH:
                stack.append((entry.path, depth + 1, inside_dossier))
    return units


class Tracked:
    """The tracked paths, plus "is this small file a copy of a tracked file?" (sizes first, hashes on demand)."""

    def __init__(self, paths, budget=None):
        self.paths = paths
        self.budget = budget
        self._by_size = None
        self._digests = {}

    def __contains__(self, path):
        return key_of(path) in self.paths

    def has_copy_of(self, path, size):
        """True when the file is byte for byte a tracked file. False also when this pass may not read that much:
        then the file is kept (archived) and the next pass compares it."""
        if self._by_size is None:
            self._by_size = {}
            for tracked in self.paths:
                try:
                    tracked_size = os.path.getsize(tracked)
                except OSError:
                    continue
                if tracked_size <= SMALL:
                    self._by_size.setdefault(tracked_size, []).append(tracked)
        twins = self._by_size.get(size)
        if not twins:
            return False
        if self.budget and not self.budget.may_read(size):
            return False
        if size not in self._digests:
            found = set()
            for twin in twins:
                try:
                    found.add(digest(twin))
                    if self.budget:
                        self.budget.read(size)
                except OSError:
                    pass
            self._digests[size] = found
        try:
            answer = digest(path) in self._digests[size]
            if self.budget:
                self.budget.read(size)
            return answer
        except OSError:
            return True  # unreadable: nothing to archive


def clean_scratch(unit, tracked, archive_dir, limits, dry_run, walked=None):
    """Empties one finished scratch entry. Returns {"freed", "removed", "kept", "archived", "busy"}.
    `walked` = walk(unit) when the caller already walked it: the same folder is not listed twice."""
    report = {"freed": 0, "removed": 0, "kept": 0, "archived": 0, "busy": 0}
    if os.path.isdir(unit):
        files, links, folders, _ = walked if walked else walk(unit)
    else:
        info = os.stat(unit)
        files, links, folders = [(unit, info.st_size, info.st_mtime)], [], []
    doomed, keepsakes = [], []
    for path, size, modified in files:
        if path in tracked:
            report["kept"] += 1
        elif size <= SMALL and os.path.splitext(path)[1].lower() in TEXT and not tracked.has_copy_of(path, size):
            keepsakes.append((path, size, modified))
        else:
            doomed.append((path, size))
    budget = limits["archive_mb"] * 1e6
    archive = None
    for path, size, modified in sorted(keepsakes, key=lambda item: item[2], reverse=True):  # newest first
        if budget >= size:
            budget -= size
            report["archived"] += 1
            if not dry_run:
                if archive is None:
                    archive_dir.mkdir(parents=True, exist_ok=True)
                    # the hash keeps two entries with the same name (other folders) in separate zips
                    label = compact(Path(unit).name)[:60] + "_" + hashlib.sha1(str(unit).lower().encode()).hexdigest()[:8]
                    archive = zipfile.ZipFile(archive_dir / f"{dt.date.today():%Y%m%d}_{label}_{os.getpid()}.zip", "a",
                                              zipfile.ZIP_DEFLATED)
                try:
                    archive.write(path, os.path.relpath(path, Path(unit).parent))
                except (OSError, ValueError):
                    report["busy"] += 1
                    continue
        doomed.append((path, size))
    if archive is not None:
        archive.close()
    for path, size in doomed:
        if dry_run or remove_file(path):
            report["freed"] += size
            report["removed"] += 1
        else:
            report["busy"] += 1
    if not dry_run:
        for link in links:
            remove_link(link)
        remove_empty(folders, unit if os.path.isdir(unit) else None)
    return report


def finished(path, grace_hours, now, running, walked=None):
    """(True/False, newest timestamp). For a link only the link's own times count: it is never followed.
    `walked` = walk(path) when the caller already walked it."""
    name = compact(os.path.basename(path))
    if running and any(job and job in name for job in running):
        return False, now
    if os.path.isdir(path) and not is_link_path(path):
        newest = walked[3] if walked else walk(path)[3]
    else:
        try:
            info = os.lstat(path)
        except OSError:
            return False, now
        newest = max(info.st_mtime, info.st_ctime)
    return (now - newest) >= grace_hours * 3600, newest


# ------------------------------------------------------------------ 2. copies inside review_panel

def keeper_index(root, skip, budget=None):
    """{size: [paths]} of lab files that a review_panel copy may be a duplicate of."""
    index = {}
    stack = [str(root)]
    while stack:
        if budget and budget.out_of_time():
            break
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            if is_link(entry) or key_of(entry.path) in skip:
                continue
            if entry.is_dir(follow_symlinks=False):
                if entry.name.lower() not in NEVER_ENTER:
                    stack.append(entry.path)
                continue
            try:
                size = entry.stat(follow_symlinks=False).st_size
            except OSError:
                continue
            if size >= DEDUPE_FROM:
                index.setdefault(size, []).append(entry.path)
    return index


def dedupe_panel(root, tracked, scratch_paths, grace_hours, now, running, removed_log, dry_run, budget=None):
    report = {"freed": 0, "removed": 0, "busy": 0}
    panel_root = Path(root) / "review_panel"
    if not panel_root.is_dir():
        return report
    index = None
    digests = {}

    def cached(path, size):
        """The file's hash, or None when this pass may not read that much (the next pass compares it)."""
        if path not in digests:
            if budget and not budget.may_read(size):
                return None
            try:
                digests[path] = digest(path)
                if budget:
                    budget.read(size)
            except OSError:
                digests[path] = None
        return digests[path]

    for job_dir in os.scandir(panel_root):
        if is_link(job_dir) or not job_dir.is_dir(follow_symlinks=False):
            continue
        if budget and budget.out_of_time():
            break
        done, _ = finished(job_dir.path, grace_hours, now, running)
        if not done:
            continue
        for path, size, _ in walk(job_dir.path)[0]:
            if size < DEDUPE_FROM or path in tracked:
                continue
            if index is None:  # built once, and only when a candidate exists
                index = keeper_index(root, {key_of(panel_root)} | scratch_paths, budget)
            twins = index.get(size)
            if not twins:
                continue
            own = cached(path, size)
            twin = next((other for other in twins if own and cached(other, size) == own and os.path.exists(other)), None)
            if not twin:
                continue
            if dry_run or remove_file(path):
                report["freed"] += size
                report["removed"] += 1
                if not dry_run:
                    removed_log.append(f"copy\t{path}\t{size}\tsame as\t{twin}")
            else:
                report["busy"] += 1
    return report


# ------------------------------------------------------------------ 3. old worker logs, old archives

def old_logs(log_dir, limits, now, dry_run, budget=None):
    report = {"freed": 0, "removed": 0}
    try:
        import lab_useful

        useful = lab_useful.useful_ids()
    except Exception:
        return report  # cannot tell which logs belong to useful jobs: keep them all
    for pattern, days, protect in (("pool_*.log", limits["log_days"], True),
                                   ("scratch_archive/*.zip", limits["archive_days"], False)):
        if budget and budget.out_of_time():
            break
        for path in Path(log_dir).glob(pattern):
            try:
                info = path.stat()
            except OSError:
                continue
            if now - info.st_mtime < days * 86400:
                continue
            if protect and any(path.name.startswith(f"pool_{job_id}_") for job_id in useful):
                continue
            if dry_run or remove_file(path):
                report["freed"] += info.st_size
                report["removed"] += 1
    return report


# ------------------------------------------------------------------ 4. cold build caches (low space only)

def cold_caches(root, tracked, limits, now, dry_run, budget=None):
    report = {"freed": 0, "removed": 0, "busy": 0, "folders": []}
    stack = [(str(root), 0)]
    while stack:
        if budget and budget.out_of_time():
            break
        current, depth = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            name = entry.name.lower()
            if is_link(entry) or not entry.is_dir(follow_symlinks=False):
                continue
            if name in CACHE_NAMES:
                files, links, folders, newest = walk(entry.path)
                if now - newest < limits["cache_cold_days"] * 86400:
                    continue
                report["folders"].append(entry.path)
                for path, size, _ in files:
                    if path in tracked:
                        continue
                    if dry_run or remove_file(path):
                        report["freed"] += size
                        report["removed"] += 1
                    else:
                        report["busy"] += 1
                if not dry_run:
                    for link in links:
                        remove_link(link)
                    remove_empty(folders, entry.path)
            elif name not in NEVER_ENTER and depth < MAX_DEPTH:
                stack.append((entry.path, depth + 1))
    return report


# ------------------------------------------------------------------ 6. runaway shell outputs of OpenCode

def capture_dir():
    """Where OpenCode saves the output of every shell command a worker runs: <project>/sh_<id>.out."""
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "opencode" / "shell"


def runaway_captures(folder, limits, dry_run, budget=None):
    """Saved shell outputs above the limit. One listing per project folder: listing the whole folder at once with
    Path.glob cost 40,000 separate stats and made a pass crawl (2026-12-09)."""
    report = {"freed": 0, "removed": 0, "busy": 0, "files": []}
    limit = limits["capture_max_gb"] * GB
    try:
        projects = list(os.scandir(folder))
    except OSError:
        return report
    for project in projects:
        if budget and budget.out_of_time():
            break
        if not project.is_dir(follow_symlinks=False):
            continue
        try:
            entries = list(os.scandir(project.path))
        except OSError:
            continue
        for entry in entries:
            if not (entry.name.startswith("sh_") and entry.name.endswith(".out")):
                continue
            try:
                size = entry.stat(follow_symlinks=False).st_size
            except OSError:
                continue
            if size <= limit:
                continue
            path = entry.path
            if dry_run or remove_file(path):
                report["freed"] += size
                report["removed"] += 1
                report["files"].append(str(path))
            else:
                report["busy"] += 1  # the command still runs: it goes at the first pass after it ended
    return report


# ------------------------------------------------------------------ one pass

def full_pass(root=ROOT, log_dir=None, limits=None, dry_run=False, now=None, say=print, captures=None):
    """Returns the summary dict; `say` gets one line per step. `captures` = OpenCode's shell output folder
    (capture_dir()); without it step 6 is left out, so a pass over another lab folder never touches it.
    `limits["max_minutes"]` and `limits["hash_max_gb"]` bound the pass: whatever it does not reach is left for
    the next pass, so the task never runs past its own limit (summary["stopped"] says which one ran out)."""
    root = Path(root)
    log_dir = Path(log_dir) if log_dir else HERE / "logs"
    limits = limits or config()
    now = now or time.time()
    before = free_gb(root)
    pressure = before < limits["low_free_gb"]
    summary = {"free_before_gb": round(before, 2), "pressure": pressure, "freed": 0, "steps": {}}
    tracked_paths = tracked_files(root)
    if tracked_paths is None:
        say("git could not list the tracked files (busy or not a repository): nothing removed this pass")
        summary["skipped"] = "git"
        return summary
    budget = Budget(limits)
    tracked = Tracked(tracked_paths, budget)
    running = running_job_names()
    lab_grace = limits["pressure_grace_hours" if pressure else "grace_hours"]
    dossier_grace = limits["pressure_dossier_grace_hours" if pressure else "dossier_grace_hours"]

    units = scratch_units(root)
    scratch = {"freed": 0, "removed": 0, "kept": 0, "archived": 0, "busy": 0, "folders": 0, "waiting": 0}
    budget.phase(limits["max_minutes"] * 0.55)  # the scratch is the big step; the later steps keep their time
    for unit, dossier in units:
        if budget.out_of_time():
            break
        walked = walk(unit) if os.path.isdir(unit) and not is_link_path(unit) else None
        done, _ = finished(unit, dossier_grace if dossier else lab_grace, now, running, walked)
        if not done:
            scratch["waiting"] += 1
            continue
        if is_link_path(unit):
            if not dry_run:
                remove_link(unit)
            scratch["folders"] += 1
            continue
        if not os.path.isdir(unit) and unit in tracked:
            continue
        result = clean_scratch(unit, tracked, log_dir / "scratch_archive", limits, dry_run, walked)
        scratch["folders"] += 1
        for name in ("freed", "removed", "kept", "archived", "busy"):
            scratch[name] += result[name]
    summary["steps"]["scratch"] = scratch
    say(f"scratch: {scratch['folders']} finished entries, {scratch['removed']} files, {scratch['freed'] / GB:.2f} GB; "
        f"{scratch['archived']} small files archived, {scratch['kept']} tracked kept, {scratch['busy']} in use, "
        f"{scratch['waiting']} entries still inside the waiting time")

    removed_log = []
    budget.phase(limits["max_minutes"] * 0.3)
    panel = dedupe_panel(root, tracked, {key_of(unit) for unit, _ in units}, lab_grace, now, running, removed_log,
                         dry_run, budget)
    summary["steps"]["panel_copies"] = panel
    say(f"review_panel copies: {panel['removed']} files, {panel['freed'] / GB:.2f} GB")
    budget.phase(limits["max_minutes"] * 0.15)
    loops = link_loops(root, budget)
    summary["steps"]["link_loops"] = {"found": len(loops), "removed": 0}
    for path in loops:
        if not dry_run and remove_link(path):
            summary["steps"]["link_loops"]["removed"] += 1
            removed_log.append(f"link that pointed at its own parent folder\t{path}")
    if loops:
        say(f"links that pointed at their own parent folder: {len(loops)} ({', '.join(loops[:3])})")
    budget.rest()
    runaway = (runaway_captures(captures, limits, dry_run, budget) if captures
               else {"freed": 0, "removed": 0, "busy": 0})
    if runaway["removed"] or runaway["busy"]:
        summary["steps"]["shell_outputs"] = runaway
        say(f"runaway shell outputs: {runaway['removed']} files, {runaway['freed'] / GB:.2f} GB, "
            f"{runaway['busy']} still being written")
        if not dry_run:
            removed_log.extend(f"shell output above {limits['capture_max_gb']:g} GB\t{path}"
                               for path in runaway["files"])
    if removed_log:
        log_dir.mkdir(parents=True, exist_ok=True)
        with open(log_dir / "disk_guard_removed.log", "a", encoding="utf-8") as handle:
            stamp = f"{dt.datetime.now():%Y-%m-%d %H:%M}"
            handle.writelines(f"{stamp}\t{line}\n" for line in removed_log)

    logs = old_logs(log_dir, limits, now, dry_run, budget)
    summary["steps"]["logs"] = logs
    say(f"old worker logs and archives: {logs['removed']} files, {logs['freed'] / GB:.2f} GB")

    freed = scratch["freed"] + panel["freed"] + logs["freed"] + runaway["freed"]
    if pressure and before + freed / GB < limits["low_free_gb"]:
        caches = cold_caches(root, tracked, limits, now, dry_run, budget)
        summary["steps"]["caches"] = caches
        freed += caches["freed"]
        say(f"cold build caches: {len(caches['folders'])} folders, {caches['freed'] / GB:.2f} GB")
    if budget.stopped:
        summary["stopped"] = budget.stopped
        say(f"the pass stopped early ({budget.stopped}): the rest is left for the next pass")
    summary["freed"] = freed
    summary["free_after_gb"] = round(before + freed / GB if dry_run else free_gb(root), 2)
    return summary


def _alive(pid):
    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
    if not handle:
        return False
    code = ctypes.c_ulong()
    ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
    ctypes.windll.kernel32.CloseHandle(handle)
    return code.value == 259


def main(arguments):
    root = Path(arguments[arguments.index("--root") + 1]) if "--root" in arguments else ROOT
    log_dir = HERE / "logs"
    captures = None if "--root" in arguments else capture_dir()
    limits = config()
    free = free_gb(root)
    if "--status" in arguments:
        print(f"free {free:.1f} GB; shorter waiting times under {limits['low_free_gb']:.0f} GB; "
              f"no new jobs under {limits['stop_free_gb']:.0f} GB")
        return
    dry_run = "--dry-run" in arguments
    if dry_run:
        summary = full_pass(root, log_dir, limits, dry_run=True, captures=captures)
        print(f"would free {summary['freed'] / GB:.2f} GB (free now {free:.1f} GB)")
        return
    log_dir.mkdir(exist_ok=True)
    state_file = log_dir / "disk_guard_state.json"
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    due = pass_due(state, limits)
    if not ("--force" in arguments or due or free < limits["low_free_gb"]):
        return
    lock = log_dir / "disk_guard.lock"
    try:
        if _alive(int(lock.read_text().strip() or 0)):
            return  # the previous pass is still working
    except (OSError, ValueError):
        pass
    lock.write_text(str(os.getpid()))
    lines = []
    started = time.monotonic()
    try:
        summary = full_pass(root, log_dir, limits, say=lines.append, captures=captures)
        minutes = (time.monotonic() - started) / 60
        state.update({"last_pass": time.time(), "free_gb": summary.get("free_after_gb"),
                      "freed_gb": round(summary["freed"] / GB, 2), "pressure": summary["pressure"],
                      "stopped": summary.get("stopped"), "last_minutes": round(minutes, 1)})
        state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")
        after = summary.get("free_after_gb", free)
        with open(log_dir / "disk_guard.log", "a", encoding="utf-8") as handle:
            handle.write(f"{dt.datetime.now():%Y-%m-%d %H:%M}  free {summary['free_before_gb']} -> {after} GB"
                         f"{' (low space)' if summary['pressure'] else ''}; took {minutes:.1f} min; "
                         + "; ".join(lines) + "\n")
        if after < limits["stop_free_gb"]:
            try:
                import notify_juwen

                notify_juwen.notify(
                    "disk_low", "Drive almost full: the lab is paused",
                    f"Only {after:.1f} GB is free on the lab's drive after the automatic clean-up, so the lab "
                    f"starts no new jobs until at least {limits['stop_free_gb']:.0f} GB is free.\n\n"
                    "The clean-up already removed finished scratch folders, duplicate review copies, old logs and "
                    "cold build caches. What is left is real data: please free space on the drive by hand.",
                    min_hours=24)  # once a day while the drive stays full
            except Exception as error:
                lines.append(f"notice not sent: {error!r}")
        print("\n".join(lines))
    finally:
        lock.unlink(missing_ok=True)


if __name__ == "__main__":
    main(sys.argv[1:])
