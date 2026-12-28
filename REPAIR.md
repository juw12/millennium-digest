# Repairing the lab without Juwen

`lab_doctor.py` sends you here when the pool has stood still for an hour or a scheduled task has failed several
runs in a row. Juwen asked for this on 2026-12-07: repair it without asking him. He is not watching.

## Rules

1. Find the cause before changing anything. Read the log that belongs to the problem and say what you found.
2. Repair the cause, not the alarm. A gate that fails is doing its job:
   never re-freeze a baseline, switch a gate to a lenient mode, change a threshold or edit a result so that a
   task turns green.
3. A research gate or a research script that fails belongs to its desk. Do not edit research files. Add ONE idea
   card with the evidence, a verifier and a kill test, and let the desk repair it:
   `lab_ideas.add_cards(<dept>, [card], "repair:<date>", trusted=True)`. An id that exists is skipped, so a
   second visit does not add a second card.
4. Code in this folder is the public repo: work in a git worktree, run the tests, commit, push to `main`.
   The task "Millennium updates" brings the change to the live copy. No private data and no research ideas here.
5. Delete only what can be made again (caches, scratch output, logs of finished runs). Never delete results,
   the queue, the idea bank, the notebook or anything under git.
6. Never send, post, submit or upload anything, and never touch the research queue by hand.
7. End with proof: the pool started a job again, or the task's next run ended with result 0. Start the task
   yourself to get that proof when a run is short.
8. Write what you found and what you changed to Cairn (`cairn remember` / the journal), one short entry.
   If you cannot repair it, say exactly what blocks you and email Juwen once with `notify_juwen.notify`.

## Causes seen so far

| Sign | Cause | Repair |
| --- | --- | --- |
| `pool.log`: "drive nearly full: no new jobs" for hours | One huge file. On 2026-12-04 it was a 62 GB saved command output of an OpenCode worker (`<OpenCode data folder>\shell\<id>\sh_*.out`) | `disk_guard.py` now removes such a file above `capture_max_gb`. For a new kind of file: find the largest files on the drive, remove the regenerable one, teach `disk_guard.py` the rule with a test, then start the task "Millennium lab pool" |
| `pool.log`: "pool error: ... No space left on device" | The same full drive | As above |
| "Millennium backup" fails at the upload | The bundle grew past what one upload through the office proxy survives (1.5 GB on 2026-12-07) | The script now uploads in 400 MB parts, tries each call again and runs daily until a backup is a week old or younger. Its log is next to the script named in the task's action |
| "Millennium squares search" exit 3, "Millennium squares export gate" exit 4 or 5 | The board changes every night, so the gates never see the board they froze | Rule 3: a card for the Packing Shop with the journal evidence. Do not re-baseline. See "The exact-6 quote gate" below for the two kinds of failure and the card id to reuse |
| "Millennium disk guard" fails run after run: result 2147946720 (`0x800710E0`, a trigger refused because a pass is still running) or 2147943691 (`0x8007050B`, a pass killed at its 30-minute limit), and `logs/disk_guard.lock` names a process that is gone | The lab outgrew the pass: 400,000 files, 40,000 saved shell outputs, 173,000 files in prize_work, 144,000 in review_panel, 13 workers on the same drive, and no bound on the work (2026-12-09) | A pass now stops starting work after `max_minutes` (12) and stops comparing files after `hash_max_gb` (2 GB) and returns normally; it walks each scratch folder once, asks for the next pass after `resume_minutes` (15) instead of an hour, and lists each OpenCode shell folder once instead of running 40,000 separate stats. The lock of a killed pass only holds a dead PID, so the next run goes ahead. The task's MultipleInstancesPolicy is Queue (it was IgnoreNew), so a trigger that arrives during a pass waits for it instead of being refused: `0x800710E0` can no longer be recorded, and every pass writes "took N min" to `logs/disk_guard.log` |

| "Millennium backup" fails run after run: `FAILED: GitHub did not answer: user` or `...: repos/juw12/MillenniumResearch` (2026-11-30 in 18 s; 2026-12-10, 11 and 12 after 15 min to 1 h 52 min) | The run inherits one proxy address and no GitHub call had a time limit, so a proxy that was gone failed every try at once and a stalled connection held one call for hours. The log threw gh's own words away, so the cause looked like "GitHub" | The backup script cuts every GitHub call after `-CallSeconds` (120 s), tries the next known route on each retry (inherited proxy, the local proxy, the corporate proxy, direct), logs gh's own reason per try, and counts a run that cannot reach GitHub as `DEFERRED` (result 0, `backup_state.json`) because the task runs again tomorrow; the third deferred run in a row returns 1 again, so a real week without a backup still reaches the lab doctor. The bundle, its checksums and the keep-4 rule are untouched |
| "Millennium backup" would be killed before a full backup finishes (never recorded as result 1, because the kill happens first) | The task's stop-limit was 4 h (`ExecutionTimeLimit` = `PT4H`), but a real 1.6 GB full backup ran 12 h 30 min (2026-12-13 16:24 -> 2026-12-14 04:55). The only full backup that ever completed was started by hand at 16:24, not by the 12:30 trigger, so the scheduler would cut a full upload at 16:30, retry the next day and cut it again - "fails run after run" through a different door | Raised the task's `ExecutionTimeLimit` from `PT4H` to `PT16H` (2026-12-15) so a slow but progressing upload finishes; a genuinely stuck run still fails in minutes because of the per-call timeouts above, so the longer window only holds real progress. `MultipleInstances` stays `IgnoreNew` (a run that finishes within 16 h lands before the next daily 12:30 trigger) |
| "Millennium research tick" fails run after run with result 1 and leaves no line behind, then on 2026-12-16 the task and the whole "Millennium ..." family are gone from Task Scheduler, and `lab.py` says "nothing (every department busy)" while every desk is idle | Three faults stacked. (1) `research_tick.py` lived only in the research folder, outside git, so when that folder lost its scripts and state on 2026-12-16 there was nothing to restore and no log to read; the five 12/11-12/15 runs ended with result 1 and wrote nothing (a missing script would have been result 2, so the script did run and did throw). (2) With `research_queue.json` gone, `lab.ensure_jobs()` read a missing file as a lab with no free slot, so no desk could ever be given work again. (3) Nothing in the repo could re-create the task. | `research_tick.py` is code in this repo now (`tests/test_research_tick.py`, `python research_tick.py install` re-creates the task: daily 02:00, at sign-in, caught up after sleep, never two at once, 30 min limit, runs on battery). Each step (plan, hand, state) stands alone, `logs/research_tick.log` gets one line per step and `logs/research_tick.json` the last result, and a step that throws writes its traceback before the next step runs. A missing `research_queue.json` now starts an empty queue that the departments fill. Run `python research_tick.py status` first: it prints the task's last result and next run, what waits in the queue, whether `AI_JOB_PROTOCOL.md` is there and whether any worker exists. Do not "fix" a quiet night by re-freezing a result: read `logs/research_tick.log` and `logs/research_tick.json` first |

