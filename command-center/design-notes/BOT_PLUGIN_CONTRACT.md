# Bot Plugin Contract

Every bot under `bots/<Name>/` must satisfy this contract so Command Center (and later AI) can drive it without knowing scrape internals.

## Required files

```
bots/<Name>/
  bot_manifest.json    # metadata + inputs/outputs
  adapter.py           # Python adapter module
  run_bot.bat          # optional; solo testing still OK
  source/              # bot implementation (unchanged ownership)
```

## `bot_manifest.json` schema

```json
{
  "description": "Scrape PrivateCompany1 CRM payment methods for QuoteIds.",
  "version": "1.0",
  "badge": "CC",
  "color": "#f59e0b",
  "tab": "privatecompany1",
  "adapter": "adapter.py",
  "capabilities": ["scrape_payments", "csv_quoteid_input"],
  "inputs": [
    {
      "key": "csv_path",
      "type": "file",
      "accept": [".csv"],
      "required": true,
      "label": "QuoteId CSV"
    },
    {
      "key": "worker_count",
      "type": "int",
      "default": 4,
      "min": 1,
      "max": 12,
      "label": "Workers"
    }
  ],
  "outputs": [
    {
      "key": "output_payments",
      "path_hint": "output_payments.csv",
      "label": "Payments CSV"
    }
  ],
  "config_files": ["source/config.txt"]
}
```

Rules:

- `id` must match the entry in hub `bots.json`
- `adapter` is a module path relative to the bot folder (usually `adapter.py`)
- `capabilities` are free-form tags for future AI routing
- `inputs` drive the Run panel dynamically — do not hardcode fields per bot in the UI if avoidable

**CSV deliverables:** Run outputs (`*_COMPLETE_*.csv`, RESULTS/Rerun sidecars, and other bot-written CSV handoffs) must be **UTF-8 without BOM**, comma-delimited via Python’s `csv` module with `newline=""`. Use `command_center.csv_write.CSV_OUTPUT_ENCODING` (or `open_csv_for_write`) on writes. Reading user inputs may still accept `utf-8-sig` for Excel exports.

## Adapter API

`adapter.py` must expose a module-level object or functions Command Center can call. Preferred: a class instance named `adapter` or a class `BotAdapter` with a no-arg constructor.

### Methods

```python
def get_info() -> dict:
    """Return id, name, capabilities, inputs, outputs (can mirror manifest)."""

def validate(job: dict) -> list[str]:
    """Return human-readable errors. Empty list = OK to start."""

def start(job: dict, event_queue) -> str:
    """
    Start work. Return job_id (str).
    Push events onto event_queue (multiprocessing.Queue or queue.Queue).
    Do not block forever on the caller thread — spawn workers/processes.
    """

def stop(job_id: str) -> None:
    """Signal stop / terminate workers for this job_id."""

def status(job_id: str) -> dict:
    """
    Return at least:
      { "state": "running"|"done"|"error"|"stopped",
        "counters": {...},
        "message": str }
    """
```

### Job dict (minimum keys)

```python
{
  "csv_path": str,          # absolute path
  "worker_count": int,
  "output_dir": str,        # usually the bot folder
  "bot_id": str,
  "extra": {}               # bot-specific optional knobs
}
```

### Event dict (minimum)

```python
{
  "type": "progress" | "result" | "log" | "done" | "error",
  "bot_id": str,
  "job_id": str,
  # type-specific fields:
  # progress: processed, total, worker_id
  # result: row dict or summary
  # log: level, message
  # error: message
  # done: counters
}
```

## Implementation notes for seed bots


- Reuse `source.worker.scrape_worker`
- Reuse `source.tracking.read_quotes`, `split_into_chunks`
- Credentials via existing `source/config.txt` / tracking helpers
- Primary output: `output_payments.csv` next to input or bot folder (match current GUI behavior)

### CRMPC2 Payment Source Match

- Reuse that folder’s `source.worker.scrape_worker` (PrivateCompany1 + PrivateCompany2)
- PrivateCompany2 creds via existing `config.ini` / tracking helpers
- Primary output: `match_results.csv`

### Import path tip

Adapters should add their own `source/` to `sys.path` (or use package-relative imports) so Command Center’s cwd does not break bot imports.

## What adapters must NOT do

- Launch `gui.py` / Tk windows
- Require the operator to use the per-bot GUI
- Write secrets into the repo
- Share browser sessions across different bot folders

## Hub registry (`bots.json`)

```json
{
  "bots_root": "bots",
  "bots": [
    { "id": "crmpc2-match", "folder": "CRMPC2 Payment Source Match", "enabled": true }
  ]
}
```

Manifest = source of truth for UI metadata. `bots.json` = discovery, enable flag, display order.
