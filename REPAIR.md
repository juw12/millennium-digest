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
| "Millennium squares search" exit 3, "Millennium squares export gate" exit 4 or 5 | The board changes every night, so the gates never see the board they froze | Rule 3: a card for the Packing Shop with the journal evidence. Do not re-baseline |
| "Millennium disk guard" fails run after run: result 2147946720 (`0x800710E0`, a trigger refused because a pass is still running) or 2147943691 (`0x8007050B`, a pass killed at its 30-minute limit), and `logs/disk_guard.lock` names a process that is gone | The lab outgrew the pass: 400,000 files, 40,000 saved shell outputs, 173,000 files in prize_work, 144,000 in review_panel, 13 workers on the same drive, and no bound on the work (2026-12-09) | A pass now stops starting work after `max_minutes` (12) and stops comparing files after `hash_max_gb` (2 GB) and returns normally; it walks each scratch folder once, asks for the next pass after `resume_minutes` (15) instead of an hour, and lists each OpenCode shell folder once instead of running 40,000 separate stats. The lock of a killed pass only holds a dead PID, so the next run goes ahead. The task's MultipleInstancesPolicy is Queue (it was IgnoreNew), so a trigger that arrives during a pass waits for it instead of being refused: `0x800710E0` can no longer be recorded, and every pass writes "took N min" to `logs/disk_guard.log` |

Add a row when you meet a new cause.
