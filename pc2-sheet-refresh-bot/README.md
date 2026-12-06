# PC2 Sheet Refresh Bot (standalone)

Plain Python bot for Owner’s Desktop workbook  
`Test PC2 COl Cron and Dialer for BOT.xlsx` on **HUB-PC**.

**Not** a Command Center plugin. Double-click or schedule it.

## What it refreshes

| Mode | Sheet / step | Source |
|------|----------------|--------|
| `bob` | PrivateCompany2 BOB | PrivateCompany6 Book of Business CSV |
| `privatecompany3` | PrivateCompany3BOB | PrivateCompany5 PRIVATECOMPANY3 Master Account Export — **bot downloads it** (separate browser) |
| `inception` | Inception Sales | PrivateCompany1 Library → FTP View `master_sales_log.zip` — **bot downloads it** |
| `pc2trans` | PC2 Trans | PrivateCompany6 Payment Transactions CSV |
| `privatecompany8` | PrivateCompany8 Trans | PrivateCompany1 Policies → Finance Pmts only CSV, 2-week window — **bot downloads it** |
| `schedule` | PC2 Schedule | PrivateCompany6 scheduled payments CSV |
| `sync` | formula sync | Six refresh sheets only: drag row-2 formulas to data rows, trim below; spill formulas never copied (no Save) |
| `full` | all of the above, then **one final Save** | |

### Full mode order

0. **Pre-download** (no Excel yet): PrivateCompany5 PrivateCompany3 export, PrivateCompany1 Master Saleslog FTP zip, PrivateCompany1 Finance Pmts CSV —
   each must pass its sanity guard or the run stops before any paste (`[browser] predownload`)
1. Prep Excel — **AutoSave off**, Calculation = **manual** (does not Quit Excel)
2. BOB → PrivateCompany3 → Inception → PC2 Trans → PrivateCompany8 Trans → PC2 Schedule
3. Refresh-sheet formula sync (six refresh sheets only)
4. Calculation = automatic + `CalculateFull` (`calc_full.ps1`)
5. Cron/Dialer dependent-column fit to each A2 spill height (`fit_cron_dependents.ps1`, opt-in `cron_fit_after_calc`; column A never written)
6. `final_save_once.ps1` (Test PC2 only; other open workbooks are never saved):
   wait CalculationState=Done + Ready → ScreenUpdating/EnableEvents on → settle `pre_save_settle_seconds` →
   **local safety copy** (`SaveCopyAs` to `Downloads\PC2bot_safety`, newest 3 kept) → **one Save** → verify Saved=True.
   If Excel crashes during the copy/Save the run stops at once (no retry loop) with exit **70** (crash during Save —
   the terminal prints the safety-copy path), **71** (crash during the safety copy) or **72** (crash before it).

Paste scripts **do not Save** mid-run (OneDrive sync on Save is the bottleneck). Only the final step calls Save.

## Quick start

1. Edit `config.ini` if paths differ.
2. Manual full run:
   ```bat
   run_full.bat
   ```
   or one sheet (still ends with one Save):
   ```bat
   run.bat --mode bob
   run.bat --mode privatecompany8
   run.bat --mode schedule
   run.bat --mode sync
   ```
3. Paste only (use newest files already in Downloads; still guarded):
   ```bat
   run_paste_only.bat
   ```
4. Download test only (no Excel, no paste, no Save):
   ```bat
   run_download_test.bat                      &REM all three, headless
   run_download_test.bat privatecompany3 --headed       &REM one source, visible bot browser
   run_download_test.bat inception,privatecompany8
   ```

Logs print `SHEET DONE: …` with the stamped tab name when each sheet finishes.

## Schedule (every 2 hours, business hours)

Mon–Fri **8:00 AM – ~4:00 PM CT** start times (repeat every **2 hours** for 10 hours).

Install once (PowerShell):

```bat
powershell -NoProfile -ExecutionPolicy Bypass -File install_schedule.ps1
```

Remove:

```bat
powershell -NoProfile -ExecutionPolicy Bypass -File uninstall_schedule.ps1
```

