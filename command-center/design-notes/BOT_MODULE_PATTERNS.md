# Bot module patterns

How an individual bot under `bots/` is actually structured, based on
`docs/COMMAND_CENTER_SPEC.md` (the hub side) and `docs/BOT_PLUGIN_CONTRACT.md`
(the adapter contract) — this file is about what's *inside* a bot.

**Data layer note:** there is no SharePoint, Power Automate, or Excel API
integration anywhere in this codebase (checked — zero matches beyond
`csv.excel`, the Python CSV-dialect name, and a log string mentioning
Excel). The real data layer is **flat CSV files in/out + Selenium browser
automation against the CRM + Twilio for SMS**. If SharePoint/Power Automate
is a planned addition rather than already-existing behavior, treat
everything below as the pattern to extend, not something to replace.

## Folder structure

```
bots/<Bot Name>/
  adapter.py          ← Command Center's ONLY entry point into this bot
  bot_manifest.json   ← registry metadata: inputs, outputs, results table columns
  config.txt          ← CRM_USERNAME / CRM_PASSWORD (or an [login] section)
  .env                ← Twilio creds etc., loaded separately from config.txt
  README.md / DETAILS.md
  source/
    worker.py         ← the actual scrape/automation loop (multiprocessing target)
    crm_bot.py         ← Selenium wrapper class for this CRM
    tracking.py         ← this bot's CSV schema: read/write/validate
    config.py           ← thin config loader (mostly delegates to hub_bot_paths)
    gui.py               ← the bot's OWN standalone GUI — never imported by Command Center
```

## Import hierarchy

```
command_center/adapter.py           (per-bot, in bots/<Bot>/)
    ↓ imports
command_center.isolated_import.load_bot_chain(...)   ← loads source/{config,tracking,crm_bot} in ISOLATION
command_center.bot_runner.run_worker                 ← multiprocessing.Process target
command_center.hub_bot_paths                          ← shared config/credential path resolution
command_center.{ram_efficiency, twilio_notify, queue_supervision, csv_write, cleanup}
    ↓ worker process (separate interpreter) imports
source/worker.py → source/crm_bot.py, source/tracking.py   (fresh import per child process)
```

`isolated_import.load_bot_chain` exists specifically because two bots both
have a `source/config.py`, `source/tracking.py`, `source/crm_bot.py` — those
must never collide in `sys.modules`, hence the isolation. Each spawned
worker also runs in its own OS process (`bot_runner.run_worker` is the
`multiprocessing.Process` target), so within a worker there is nothing to
collide with either — it just imports `source/worker.py` fresh in the child
interpreter.

## Error-handling pattern — layered, not one blanket try/except

- **Per-item** — `worker.py`'s `_process_quote_with_renderer_failsafe`
  catches around a single row, classifies the failure (renderer timeout vs.
  a real error), and has an escalating retry ladder (wait + refresh tab →
  restart browser + re-login) before giving up and returning a
  `{"status": "error", ...}` result row rather than crashing the worker.
- **Per-worker** — the outer `try/except Exception` in `scrape_worker`
  catches anything unhandled, logs via `logger.exception`, and emits a
  `worker_error` event carrying the in-flight item back to the adapter so
  it can be re-queued — a worker dying never silently drops work.
- **Adapter-level** — `_handle_raw` / `queue_supervision.handle_worker_error`
  requeues on `worker_error`, and `_finish` wraps the final CSV write and
  the Twilio send each in their own `try/except`, so a write failure or an
  SMS failure degrade the completion message instead of losing results.

## Logging setup

Per-worker file logger, not a shared root logger:
`logging.getLogger(f"scrape_worker.{worker_id}")` →
`runs/<timestamp>/worker_<id>.log`, format
`%(asctime)s [%(levelname)s] %(message)s`.

Live UI feedback is a **separate channel** — workers `event_queue.put(...)`
dicts (`progress`, `result`, `worker_status`, etc.), which the adapter's
`_supervise` / `_drain_once` turn into the events the Command Center UI
polls for. Logging is for post-mortem; the event queue is for live status.
Don't conflate the two when adding either.

## Naming conventions

- Modules: lowercase snake_case matching role (`crm_bot.py`, `tracking.py`,
  `queue_supervision.py`)
  and `bot_manifest.json`
- Functions: verb-first snake_case (`read_quotes`, `write_results`,
  `scrape_worker`, `_process_quote_with_renderer_failsafe`) — private
  helpers prefixed `_`
- Event dict `"type"` values: snake_case verbs/nouns (`task_claimed`,
  `worker_started`, `worker_error`)

## Config layer

`command_center/hub_bot_paths.py` is the shared resolver every bot's
`tracking.py` / `config.py` calls into:

- `config_search_paths()` — ordered candidate list (portable-hub /
  frozen-exe / dev-source), same logic whether running from the hub, a
  coworker's shared-drive copy, or a standalone bot exe.
- `read_crm_credentials()` — parses `config.txt` either as an INI
  `[login]` section or flat `CRM_USERNAME=` / `CRM_PASSWORD=` lines, first
  match wins across the search path.
- `.env` is handled separately via `env_lookup_chain()` — first non-empty
  value wins across `config's env_file=` → bot root → `source/` → hub root.

Everything reads config through this module rather than each bot rolling
its own path-guessing logic — the same resolver has to work whether the
code is running from the dev hub, a frozen `.exe`, or a coworker's shared
drive copy.

## SharePoint / Power Automate / Excel

Not present. Search the repo yourself if this needs re-verifying after
changes: `grep -rli "sharepoint\|power ?automate\|graph\.microsoft" bots
--include="*.py"`. Current data path end-to-end:

```
input CSV (QuoteId/LoanId rows)
  → source/tracking.py reads + validates
  → source/crm_bot.py drives the CRM via Selenium
  → source/tracking.py writes result rows to CSV
  → command_center/twilio_notify.py sends a completion SMS
```

## Testing / verification

`_internal/dev/id_check.py` is the only **deploy-blocking** gate (run
before any UI file is copied into `dist/` — see `CLAUDE.md`). Beyond that,
verification is plain **pytest**, function-based (`test_*.py`), no
fixtures/mocking framework, no `conftest.py`, no CI runner:

- `command_center/test_patch_notes.py`
- `command_center/test_queue_supervision.py`
- `command_center/test_ram_efficiency_cap.py`
- `command_center/test_run_errors.py`

These test pure logic (patch-note diffing, queue wind-down state machine,
RAM cap math, error-rule matching) using `tempfile.TemporaryDirectory()`
for filesystem isolation — none of them touch Selenium or a real CRM.
There is **no automated test coverage of `worker.py` / `crm_bot.py`
itself**; verification of the actual scrape logic is manual, per the
playbook in `WHERE THINGS LIVE.md` (what makes an edit go live, how to
prove it took).
