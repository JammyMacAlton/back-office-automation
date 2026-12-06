# PC2 Cron Chain (HUB-PC)

Daily collection chain for Test PC2. **DRY RUN by default: no bot is started until the switches below are on.**

## Order (Owner, 2026-10-08, final)
1. 6:00 AM: full PC2 Sheet Refresh (`py -3 run.py --mode full`). It must PASS and save, or the chain stops.
2. Auth Cron Bot runs off the `Auth Inhouse Cron` sheet. The chain waits until it finishes.
3. PrivateCompany2 Collection Cron runs off the `privatecompany2 Cron` sheet, with NO refresh before it. Its CSV is exported right after step 2 finishes. The chain waits until it finishes.
4. Full refresh again (must PASS), then Auth Cron Bot runs off the `Auth Cron` sheet. The chain waits until it finishes.
5. Dialers are on demand only, through the two panel buttons (see **On-demand dialers** below). They are never part of Start Chain and never scheduled. (The old `run_delinquent_dialer.bat` / `chain.py --dialer` path still exists but is no longer in the panel menu.)

If any refresh, export, locate or bot run fails, the chain stops at that point (hard stop).

## Files
| File | What it does |
|---|---|
| `chain.py` | The orchestrator (Python stdlib only) |
| `panel.py` / `Open Chain Panel.bat` | The dark control panel. It shows the step timeline, a read-only DRY RUN/LIVE badge, Run (dry) / Dialer (dry) / Pause / Open log buttons, a Owner-only one-shot lock override, and a live log. It reads only `chain_status.json`, `dialer_status.json` and `logs/` |
| `config.json` | Paths, chain order, sheet to columns map, bot jobs, and the start switches |
| `bot_job_runner.py` | Real-start runner. It loads the bot's `adapter.py` headless and calls validate, then start, then waits for the done event. Used ONLY when real start is on |
| `scripts/export_sheet_csv.ps1` | Read-only Excel COM export of one sheet's columns. No writes, no Save |
| `scripts/pc2_excel_gate.ps1` | A copy of the refresh bot's READY gate. It is re-copied each run and never modified |
| `run_chain.bat` | The 6 AM chain, for Task Scheduler |
| `run_delinquent_dialer.bat` | The ad hoc dialer step |
| `run_chain_dry_test.bat` | Quick test: no refresh, export plus "would start" lines only |
| `logs/chain_<run>.log` | One plain-English log per run |
| `chain_status.json` / `dialer_status.json` | Today's state per step (the panel reads these). A copy per run is kept in `state/` |
| `state/pause.flag` | Created by Pause. The chain waits between steps while it exists |
| `state/override_once.json` | The one-shot lock override from the panel. Used once, then deleted |
| `exports/<run>/` | The CSVs given to each bot, plus `*_REJECTED.csv` rows with the reason for each |
| `state/daily_lock_<date>_<kind>.json` | The once-a-day lock. Only Owner can pass `--override-lock` (HUB-PC / <user>) |

## Flags
`--dry-run` (forces a dry run), `--skip-refresh` (test only: uses the workbook as it is), `--only auth_cron` (test only: one step), `--dialer`, `--override-lock` (Owner only).

## Going live (the only change needed)
In `config.json`, set `"real_start": true` **and** `bots.<id>.real_start: true` for each bot you want started for real. Both switches must be on.

## Not built yet (TODO hooks are in chain.py)
- The per-loan once-a-day ledger and its Owner-only bypass
- Crash resume that retries only the rows not yet attempted
- The small control window with one-run toggles

## Inception Transaction Auth update (ita_update.py)
Runs after the refresh that precedes Auth Inhouse Cron and BEFORE its export (config: `ita_update_before_export` on that step).
* cutoff = last date in 'Inception Transaction Auth'!E (date part) MINUS 1 DAY (2026-10-14: yesterday + today, same as the refresh bot). Optional explicit override: `ita.first_cutoff` (normally empty; used only until the
  first successful REAL update) or `--ita-from YYYY-MM-DD` on chain.py.
* Deletes Inception rows dated >= cutoff (must be ONE contiguous block at the bottom, else it refuses), pastes every
  PrivateCompany8 Trans A:P row dated cutoff..today (values, sorted by PaymentDate, 5,000-row chunks), FillDowns Inception's own Q
  formula to the new last row and clears Q below. PrivateCompany8 Trans is only read.
* Then verify (per-date counts, read-back A:P, Q2 unchanged, Q pattern at last row, nothing below), CalculateFull,
  fit 'Auth Inhouse Cron' dependents, safety copy + ONE Save. Any failure = chain hard stop, workbook NOT saved.
* TEST MODE (default): `ita.real_write=false`, and always with `--dry-run` -> read-only, logs the plan, writes nothing.
* Once a day (REAL only): `state\ita_YYYY-MM-DD.json`; a second real run that day needs `--override-lock`.
  History: `state\ita_history.json`. While writing it holds the refresh bot's `logs\run.lock`.
* Box unit tests: `py -3 test_ita.py` (no Excel needed).

## Panel v2 (2026-10-12 redesign)
* Open: double-click **Open Chain Panel.bat**. Buttons: **Refresh Workbook** (only the 6 refresh sheets + BOB AX=PrivateCompany2 + PrivateCompany3BOB BT=PrivateCompany3 + sync + recalc + one COM Save; no bots; workbook left open) = `chain.py --refresh-workbook`; **Start chain**; **Pause/Resume** (state\pause.flag); **Skip step** (state\skip.flag); **Stop** (state\stop.flag, safe stop between steps, nothing closed). PRACTICE/LIVE badge is clickable (asks before LIVE; flips config real_start, backup in state\). More menu: dialer, Allow a second run today, skip refreshes, open log / exports.
* chain_status.json now also has: now, index, total, progress, eta_seconds, plan, summary, and per-refresh `subs` + `sheets` (row counts).
* Refresh bot: new steps bob_tag / privatecompany3_tag (scripts\fill_tag_column.ps1, COM, manual calc); sync + final Save block the Save if a tag is missing.

