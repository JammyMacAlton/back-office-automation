# PC2 Sheet Refresh Bot - CHANGELOG

## 2026-11-18 - soft Cron fit for Ops Lead's new tabs: PrivateCompany3 0 + 0 Pay PC2 (Owner OK'd in chat, 5:31 PM CT)
- New `run.cron_fit_soft_sheets` (config.ini / config.example.ini; config.py default) = `PrivateCompany3 0|spill|optional, 0 Pay PC2|spill|optional`.
- `pipeline.final_save`: right after the REQUIRED Cron fit is verified, `_soft_cron_fit()` runs the same unchanged `fit_cron_dependents.ps1`
  on that list (own log/summary: Downloads\fit_cron_soft_log.txt / fit_cron_soft_summary.json). Fills row-2 dependent formulas
  (PrivateCompany3 0 B:M, 0 Pay PC2 D:O) down to the A2 spill last row and clears below; column A / spill formulas never written.
- FAIL-SAFE: non-zero exit, timeout or any exception = WARNING in the run log, run continues exactly as before (never blocks the Save).
- Required list unchanged (PrivateCompany3 1+ and PC2 1 + Dialer were already fitted there). 0 Pay Dialer = A1 VSTACK spill, nothing to fit.
- Tests: tests\test_soft_cron_fit_20261118.py (6) + full suite 76 OK; real-Excel proof on a deleted file copy (own hidden Excel).
- Backups: *.bak_20261118_1737 (pipeline.py, config.py, config.ini, config.example.ini, CHANGELOG.md).

## 2026-10-31 - linked lists refresh + privatecompany2 Cron dealer filter (Owner OK'd items 3 and 4)

Backups: source\pipeline.py.bak_20261031_links, ..\PC2 Cron Chain\chain.py.bak_20261031_links

### New step "links" (after tagged, before sync)
- Refreshes the p- and Hold+Mod List links (Master P-Compilation, PrivateCompany Holding List, PrivateCompany2 Backouts New on the manager's OneDrive).
- scripts\update_linked_lists_desktop.ps1, phase probe: OUR OWN hidden Excel opens each SharePoint source read-only, checks the
  'compilation' headers, logs last-saved time/age/author/rows, and works out the expected p- and Hold+Mod row counts.
  (The sources are not synced locally on HUB-PC, so the probe is the "is it reachable" check.)
- Phase update: UpdateLink only for sources that passed, in the workbook's Excel with DisplayAlerts/AskToUpdateLinks off
  (restored after), recalcs p- and Hold+Mod, logs rows before/after and error cells.
- Hard timeouts (real wait, not the old run_powershell one): probe 120s, update 180s. On timeout we kill our PowerShell PID,
  and our own probe Excel by PID (checked: EXCEL, started by this step). Owner's Excel is never killed.
- Never stops the refresh: any problem logs "WARN LINKED LISTS NOT REFRESHED ... | sources: <ages>" and keeps old values.
- Any source older than 24h logs "WARN LINKED LIST SOURCE STALE" (still updates).
- Optional config [links] probe_timeout_seconds / update_timeout_seconds / stale_hours.

### New step "dealer" (after links) + check in final_save
- scripts\privatecompany2_dealer_filter_desktop.ps1 wraps privatecompany2 Cron!A2 once (marker pc2dealerok) in
  LET(...FILTER(..., dealer in the chain's allowed Store 2/3 list)). Original formula is saved to
  logs\privatecompany2_cron_A2_before_dealer_filter.txt. Auth Cron is NOT changed.
- After CalculateFull (before Cron fit) the check logs privatecompany2 Cron rows before/after and each dropped loan.
- If it would drop more than 10 loans it puts the original formula back and WARNs. Never stops the refresh.
- To undo by hand: paste the saved formula back into privatecompany2 Cron!A2.

### chain.py
- run_refresh now repeats each refresh step warning into the chain log ("Refresh step warning (links): ...").

### Proof (copies in C:\Temp, own hidden Excel, 10/31)
- Links on the 10/15 copy: Hold+Mod 18857 -> 20485, p- 2301 -> 2301, 0 error cells; matches the sources.
- Missing source, probe hang (25s) and update hang (40s): WARN NOT REFRESHED, copy unchanged, only our Excel PIDs killed.
- Dealer on today's copy: privatecompany2 Cron 1311 -> 1308, dropped <QUOTE_IDS>; every other sheet's spill count unchanged.
- Max-drop 2 test: reverted, formula identical to the original, 1311 rows.
- Tests: refresh bot 59 passed; chain suite 699 passed / 1 known old failure; autoresume+weekend 185 passed.

## 2026-10-31 (11:30 AM CT) - links step: busy-Excel safety (Claude's 10:58 note)

Backup: source\pipeline.py.bak_20261031_linksready (also tests + this file)

- Hold+Mod stays linked to PrivateCompany2 Backouts New.xlsx - Owner confirmed "the backouts one that works". PrivateCompany2 Backouts.xlsx
  can't be opened from the manager's OneDrive.
- What was already there: after every step, excel_gate("after <step>") polls Ready/CalculationState for up to 600s and
  treats COM busy as "keep waiting"; not ready -> ExcelNotReadyError -> whole-run retry (attempt 2/2 after 180s).
  Gaps closed below: that gate has no hard cap if a COM call blocks outright, and attempt 2 would call UpdateLink again.
- UpdateLink is only called when every source opened in the probe within 30s ([links] fast_open_seconds). Slower =
  "WARN LINKED LISTS NOT REFRESHED ... slow to open", old values kept.
- After an update timeout: bounded READY wait (the normal read-only READY gate script, 300s, [links] ready_wait_seconds,
  under a hard timeout that kills only our PowerShell).
  - READY again -> WARN, the refresh continues.
  - Still busy -> WARN, then _run_attempt raises LinksExcelBusyError right after the links step (skips the unbounded
    between-step gate), and the existing whole-run retry takes over. Nothing is saved in that attempt.
- After an update timeout, UpdateLink is not called again in the same run (the retry attempt does the probe only).
- Owner's Excel is never killed or restarted by this step - not even as a last resort.
- Tests: refresh bot 66 passed (7 new busy-Excel tests); chain suite 699 passed / 1 known old failure;
  autoresume+weekend 185 passed. Real-process check: a blocked READY wait was stopped at its 65s hard limit, only our
  PowerShell PID killed, Excel 8544 untouched.
