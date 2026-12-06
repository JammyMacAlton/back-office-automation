# Clark Kent

For each Quote ID in your CSV, logs into **PrivateCompany1 CRM** and runs the Clark Kent pipeline on that policy.

## Setup

1. Copy `Config.txt` from another PrivateCompany1 bot (e.g. PrivateCompany1 Bring Inhouse) into this folder or `source/`.
2. Ensure `[login]` has `username` and `password` for PrivateCompany1 CRM. Clark Kent uses dedicated login **`<ck_login_user>`** in `Config.txt` (do not replace with <other_login_user> from other bots).
3. **PrivateCompany1 Administration** (optional): `AdminConfig.txt` in bot root or `source/` — separate login for `https://<tenant>.admin.privatecompany1.example.com/` (e.g. admin-side tasks). CRM runs still use `Config.txt` only.

## Input CSV / Excel (53 columns — policy export + Run_* toggles)

**Export columns A–AV** through `ResponseCode` (includes `Term` at X as passthrough only).

**Run toggles (AW–BC):**

| Column | CK | Role |
|--------|-----|------|
| **Run_FinanceProgram** | CK-2 | Y/blank = run; N = skip. Uses **ProgramName (AS)** — blank → PrivateCompany |
| **Run_RemoveUnprocessedPayments** | CK-4 | Y/blank = run remove; N = skip |
| **Run_CCUpdate** | CK-3 | **Blank or CC** = card on file; **Monthly Invoice** = set invoice; **N** = skip |
| **Run_SchedulePayments** | CK-5 | blank/`0` → **60 mo**; number → that many months; **N** = skip |
| **Run_UpdateFirstPmtDate** | CK-6 | Y/Yes = update **First Pmt** (= AF); N/blank = skip. Legacy files without this column: follows **Run_UpdateNextPmtDate** |
| **Run_UpdateNextPmtDate** | CK-6 | Y/Yes = update **Next Pmt** (= AF + 1 mo); N/blank = skip |

**Other drivers:**

| Column | Role |
|--------|------|
| **QuoteId (A)** | Required — open policy (CK-1) |
| **ProgramName (AS)** | Program **value** for CK-2 (not the toggle) |
| **FinanceFirstPaymentDate (AF)** | First pay date for CK-5 (+1 mo rule if same-month day passed) |

**Step rules:** CK-1 → CK-2 → CK-4 → CK-3 → CK-5 (each gated by its Run_* toggle).

**Quote-only rows** (QuoteId only, no first pay date): CK-1 → CK-2 → CK-4 → CK-3 — no schedule.

Legacy files with **RunRem**, **RunCard**, **Term=Y/N** still work.

Use **Use template** in Command Center for `input_template.xlsx` (wide Input sheet + Rules legend). The template includes **9 example rows** (QuoteIds **<QUOTE_ID>**, **<QUOTE_IDS>**) showing common AW–AZ patterns — replace those QuoteIds with your export or delete the example rows before running.

Full column letter rubric (A–BE → CK): [`CLARK_KENT_COLUMN_RUBRIC.md`](CLARK_KENT_COLUMN_RUBRIC.md) — also on the Excel **Rules** sheet under **Column rubric**.

Legacy headers (`PaymentDate`, `ProgramN`, `Quote ID`, etc.) still map via aliases.

## Output

**Daily review:** open `{your_input}_RESULTS.xlsx` beside your input. **Audit:** `{your_input}_COMPLETE_REMOVE_PROCESSED.csv` — **values only** (what changed: program, payment source, dates, etc.). No Y/N Ran columns, no done/skipped flags, no input-column echo. Optional columns appear only when at least one row has a value.

Finish **SMS** lists per-step counts (admin coverage, product corrected, finance program, remove, dates, etc.) — not a generic "completed" total.

### Pre-ship tests (run before publish)

```bat
python -m unittest bots/Remove Processed Payments Bot/tests/test_ck6_first_next_toggles.py bots/Remove Processed Payments Bot/tests/test_sms_overview_clark.py bots/Remove Processed Payments Bot/tests/test_ck_sms_metrics.py bots/Remove Processed Payments Bot/tests/test_complete_csv_columns.py bots/Remove Processed Payments Bot/tests/test_simplified_results.py
```

### COMPLETE CSV columns

| Column | Filter use |
|--------|------------|
| **QuoteId** | Policy quote ID |
| **Status** | `success` / `failure` / `error` |
| **StepsRun** | e.g. `CK-1,CK-2,CK-4,CK-3` |
| **Program_Ran** | `Y` / `N` — finance program step ran |
| **Program_Name** | Program name when ran (e.g. PrivateCompany) |
| **Program_Status** | `done` / `skipped` |
| **Remove_Ran** | `Y` / `N` — remove unprocessed ran |
| **Remove_Status** | `done` / `skipped` |
| **Card_Ran** | `Y` / `N` — card step ran |
| **Card_Result** | `CC set` / `Already CC` / `No CC on file` / `Skipped` / `Error` |
| **Card_Status** | `done` / `skipped` |
| **Schedule_Ran** | `Y` / `N` — schedule step ran |
| **Schedule_Status** | `done` / `skipped` |
| **Schedule_Term** | e.g. `60 mo` when scheduled |
| **ErrorMessage** | Failure detail (blank on success) |
| **Summary** | One-line human review |
| **Worker** | Worker number |
| **ProcessedAt** | Timestamp |

**Column prefixes:** Program = CK-2, Remove = CK-4, Card = CK-3, Schedule = CK-5 (`StepsRun` still lists internal CK ids for audit).

Every successful policy also gets a **human History note** (CK-SUMMARY) listing what Clark Kent actually changed — but only when every attempted step succeeded (no step errors). That is separate from the PrivateCompany9/PrivateCompany3 bring-inhouse note (CK-NOTE). COMPLETE columns: `RunNote_Ran` / `RunNote_Status` / `RunNote_Text` (`RunNote_Text` is **Yes** or **No**).

Full input CSV is saved under `source/runs/<timestamp>/input_snapshot.csv` for audit.

## Test UI (standalone)

Double-click **`RUN_GUI.bat`** or:

```bat
cd bots\Remove Processed Payments Bot\source
python gui.py
```

## Command Center

Pick **Clark Kent**, attach CSV or Excel (Input sheet), set workers, Start.