## On-demand dialers (2026-10-15, Owner)
An extra button under Refresh Workbook / Start Chain in the panel: the **LIST_ID_A Delinquent Dialer** (PrivateCompany7 list **LIST_ID_A**, "1st pass Auth").
Not part of Start Chain, never scheduled, never automatic. Command line: `py -3 chain.py --dialer-id delinquent_LIST_ID_A [--refresh]`.

Flow (each button):
1. **Card: "Start <dialer>?"** with a **Refresh sheets first** checkbox (default unticked = use the book as it is; shows when the book was last saved). Ticked = the normal full PC2 Sheet Refresh (same runner as the chain, ~18 min, real Save), then the export.
2. **Export** the dialer's sheet to a CSV in `exports\<run>_<dialer>\` through the same read-only exporter as the chain, with row checks: a row with **NF** (failed contact lookup) or an unusable phone (not 10 digits, or 11 starting with 1) is NOT kept; it goes to `*_REJECTED.csv` with the reason and its **sheet row**. The live feed shows rows ready, rejected (NF / bad phone / other), repeated phone numbers (kept, only counted) and each NF row.
3. **Card: "Upload N rows to PrivateCompany7 list X?"** with the counts, rejects and NF ids. Confirm (practice) or Cancel. No answer in 30 min = cancel. (Panel writes `state\dialer_confirm.json`; chain.py writes `state\dialer_confirm_request.json`; both are deleted afterwards.)
4. **Upload = STUB.** The real PrivateCompany7 upload is NOT built. It only logs `WOULD UPLOAD <n> rows to PrivateCompany7 list <id> (<name>)` and marks the step "done (practice)". `privatecompany7_upload_enabled: true` makes the run refuse and stop (nothing is uploaded).
Pause / Skip / Stop work like in the chain (checked between steps; Stop also cancels a pending confirmation). Dialer runs never take the once-a-day chain lock and never start a bot.

## LIST_ID_B Crude Dialer — removed 2026-11-10
The LIST_ID_B Crude Dialer tab, panel button, `dialers.crude_LIST_ID_B` config, and
`--dialer-id crude_LIST_ID_B` option were removed so the chain no longer treats LIST_ID_B as a dialer.