Logs land in `logs\`.

## Downloads

- **PrivateCompany6** BOB / PC2 Trans / PC2 Schedule: public CSV API (PC2 Trans with date filter + guard).
- **PrivateCompany5 PrivateCompany3, PrivateCompany1 Master Saleslog, PrivateCompany1 Finance Pmts**: the bot downloads these itself
  (`source/browser_downloads.py`, settings in `[browser]`, `[privatecompany3]`, `[privatecompany1]`).

### Separate bot browser (never Owner's Chrome)

- Uses **Playwright's bundled Chromium** with its own profile under
  `%LOCALAPPDATA%\PC2SheetRefreshBot\playwright_profiles\{privatecompany5,privatecompany1}`. It never attaches to,
  closes, or quits Owner's Chrome and opens no extra tabs there. Only the bot's own browser is closed.
- **Headless by default.** `headless = false` or `--headed` shows the window. If headless hits a
  captcha / 2FA / bot check / timeout, it retries once headed (`headed_retry_on_block`).
- **Logins are read at run time, never stored by the bot**:
  - PrivateCompany5: `[privatecompany3_login]` in `Desktop\New UI for Bot Test\bots\PrivateCompany3 Policy Conversion\config.ini`
  - PrivateCompany1: **<privatecompany1_ftp_user>** from the *PrivateCompany1 Crm* block of `Desktop\New UI for Bot Test\privatecompany7config.txt`
    (any other user is refused — <ck_login_user> has no FTP access)
- A failed step leaves a screenshot + HTML in `Downloads\pc2_bot_browser_debug\`.

### What each download does + its guard

| Source | Steps | Saved as | Guard (fails → no paste) |
|---|---|---|---|
| PrivateCompany5 PRIVATECOMPANY3 | Login → Reports → PRIVATECOMPANY3 Master Account Export, Begin `begin_date` (1/1/2020) – End today, **Include Archived ticked** (it defaults to OFF in a fresh session — likely cause of the short ~2,945-row exports), Excel → Run → waits for the **new** export to show Ready (older Ready exports are ignored) → Download | `PRIVATECOMPANY3MasterAccountExport_YYYYMMDD_HHMMSS.xlsx` | `min_rows`–`max_rows` (4,000–20,000), ≥70 columns |
| PrivateCompany1 Master Saleslog | Login (<privatecompany1_ftp_user>) → Library → FTP View → `master_sales_log.zip` → unzip | `master_sales_log_YYYYMMDD_HHMMSS.zip` → `master_sales_log.csv` (replaced only after guard) | QuoteId/EffectiveDate header, 150k–400k rows |
| PrivateCompany1 Finance Pmts | Login → Sales → Policies → **Finance Pmts only** → StartDate = today−14, EndDate = today → Search → right-click row → Export Grid Data → CSV → Export | `FinancePmtsonly_<privatecompany1_ftp_user>_MMDDYY_HHMMSS.csv` | 16 expected columns, 3k–40k rows, every PaymentDate inside the window, row count ≈ grid item count |

All three also fail if rows drop more than `max_drop_pct` (25%) below the last good download
(`logs\download_history.json`). Rejected files are renamed `*.rejected`.

**No silent fallback:** if a download fails the sheet is not pasted and the run stops
(no Save). `allow_stale_fallback = true` lets the bot use the newest existing file instead (logged as STALE).
`--paste-only` skips downloads on purpose and uses the newest existing files (still guarded).

## Requirements

- Windows + Excel on HUB-PC  
- `py -3` with `pywin32`, `requests`, `playwright` (`pip install -r requirements.txt`)
- Bot browser once: `py -3 -m playwright install chromium`
- Workbook should already be open in Excel (bot attaches; never Quits Excel; never touches Chrome)

## OneDrive settle before Save

After CalculateFull + Cron fit, and once Excel reports calc Done + Ready, the bot waits `pre_save_settle_seconds` (default **60**) before the safety copy + one final Save. Set to `30`, `60`, or `120` in `config.ini` `[run]`. `pre_calc_settle_seconds` (default 0) adds an optional wait before CalculateFull.


## Reliability (daily runs, 2026-10-07)

- **Run lock** `logs\run.lock` (pid + start). A second launch prints "already running" and exits 3. Stale if the pid is dead or the lock is older than `run.lock_stale_hours` (2).
- **Preflight** (`preflight.ps1`, start of run and again before pasting): Excel running, Test PC2 open, not read-only, nobody else listed in `Workbook.UserStatus`. Waits up to 10 min for Excel; if others are in the workbook it rechecks every 2 min up to 20 min, then skips the run (exit 4, "workbook in use by <names>").
- **All downloads first**: PrivateCompany5 PrivateCompany3, PrivateCompany1 Saleslog, PrivateCompany1 Finance, PrivateCompany6 BOB / PC2 Trans / PC2 Schedule, each guarded, before any paste. PrivateCompany6 retries DNS/connection/timeout/5xx errors 6 times (10+20+30+40+50 s). Full runs never paste an older CSV unless `allow_stale_fallback = true`. Browser downloads retry transient network errors twice (30 s, 60 s).
- **READY gate** (`pc2_excel_gate.ps1` / `wait_excel_ready.ps1`) at the start of every PowerShell step, after every paste (before the rename), and between every step: Excel Ready, CalculationState done, Test PC2 found; logs `READY after Xs`; waits up to 10 min. Plus 5 s between steps and 15 s after CalculateFull.
- **Post-paste row check** (`verify_sheet_rows.ps1`): each refreshed sheet's last row must match the source row count.
- **Cron fit is required** and is re-verified (every dependent column ends at the A2 spill's last row) or the attempt fails.
- **Whole-run retry**: a failure before the final Save waits 3 min and reruns from the top once (`ATTEMPT 2/2`). Not retried: Excel crash during Save (safety copy reported), a final-Save lock failure, workbook in use.
- **Final Save**: a non-crash Save error (lock/upload conflict) is retried every 30 s for 5 min after the safety copy.
- **Status**: one `RUN PASS|FAIL | ...` line at the end of the log, with per-sheet before->after rows, and `logs\last_run_status.json`.
- Exit codes: 0 PASS, 1 FAIL, 3 already running, 4 workbook in use, 70/71/72 Excel crash during Save / safety copy / before it.

## `--skip-privatecompany3` (2026-10-15, opt-in, default off)
`py run.py --skip-privatecompany3` (full mode only) skips the PrivateCompany5 PrivateCompany3 export **and** the PrivateCompany3BOB paste; every other sheet refreshes as usual. It exists for the PC2 Cron Chain: PrivateCompany3BOB needs only one successful update per day, so if the PrivateCompany3 export hangs ("Queued") after today's PrivateCompany3BOB was already saved, the chain re-runs with this flag. Without the flag nothing changes. In any non-full mode the flag is ignored with a warning.
