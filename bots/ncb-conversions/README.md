# NEW CONVERSION BOT

PrivateCompany2 Combined Conversion **8.10** (Auto / Home / Mixed). Hub integration uses `Python_Source` from `Documents\BOTS\8.10UpdatedNewConversionBot`.

- id: `new-conversion-bot`
- Config: `source/config.txt` with `[CREDENTIALS] email` / `password`
- Output: `{input}_Complete.csv` or `{input}_Incomplete.csv` (8.10 QoL naming)
- Worker modes: **Manual** (fixed workers) or **RAM Efficiency** (dynamic scale via thread supervisor)
- Home property fields (Bedrooms, Bathrooms, Square Footage, Year of Construction): CSV **blank or `0`** → types **`0`** into PrivateCompany2 (does not skip). Mixed Home rows still reject a blank in those columns before start; a literal `0` runs.
- **`Coverage_DropDown` column:** when the Home Coverage dropdown is present, bot uses **`select_first_nonempty_option`** (skips blank placeholder row; CSV ignored). Retries after Term if options load late. Legacy header `0` or `Coverage` still accepted on the sheet.
- **`Effective Date` column (Home):** Coverage Start Date uses **Today first**; CSV Effective Date only if Today does not stick. Yes-retry uses the same path. **Payment Day** unchanged (first payment date on next page).
- **Output `notes` (8.10.20):** includes card status — `card added`, `Provide Later — no card in CSV`, `card not added`, or `card not attempted`.
- **Exact failures (8.10.21):** `error_type` + `error_message` pinpoint address, duplicate customer, email, credit auth, protections stall, coverage, card — from visible PrivateCompany2 text, not generic timeouts.

## Source sync

When updating from the standalone 8.10 build, copy these files into `source/`:

- `privatecompany2_combined_conversion.py`
- `conversion_runner.py`
- `thread_ram_supervisor.py`
- `memory_stats.py`
- `qol_helpers.py`

Command Center entry point: `source/hub_run.py` (do not launch the Tk GUI from the hub).

**Note:** `adapter.py` must load bot source via `load_bot_chain()` — Command Center already registers `command_center/memory_stats.py` as top-level `memory_stats`, which would break a plain `import hub_run` without isolation.