## WEEKEND chain (Sat + Sun) - runbook (2026-10-15, Owner)
A separate profile. The weekday 3-step chain is unchanged. Code: `weekend.py` (re-uses chain.py's refresh / export / locate / run_bot). Config: `config.json` -> `profiles.weekend`.
**LIVE since 2026-10-16 (Owner approved: Sat 10/17 + Sun 10/18).** Task `PC2 Cron Chain Weekend` is ENABLED: Sat+Sun **9:00 AM CT** (latest-start cutoff 11:30 AM, checked only when the scheduled run starts), runs only while Owner is logged on (a locked screen is fine), start-when-available OFF, 16 h limit, one instance, no stop on battery. Task `PC2 Cron Chain Weekend Watchdog` is ENABLED (Sat+Sun from 9:00 AM, every 10 min for 4 h, read-only). The weekday task `PC2 Cron Chain` stays DISABLED. It is listed in Bot Scheduler. To go back to practice set the three `profiles.weekend` `real_start` flags to `false` and disable both weekend tasks. A run needs about 2 h 20 min (refresh ~17 + Collection ~66 + refresh ~17 + Auth ~40); **Excel must be open with the Test PC2 workbook at 9:00 AM** or pre-flight refuses to start (and emails Owner).

### The sequence (exactly)
1. Pre-flight (read-only, nothing touched). 2. Refresh Test PC2 (full, ~18 min, real Save) + **data gate**. 3. Export `privatecompany2 Cron` + row checks + **input check**. 4. Locate PrivateCompany2 Collection Cron. 5. Start it, wait until it finishes (timeout 240 min at the weekend; never killed). 6. Refresh again + data gate. 7. Export `Auth Cron` + checks. 8. Locate Auth Cron. 9. Start it, wait (timeout 180 min at the weekend; never killed). 10. Final report + email to Owner. 
NOT in it: Auth Inhouse Cron, the chain ITA step, the 5% Auth Inhouse check, dialers, PrivateCompany7.

### Switches (its OWN; the weekday `real_start` flags are not used)
LIVE = `profiles.weekend.real_start` **and** `profiles.weekend.bots.privatecompany2-collection-cron.real_start` **and** `...bots.auth-cron.real_start` all `true`. Mixed (one on, one off) is refused by pre-flight. `--dry-run` always forces practice. Practice = REAL sheet refreshes, bots only simulated (`WOULD START`), no email (logs `WOULD EMAIL`).

### Pre-flight (all problems listed, one stop, before anything runs)
Live only on Sat/Sun (Owner can add `--any-day`) | scheduled (`--unattended`) runs refuse to START after 11:30 (never checked again once the run is going) | switches consistent | `pause.flag`: unattended = stop (never wait forever), panel run = warn and wait | stale stop/skip flags removed when unattended | free disk >= 3 GB | workbook file present | Excel process look (no COM): **hung = stop**, not running = warn (refresh bot opens it), window title check = warn | PC2 Sheet Refresh Bot present | no other refresh (waits) and no bot runner already running (stop) | Command Center folder reachable | both bots found, adapter/Config.txt present, bot confirmed (live), **manifest version pinned** (`expected_version`: PrivateCompany2 2.0.13, Auth Cron 1.3.3 - drift = stop) | python modules (live) | alert email channel readable (live+unattended = stop). The refresh bot's own pre-flight still checks Excel/READY/read-only before each refresh.

### Gates inside the run
* **Refresh data gate** (after every refresh): all six tabs stamped TODAY, verified by the refresh bot, row floors (BOB 20k, PrivateCompany3BOB 1k, Inception 100k, PC2 Trans 20k, PrivateCompany8 100, Schedule 1), the bot's `ita` step ok, status file from THIS run. Fail = stop before the export.
* **Row checks** (rejected row never reaches the bot; goes to `*_REJECTED.csv` with the reason): the existing blank id / bad amount / dealer store 2/3 (PrivateCompany2) / Auth amount > cap limited price, plus for the weekend: **NF** in any exported cell, non-numeric id, duplicate id.
* **Input check** (per export, before the bot): 1 - 4,000 usable rows (weekday runs are 1,100 - 2,100) and rejected share <= 25% (null disables). Outside = stop, nothing sent to the bot. (There is no 5% Auth Inhouse check here.)

### Failure rules
Any failed refresh / gate / export / locate / bot = **hard stop**, nothing after it runs, **no automatic retry of anything**. A bot that times out is left running (not killed). State kept: log, `exports\<run>_weekend\`, `state\progress_<date>_weekend.json`, panel status. An email goes to Owner (see below).
### Duplicate-run protection / resume
Daily lock `state\daily_lock_<date>_weekend.json` (practice uses `_weekend_dry`, never blocks a live run). A PASSED run blocks a second one (only Owner's `--override-lock`). A run that did NOT pass is resumable by hand: finished bot steps are skipped. **A bot that was started but did not finish is never restarted by the chain** - the next run stops at that bot with an explanation; Owner checks its results, then either leaves it or passes `--override-lock`. Only one chain process at a time (`chain.running`).
### Reports and alerts
Log `logs\weekend_<run>.log`; report `exports\<run>_weekend\WEEKEND_REPORT.txt` and `state\weekend_report_<run>.json` (per step: refresh time + sheet rows, export rows/rejected/NF/reasons/files, bot outcome + counters + time, save time). Email, **Owner only** (`owner@example.com`; any other address in config is dropped), from Bot_Report using Clark Kent's `config.ini [email]` (same channel as S.D.I.R's failure notice; never logged): failure/stop = what failed, why, how to resume, full report; PASS = the summary (`notify.send_summary`). No email when you press Stop. **No SMS** (the only SMS config is Clark Kent's other-people list).
### How to start
* Panel: **Weekend Chain** button (violet, bottom-right of the button rows; shows PRACTICE or LIVE; live asks twice). The mode pill reads "WEEKEND PRACTICE/LIVE" while it runs.
* Hand: `run_weekend_practice.bat` (forced practice) or `run_weekend.bat` (uses the weekend switches). Scheduler: `run_weekend.bat --unattended`. Plan only: `py -3 weekend.py --show-plan`.
* Go live: set the three `real_start` flags above to `true` (done 2026-10-16). The global `real_start` at the top of config.json is NOT used by the weekend and stays `false`, so the weekday chain and the dialers cannot go live. Enable the task only when you want it scheduled (enabled 2026-10-16).
Tests (no Excel/Chrome/network/email): `py -3 test_weekend.py` (49), `test_dialers.py`, `test_ita.py`.
### Known gaps
No loan-level ledger (a hand re-run of a bot relies on the bot's own skip of already-attempted loans); if the PC reboots/the process is killed, no email can be sent; "workbook saved" is only checked by the refresh bot (no extra COM at pre-flight); Command Center is checked as folders/manifests (the bots run through `bot_job_runner.py`, not the CC app).

### Unattended safeguards (2026-10-15, Owner) - `weekend.py`, `weekend_safeguards.py`, `weekend_watchdog.py`
No Grok Bot (or any service other than the Bot_Report SMTP mailbox) is needed for any of this. The weekend `real_start` flags were turned on and both weekend tasks enabled on 2026-10-16 (Owner); the weekday task and everything else stay disabled.
* **WHAT_HAPPENED.txt on every exit.** Plain English: result, the exact reason, what finished / did not, the state of both bots (a bot that may STILL BE RUNNING is called out), what to do next for Owner, and a "no assistant available" checklist that needs only Windows, Excel and this folder. Written atomically (temp file + replace) to `WHAT_HAPPENED.txt` (LIVE) or `WHAT_HAPPENED_PRACTICE.txt` next to `chain.py`, plus a copy in `exports\<run>_weekend\`. It says IN PROGRESS from the moment the run owns its locks and is rewritten on PASS, FAIL, STOP, CRASH (any unexpected error), INTERRUPTED (Ctrl+C, console closed, SIGTERM/SIGBREAK) and, as a last resort, by an `atexit` fallback (ENDED UNEXPECTEDLY: also frees the lock, closes the panel status and the daily lock). A run that was refused (another run alive, or already passed today) writes only its own run-folder copy, never over the real run's file, and never eats the live run's Stop/Skip flags. The failure email contains the same text.
* **Self-cleanup at start** (only after the run holds `chain.running`, i.e. no other chain process is alive): a leftover `chain.running` whose pid is dead is replaced and logged ("previous run X ended without finishing"); `stop.flag`/`skip.flag` older than this process are removed (a Stop pressed during the run is newer and kept); `pause.flag` is never removed silently. **Practice locks** (`weekend_dry`) can be reset by RENAMING today's lock + progress file (`*.reset_HHMMSS`, nothing deleted): `py -3 weekend.py --reset-test-lock --dry-run`, or `safeguards.auto_reset_test_locks: true` for every practice run (default false: a passed practice still blocks a second one). **Live locks are never reset by any of this**; a crashed live run's lock stays and the next run resumes it as before.
* **Pause in scheduled runs.** A stale `pause.flag` at start = pre-flight stop (message names its age and the fix) + email. A pause that appears mid-run in a `--unattended` run waits at most `safeguards.max_pause_minutes` (30), then stops with the email instead of waiting forever. Hand/panel runs still wait for Resume.
* **Watchdog** `weekend_watchdog.py` (`run_weekend_watchdog.bat`, `--dry-run`, `--no-email`, `--stall-minutes N`). For a scheduled task every ~10 min on Sat+Sun. Finds a run that DIED (chain.running names a dead pid, or the status says RUNNING with no lock/process and silence) or STALLED (process alive but the chain log, status copy and run-folder files all older than `watchdog.stall_minutes`, 45). It writes WHAT_HAPPENED, emails Owner only (Bot_Report SMTP, same guard as the run), and mails each problem once (`state\weekend_watchdog_state.json`). Live runs only are emailed; a practice run is written up but not emailed. Optional `check_missed_start` (off) also alerts when no live run started by `scheduled_start_hhmm` + grace. **It never restarts, kills, resumes or deletes anything.** Task `PC2 Cron Chain Weekend Watchdog` (every 10 min, Sat+Sun from 9:00 AM for 4 h, 5 min limit, one instance, runs `run_weekend_watchdog.bat` as Owner) was installed 2026-10-15 and ENABLED 2026-10-16 with the live weekend; to stop it: `Disable-ScheduledTask -TaskName "PC2 Cron Chain Weekend Watchdog"`. It is listed in Bot Scheduler (leave Off). `scripts\install_weekend_watchdog.ps1.txt` is the reference.
* Not covered: the watchdog itself only runs if the PC is on and the task is enabled; a missed/disabled weekend task is only noticed with `check_missed_start` on.
Tests (temp paths only): `py -3 test_safeguards.py` (51) + `test_weekend.py` (49) + `test_ita.py` (14) + `test_dialers.py` (31).

## Input thresholds (2026-10-15, Owner-approved from the flow research)
- **Workers:** both bots start with 12 workers (Ops Lead always uses 12; the bots' maximum). Weekday: `bots.*.job.worker_count`; weekend: `profiles.weekend.bots.*.job.worker_count` (merged over the weekday job).
- **Input gate on each export, before its bot starts** (code: `thresholds.py`; weekend `weekend.export_gate`, weekday `chain.input_gate`):
  STOP when rows < 1,000 or > 2,000, or rejects > 2% of rows. WARNING only (never stops) when the row count is more than 15% away from the last good run (`state\last_good_counts.json`, else the newest earlier export).
  Weekend limits: `profiles.weekend.input_checks`. Weekday limits: top-level `input_checks` (Auth Inhouse floor 800; its `PrivateCompany2 loan` rejects are left to the existing 5% real-PrivateCompany2 check, which is unchanged).
- **Weekend timeouts at 12 workers:** PrivateCompany2 Collection Cron 150 min, Auth Cron 120 min (weekday timeouts unchanged: 300 / 240).
- **Weekend pre-flight now FAILS (and writes WHAT_HAPPENED) if Excel is not running or the Test PC2 workbook is not open** - checked from the process list, window title, Excel's `~$` owner file and the file's write lock only; Excel itself is never touched.
- **Refresh data-gate floors are fixed, not date-aware** (PC2 Trans and PrivateCompany8 Trans are fed from a rolling 14-day window, so there is no month-start reset): BOB 20,000 / PrivateCompany3BOB 1,000 / Inception Sales 100,000 / PC2 Trans 20,000 / PrivateCompany8 Trans 100 / PC2 Schedule 1 (`profiles.weekend.refresh_gate.min_rows`).
- Tests: `py -3 test_thresholds.py` (plus the existing suites). Backups: `*.bak_20261015_thresholds`.
## Automatic resume + PrivateCompany3BOB once a day (2026-10-15, Owner-approved) - `chain.py`, `weekend.py`

Trigger: tonight's practice run failed at refresh 3/3 because the PrivateCompany5 PRIVATECOMPANY3 Master Account Export stayed "Queued" and the chain hard-stopped before anything was pasted.

### 1. Narrow automatic resume (weekend profile ON, weekday chain ON)
A refresh that failed **before it pasted anything** is repeated by the same chain process after a wait. Finished steps are skipped (they are already marked done), so the chain continues from the red step.

* **Eligible only when** every attempt in the refresh bot's `logs\last_run_status.json` recorded exactly `preflight ok` then `downloads failed` (no safety copy, no Save, no paste) and the error is not a login/credential kind (`no_resume_error_regex`).
* **Wait** `wait_minutes` (default 20), a heartbeat every `heartbeat_minutes`, **max** `max_resumes_per_run` (default 2) per run.
* **Cutoff:** no resume is started after `stop_resuming_after_hhmm` (weekend: `profiles.weekend.auto_resume.stop_resuming_after_hhmm`, **12:30** for the 9:00 AM start - it falls back to `latest_start_hhmm` (11:30) only if omitted; weekday: 10:00). **Neither cutoff ever stops or times out a run that is already going**: `latest_start_hhmm` is checked once at pre-flight, the resume cutoff only decides whether a refresh that failed before pasting may be repeated. If the wait would end past the cutoff the chain stops now instead of waiting.
* **Never** re-runs a step after its bot started (`bot_started` marker), never resumes a failure that pasted or saved anything, an Excel problem, a bot failure, a row-count stop, the reject limit, a stop from the panel / pause flag, or a login/credential error. Those still hard-stop and (weekend) email Owner exactly as before.
* The wait is **inside** the running chain, so the daily lock / running lock stay held and nothing can start a second copy. The weekend watchdog knows about the planned wait: it does not call it STALLED (DIED is unaffected).
* **Logged:** every attempt is in the chain log (`AUTO-RESUME ...` lines), `chain_status_<run>.json` -> `auto_resume` (enabled, max, used, events, waiting), the weekend summary email ("AUTOMATIC RESUME / PRIVATECOMPANY3 RULE" block, subject gets "(after N automatic resume(s))") and WHAT_HAPPENED (IN PROGRESS shows "WAITING NOW" during the wait).
* The failed attempt appears in the step list as `<step>_try<n>` (skipped, "FAILED, then retried"). Only that retried refresh repeats; a refresh that already finished is not repeated.
* Hand-started runs after the cutoff do not resume (they stop like before).
* Turn off: `"auto_resume": {"enabled": false}` (weekday) or `profiles.weekend.auto_resume.enabled = false`.

config.json (all editable):
```
"auto_resume": {"enabled": true, "wait_minutes": 20, "max_resumes_per_run": 2, "stop_resuming_after_hhmm": "10:00", "heartbeat_minutes": 5, "no_resume_error_regex": "..."}
"profiles": {"weekend": {"auto_resume": {... "stop_resuming_after_hhmm": "12:30"}}}
"refresh": {"privatecompany3_once_per_day": {"enabled": true, "skip_export_when_done_today": true}}
```

### 2. PrivateCompany3BOB needs ONE successful update per day (morning)
What the code did before this change: the refresh bot had **no** once-a-day logic for PrivateCompany3BOB (only Inception Transaction Auth has a per-day marker). Every full refresh downloaded the PrivateCompany3 export first, and a failed export failed the whole run.

Now: if the PrivateCompany3 export is what failed **and** today's PrivateCompany3BOB paste already exists, the chain treats PrivateCompany3 as OK-for-today, logs it ("PRIVATECOMPANY3 RULE ..."), and re-runs the refresh with the bot's new opt-in `--skip-privatecompany3` (the other five sheets still refresh). It does **not** use up a resume and does not fail.

* "Today's paste exists" is proven from the bot's own run logs (`logs\run_*.log`): a `SHEET DONE: PrivateCompany3BOB -> <tab stamped today's m-d>` line **followed by** `RUN PASS |` (the run finished and Saved), log written today. A paste in a run that later failed does not count (unsaved).
* No paste today -> the normal rule 1 applies (resume if it failed before pasting, otherwise stop).
* The data gate for a skipped step does not demand a fresh PrivateCompany3BOB row count, and the report says "PrivateCompany3BOB NOT refreshed in this run".
* **Proactive skip: ON (Owner, 2026-10-15)** - `refresh.privatecompany3_once_per_day.skip_export_when_done_today = true`. Once today's PrivateCompany3BOB paste is saved (PASS + Saved, proved from the bot's run logs), every later refresh the same day passes `--skip-privatecompany3` from the **first** attempt, so the PrivateCompany3 export (the download that tends to hang) is not attempted again. The first refresh of the day, and any refresh when there is no saved paste yet today (none yet, a paste that was never saved, a run that failed after pasting, or yesterday's paste), exports PrivateCompany3 normally. Set it to `false` to export PrivateCompany3 in every refresh again; `enabled: false` turns the whole PrivateCompany3 rule off.
* `enabled: false` returns to the old behaviour.

### Tests
`py -3 -m unittest test_autoresume` (the tests pin the PrivateCompany3 switches themselves, so they do not depend on the live config toggles; one test reads the real config.json to check it ships with the proactive skip ON; simulated Queued timeout with and without a prior same-day paste, resume limit, cutoff, bot-started guard, wait vs watchdog, weekday + weekend end to end, real `run_refresh` against a fake bot, `--skip-privatecompany3` in the bot). Backups of the pre-change files: `*.bak_20261015_autoresume`.

## Weekend SMS alerts (2026-10-16)

`sms_notify.py` texts the Command Center's Twilio notify list (read at send time from the Command Center's own settings: `[twilio] notify_phones` + `.env` in `bots\PrivateCompany2 Collection Cron\config.ini`, pointed at by `profiles.weekend.notify.sms.settings_rel`). Nothing is copied into this folder.
Events: run started, each refresh done, each cron starting / finished (row counts), PASS summary, any stop / failure, refresh-retry wait, watchdog stall or death (once per incident). Switch any off under `notify.sms.events`, or all with `notify.sms.enabled`.
Practice runs and tests never send (the log says `WOULD TEXT`). A failed text never stops or slows the chain (the log only says `sms failed`). Phones are only logged masked.
`py -3 sms_notify.py --check` = read-only readiness check; `--confirm` = the one-time 'PC2 Cron Chain alerts connected' text (refuses to send twice; result in `state\sms_confirm.json`, masked).

