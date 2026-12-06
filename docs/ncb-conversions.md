# NCB conversions

Creates new Auto, Home or mixed warranty contracts on the PrivateCompany2 platform from a CSV.

- Detects the mode from the columns (vehicle columns for Auto, construction details for Home, a Policy Type column for
  mixed files).
- Fills the quote: coverage plan, term, deductible, pricing checks, customer, payment method, schedule.
- Threaded workers (default 2, up to 12) with `thread_ram_supervisor.py` adding or removing workers based on free memory.
- `popup_guard.py` and `qol_helpers.py` handle the platform's pop-ups, email fallbacks and retries.
- Recovery tools find loan IDs for rows that were created but not recorded.
- Output: `{input}_Complete.csv` or `{input}_Incomplete.csv`, plus a fixes workbook for failed rows.

Code: [`bots/ncb-conversions/`](../bots/ncb-conversions/). Knowledge base: `knowledge-base/Projects/NEW CONVERSION BOT/`.