| "Millennium Gmail check" fails run after run with result 1: `gmail_inbox.log` shows the Edge helper "signed out", then `list check failed: NOT_READY: Search results - juwpegatron@gmail.com - Gmail (the page is not readable yet)` or `(the list did not settle)` (2026-12-28 09:25, 11:25 and 15:25; 13:25 passed) | The Edge helper profile is signed out, so the check takes its fallback: reading the pinned Chrome Gmail through UI Automation. Chrome lends its page tree to UI Automation only once it notices a reader is asking, and on this PC (8 cores busy all day) a fresh Gmail window often never showed it inside the 45 s read wait, or its rows never stopped changing: the old launch read a search page 1 time in 5 live tries, the launch with the flag 5 times in 5 | `gmail_app.chrome_command()` starts Chrome with `--force-renderer-accessibility`, so every Gmail window the lab opens is readable from the first second, and `gmail_list_check.read_search` closes a window that was slow to open or half-loaded (`NOT_READY`, `no Gmail window opened`) and opens a fresh one, 3 tries (`tests/test_gmail_list_check.py`). Still needs Juwen: one sign-in in the Edge helper window; its notice could not be emailed because `gmail_sender.bin` is missing on this PC (`notify.log`: `notice 'gmail_sign_in' FAILED: ... gmail_sender.bin`) |

Add a row when you meet a new cause.

## The exact-6 quote gate (the squares nightly)

`nightly.py` exits 3 when the exact-6 identity gate fails: the gate returns 1 (a stale exact-set quote) or 3 (no
baseline), and the nightly turns either into its own exit code 3. That is why the task's Last Result is 3 - it is
this gate, never a crash - and why the line it writes says "exit 1": that is the gate's return code, not the
task's. The line is the last one in `search_log.txt` next to the run that failed.

Reproduce it from `prize_work/squares-in-squares`:

    python refs/quote_gate_261124_40.py --gate     # exits 0 when the department's quotes are true

Its output has two kinds of failure and they need different work:

- `STALE <set>: quoted=.. live=.. frozen=.. @ <file>:<line>` - a number written in a FINDINGS.md or INDEX.md
  sentence is no longer the set's count. The sentence is what is wrong; the gate is right.
- `G-A: freeze stale -> <set>: live N != frozen M` - the set itself moved after the freeze. The desk re-freezes
  only with the `board_journal.jsonl` night that moved the count written next to the new baseline. A bare
  `--baseline` hides a real change, and `--quotegate-lenient` hides every change; neither is a repair.

Met once on 2026-12-14: 6 stale prose quotes (5 in `FINDINGS.md`, 1 in `prize_work/INDEX.md`) plus
`rule2_tolerance_band 103 -> 104` and `published_behind 42 -> 39` drifted after the freeze. The card that carries
the evidence is `squares-repair-261214-exact6-quote-gate-stale-prose-and-drift`; `add_cards` skips an id it
already holds, so a second visit adds nothing - check `lab_ideas.get(<id>)` before concluding the desk ignored it,
and if it is claimed, `claimed_by` names the job doing the work. That id is `won` once a repair has worked: a
failure that comes back needs a NEW id (for example `squares-repair-<date>-<what moved>`), because the old id is
skipped in every state and would raise nothing.

Verifier before you report: the gate exits 0, then `python nightly.py --minutes 1 --only 5` exits 0 with
`quotegate40 pass` in the summary line it appends to `search_log.txt`.

What the repair looked like when it worked (2026-12-15): the desk made each sentence say which window it counts -
`WINDOW_OK rule2_tolerance_band: quoted=94 == window ledger_24nov (live 104)` - so a quote that is true of an
older board passes while a NEW stale quote still fails (`GATE PASS: no NEW stale quote (G-A holds; 0 known stale
quote(s) accepted in baseline)`), and nothing was re-frozen: `published_behind` ended 39 live = 39 frozen. The card
closed `won` on verdict `worked` at 21:42, and the 23:00 nightly ended with Task Scheduler result 0. A repair that
shows `known stale quote(s) accepted in baseline` instead has re-frozen the problem rather than fixed it.