## Bots send their OWN results email + text in LIVE runs (2026-10-17, Owner) - `chain.py`, `config.json`
Owner: "the bots should function and act like they normally do." Until today the job file the chain wrote for **PrivateCompany2 Collection Cron** and **Auth Cron** had `send_email: false` / `send_sms: false` (a dry-run-era default from 2026-10-12, never documented), so the bots skipped their normal post-run results email and Twilio completion text ("Results email skipped (toggle off)"). The Saturday 2026-10-17 run (`20261017_090001`) was the first live run to show it.
* **Now:** a LIVE bot start (global/weekend `real_start` + that bot's `real_start` + `confirmed`, no `--dry-run`) sets `send_email: true` and `send_sms: true` in the job file (`chain.live_bot_notifications`, called only after the dry-run return in `run_bot`, applies to the weekday chain and the weekend profile). The bot then does exactly what it does from Command Center: the results email from Bot_Report using the bot's own `config.ini [email]` (`to_emails`, CSV attached when under 2 MB) and the completion text to its own `config.ini [twilio] notify_phones`. The log says `LIVE start - the bot sends its own results email ...`.
* **Never in practice:** a `--dry-run`, a practice weekend run, tests, a global/bot `real_start` of false or an unconfirmed bot do not start the bot at all (`WOULD START`), and the logged inputs / `status` job still show `send_email: false, send_sms: false` (the on-disk `bots.<id>.job` values stay false on purpose).
* **Switch:** `config.json` -> `bot_own_notifications` {`enabled`, `send_email`, `send_sms`, `bots`: [privatecompany2-collection-cron, auth-cron]}. `enabled: false` (or a missing block) puts the old silent behaviour back; `send_sms: false` keeps only the email. Other bots (dialers) are not touched.
* **Unchanged:**, and the chain's own alerts (the Owner-only summary/failure email and the `sms_notify.py` texts to the Command Center list).
* **Texts do not block each other:** the chain's texts (`sms_notify.py`, its own Twilio client, 20 s cap, swallowed failures) and the bot's completion text (Command Center's `twilio_notify`, inside the bot runner) are separate code and clients. Expect two kinds of text at a bot's finish: the chain's "bot finished + counts" and the bot's own summary. A failed bot email/text never fails the run (the bot reports "Email FAILED" in its result message and still finishes). The bot's SMTP timeout is 180 s, so a hung mail server can delay the bot's exit (and the chain's next step) by at most that long.
* **Tests:** `py -3 test_weekend.py` -> class `BotOwnNotifications20261017` (8 tests: config values, decision table, the job file for both bots on the weekday and weekend path, practice/dry/non-real/unconfirmed never send, dry-run log shows false, ordering after the dry return, chain-vs-bot SMS independence). Faked locate/Popen/Twilio: no email or SMS can be sent. Backups: `*.bak_20261017_botmail`.

## INCOMPLETE runs and other-bot warnings (2026-10-17, Owner) - `chain.py`, `weekend.py`, `procwatch.py`, `weekend_watchdog.py`, `config.json`

**What happened:** on Sat 10/17 Clark Kent (started by hand in Command Center) finished at 10:28:43. Command Center's finish step runs a GLOBAL Chrome cleanup, which closed all 12 of the chain's Auth Cron browsers at 10:28:52. Auth Cron wound down ("Progress stall ... forcing incomplete worker wind-down", "Discarded 358 leftover queue item(s)"), returned `ok: true`, and the chain logged PASS and texted "finished" with 359 of 1,398 rows never attempted.

### 1. Completeness check (every live bot, weekday and weekend)
* After each bot finishes, `chain.assess_completeness` compares rows attempted with rows given. Sources: the bot result `counters` (Total / Attempted / Remaining), the "N never attempted" text in its message, the runner log markers `Discarded N leftover queue item(s)` and `Progress stall`, and (only when the bot gave no counters) the rows in its COMPLETE csv against the exported rows.
* **INCOMPLETE** when any "Discarded ... leftover queue" line exists, or more than `completeness.max_unattempted_pct` (2.0 %) of the rows were never attempted. A smaller shortfall (up to 2 %) is only a WARN line in the log and the run still passes. A stall marker alone, with every row attempted, is not incomplete.
* **What INCOMPLETE does:** the step is red ("INCOMPLETE: 359 of 1,398 rows never attempted (25.7%) - ... The bot itself reported success."), the run result is `INCOMPLETE` (never PASS, never "finished OK"), the exit code is 1, the daily lock is not a PASS, the weekend report, `WHAT_HAPPENED.txt` and the summary email (subject `PC2 WEEKEND CHAIN INCOMPLETE - <day> - <count>`) and the text (`PC2 weekend chain INCOMPLETE: 359 of 1,398 rows never attempted (Auth Cron)`) all say so. The bot is NOT marked finished, so a hand re-run refuses to start it again by itself (same rule as any started-not-finished bot): look at the results, then decide, and use `--override-lock` only on purpose. The weekday chain, which does restart a started bot for what is left, still does.
* **Later steps:** `completeness.stop_bots` (default `["privatecompany2-collection-cron"]`): if Collection Cron is INCOMPLETE the chain STOPS right there with that alert; Auth Cron's refresh / export / bot do not run on top of a half-done Collection run. Auth Cron (the last step) is alert-only: the run finishes as INCOMPLETE.
* **Switches (`config.json` -> `completeness`):** `enabled` (false = old behaviour), `max_unattempted_pct`, `stop_bots`. Practice / dry-run / non-real_start runs never start a bot, so they never assess anything.

### 2. Other Command Center bots running (read-only, alert only)
* `procwatch.py` lists processes once (PowerShell Win32_Process) and calls a process "foreign" when it is chromedriver.exe, Command Center.exe, or a python/py process whose command line points into the Command Center folder, and it is not the chain process or one of its descendants (the chain's refresh bot, `bot_job_runner.py` and their chromedrivers are all descendants). It never kills, stops or changes anything.
* **Pre-flight (weekend and weekday start):** a WARN line (`pre-flight WARN: N other Command Center bot / chromedriver process(es) are running ... GLOBAL Chrome cleanup ...`) with the process names and pids, or an OK line when none. It never fails pre-flight and never blocks the run.
* **Mid-run (`weekend_watchdog.py`, every 10 min):** if a live chain bot is working and foreign processes exist, the watchdog emails Owner and texts the Command Center list ONCE per incident (the incident key is the set of foreign pids, so a new process is a new incident; same incident 10 min later is silent). It does not rewrite `WHAT_HAPPENED.txt` and touches nothing. If the chain bot then loses its browsers, the INCOMPLETE rule above reports it.
* Unit tests never look at real processes (`procwatch.under_test()`); tests that need it patch `snapshot()`.

### Tests
`py -3 test_weekend.py` -> classes `AssessCompleteness` (11), `IncompleteFlow` (6: the real `chain.run_bot` inside the real `weekend.run`, Collection stop, Auth alert-only, normal pass, small shortfall, practice, report/lock), `ForeignProcesses` (8: detection, no-kill source scan, pre-flight WARN/OK, watchdog once per incident), `IncompleteMessages` (3). Fake Popen, fake Twilio, fake SMTP: nothing can be sent. Backups: `*.bak_20261017_incomplete`.

## MAIN chain - all three crons (2026-10-19, Owner) - `chain.py`, `config.json` (`main_chain`), `run_chain.bat`, `weekend_watchdog.py`
Task 'PC2 Cron Chain' (daily 7:30 AM, currently DISABLED) runs `run_chain.bat` = `py -3 chain.py --unattended`. Order:
refresh -> PrivateCompany2 Collection Cron ('privatecompany2 Cron') -> wait -> refresh -> [ITA] -> Auth Inhouse Cron (Auth Cron Bot, 'Auth Inhouse Cron') -> wait
-> refresh -> Auth Cron (Auth Cron Bot, 'Auth Cron') -> wait. Same machinery as the live weekend: refresh data gate, input checks
(NF / numeric id / duplicate ids / row range / reject share), PrivateCompany2-loan exclusion on Auth Inhouse (over 5% = stop), status JSON, panel
progress, WHAT_HAPPENED.txt, exports\<run>\CHAIN_REPORT.txt, email + SMS at each step, auto-resume, daily lock (a finished cron is never
re-run; a started-but-unfinished cron is never restarted), procwatch, PrivateCompany3 once a day.
Switches: top `real_start` (panel Practice/LIVE button) + `bots.<id>.real_start` (both bots, all or none) + per-cron
`main_chain.steps.<id>.real_start`. Auth Inhouse ships with its step switch FALSE: in a live run it is refreshed, exported and checked
but only logs WOULD START (practice), is not recorded as run, and the other two crons start normally. `python chain.py --show-plan`.
ITA: the refresh bot's own 'ita' step already updates Inception Transaction Auth in every full refresh (and the gate requires it), so
the chain's ITA step is skipped as covered - never applied twice. `ita.real_write` stays false.
Watchdog: task 'PC2 Cron Chain Watchdog' (daily from 7:30 AM, every 10 min) runs `run_weekend_watchdog.bat`; it reports a dead/stalled
LIVE main chain run, is silent for practice runs and while the chain is off, and never starts, restarts or re-runs anything.


## Dialer phone dedupe (2026-10-20, Owner: "there should never be duplicates of the same telephone number")

* Every dialer export (`--dialer-id delinquent_LIST_ID_A`, and the ad hoc `--dialer` Delinquent Dialer via
  `delinquent_dialer.dedupe_phone_columns`) runs `dialer_phone_dedupe.py` inside `apply_row_checks`, after the NF / bad-phone checks.
* Normalize: digits only, an 11-digit number starting with 1 loses the 1; anything that is not then 10 digits is ignored (never a "duplicate").
* Keep rule: the FIRST row in sheet order keeps the number. Later rows with the same number go to `*_REJECTED.csv` with
  `duplicate phone '<number>' (same number as sheet row N)` and to `exports\<run>\_dialer_dedupe\<file> - phone duplicates removed.csv`
  (with the kept row's id). With more than one phone column, a repeated number in a second column is blanked and the row kept.
* The live feed / confirmation card show "duplicate phone row(s) removed". `dialer_review` re-reads the written file and the upload
  step (`dialer_final_phone_gate`) re-reads it again right before the (stub) PrivateCompany7 upload: any repeated number = ChainStop, nothing uploaded.
* The cron steps (PrivateCompany2 Collection / Auth) are never deduped.
* Read-only check of any file: `py -3 dialer_phone_dedupe.py --scan "<file.csv|xlsx>"`.
* Tests: `py -3 test_dialer_phone_dedupe.py` + class `PhoneDedupe` in `test_dialers.py`. Backups: `*.bak_20261020_phonededupe`.

## 2026-10-23 - drive-safe build (after the H: drive hang that stopped the 5:05 AM run)
Owner approved all six fixes ("Yes, do all of them", 10:14 AM CT). Build `CHAIN_BUILD = "2026-10-23 drive-safe"` (logged in every run).
* **procsafe.py** (new, identical copy in the Card Vault and Notes Scraper): every PowerShell / tasklist / python check goes through
  `procsafe.run` - always a timeout, never a window, and a timed-out child is ended **by the pid it started** plus what is below it.
  Nothing is ever ended by name or command line (Owner: "close only the process IDs it started itself, never anything by name").
  Started bots (refresh, crons, ITA) are still never killed by the chain.
* **Excel pre-flight check**: up to 4 looks (waits 20 s / 40 s / 60 s), each logged; Python-native look first (no new process),
  then `tasklist /v`, then the old PowerShell look. Same pass/fail rules as before.
* **morning_health_check.py** + task **PC2 Morning Health Check** (4:45 AM daily, pythonw, 10 min limit): H: readable, program-start
  time (cmd + PowerShell), free memory, console-process counts. REPORT ONLY - it never closes a process it did not start.
  Writes `state\health\morning_health_<date>.json` + `morning_health_latest.json`; on FAIL emails Owner (texts skipped in quiet
  hours). The chain's pre-flight logs the result (never blocks on it).
* **PC2 Cron Chain Watchdog** task now runs `pyw.exe -3 weekend_watchdog.py` (no console flash every 10 minutes).
* Tests: `test_drive_safe_20261023.py`.

## E2 - PrivateCompany2 Mail-In (added 2026-10-26, ships in PRACTICE) - `chain.py`, `privatecompany2_mailin.py`, `config.json` (`main_chain.privatecompany2_mailin`), `scripts\*privatecompany2_mailin*.ps1`
Built from the approved plan `HANDOFF_PrivateCompany2_MailIn_BuildPlan_2026-10-26.md` (Owner 10/26 10:26 AM CT: "the privatecompany2 mail in plan I told you to go ahead and finish"). Chain build `2026-10-26 privatecompany2-mailin`.
- **Where:** right after Auth Cron, BEFORE the end steps, only when every cron passed. Never changes the crons' result; Stop / Pause / Skip from the panel apply.
- **Input:** today's `PrivateCompany2 Cron M.D_COMPLETE_COLLECTION.csv` + `Auth Cron M.D_COMPLETE_AUTH.csv` + `Auth Cron M.D_LOANIDS.csv` (a second READ-ONLY export of 'Auth Cron' C:F taken right after the auth_cron step's normal D:F export; config `main_chain.privatecompany2_mailin.side_export`, so the weekday `chain` steps are unchanged). Exact file names only, never a glob; Auth Inhouse files are refused.
- **Rule** (sheet and Python, same order): Auth Cron `processed` -> Loan Id (from the side export) -> exactly one PrivateCompany2 row, status `declined` -> Auth amount = PrivateCompany2 amount + 4.95 -> in BOB with approved payments >= 1 (0 = no payment history = skip) -> PrivateCompany2 amount <= cap limited price cap and <= cap limited price escalation -> QUALIFIES. Python only also checks: both times are today, Auth capture is after the PrivateCompany2 decline, and the ledger has no LIVE posted row for the loan today.
- **Sheet:** 'PrivateCompany2 Mail-In' (paste blocks E:I PrivateCompany2, K:N Loan Ids, P:S Auth; formulas U:AF + A:C bot input; stamp AG2:AH10) and 'PrivateCompany2 Mail-In History'. Added once through Excel COM by `scripts\add_privatecompany2_mailin_sheets.ps1` (own hidden Excel, closes only its own PID, refuses when the workbook is open). The chain write (`write_privatecompany2_mailin.ps1`) attaches through the READY gate, makes a local safety copy first, writes values only, never Saves/Quits; the chain saves once at the end (`final_save_once.ps1`).
- **Safety:** sheet and Python must agree row for row (else post nothing); whole-list limits max_rows 25 / max_total cap limited price / max_paste_rows 5,000; E2 refuses to start the bot unless `bots.privatecompany2-loan-mod.runner_safety.scope_chrome_cleanup_to_this_run` is true (PID-only cleanup), `ignore_same_day_declined` true, `headless` true, `allow_same_day_apply` false; never twice a day (DayProgress `bot_started`); refuses when another PrivateCompany2 Loan Mod process is running.
- **Mode** `main_chain.privatecompany2_mailin.mode`: `off` | `practice` (default: paste + decide + WOULD POST report + ledger/History rows marked PRACTICE; the bot is NOT started) | `live`. LIVE needs ALL of: top `real_start`, `bots.privatecompany2-loan-mod.real_start` + `confirmed`, mode `live` - Owner decides.
- **PrivateCompany2 Loan Mod v1.2.13** (source + dist): new opt-in job input `ignore_same_day_declined` (default OFF, only E2 sets it): a Payment History row dated today with a Declined/Failed status no longer blocks; Approved / Pending / Processed / anything else today still blocks; a declines-only history still counts as No First Payment. Backups `*.bak_20261026_mailin`.
- **Records:** `state\privatecompany2_mailin_ledger.csv` (the double-post guard; only LIVE rows with Posted=Y count), `exports\<run>\privatecompany2_mailin\` (decisions_python.csv, decisions_sheet.csv, the bot CSV, WOULD_POST.txt / POST_LIST.txt, run_record.json with PC, versions, input SHA-256 and what changed in PrivateCompany2).
- **Replay (read-only):** `py -3 privatecompany2_mailin.py --replay exports\20261024_050501 --out <folder> --loanids <map.csv> --bob <BOB csv>`.
- **Tests:** `test_privatecompany2_mailin.py` (synthetic fixture: two rows qualify, rows with no payment history are skipped); Loan Mod `source\test_ignore_same_day_declined.py`.

