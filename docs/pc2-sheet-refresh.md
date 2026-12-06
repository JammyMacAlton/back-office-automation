# PC2 Sheet Refresh Bot

Keeps the shared operations workbook current. Runs at 6:00, 11:00 and 3:30 on its own, and as the first step of the chain.

1. **Download.** `browser_downloads.py` signs in and exports CSVs: the CRM master sales log (FTP library) and finance
   payments, the finance-company account export (PrivateCompany5), the payment gateway's batch report, and the loan platform's
   PrivateCompany6 cards (`privatecompany6.py`, public card API with retry and backoff).
2. **Paste.** One PowerShell script per sheet (`scripts/update_*_desktop.ps1`) pastes values through Excel COM and leaves
   formula columns alone.
3. **Fit formulas.** `fit_cron_dependents.ps1` and `sync_formulas_scoped.ps1` make formula columns match the data row count:
   no orphan formulas and no data without formulas. Spill formulas are never copied.
4. **Gate and save.** `pc2_excel_gate.ps1` waits for Excel to be ready, `pc2_filter_guard.ps1` refuses to paste into a
   filtered sheet, and `final_save_once.ps1` takes a safety copy and saves exactly once.

`preflight.ps1` runs first: right workbook, right folder, not read-only, nobody else editing.

Code: [`pc2-sheet-refresh-bot/`](../pc2-sheet-refresh-bot/).
