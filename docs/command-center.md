# Command Center

A desktop hub (Python, pywebview, one HTML UI file) that runs every browser bot through the same contract.

**Plugin contract.** Each bot folder has a `bot_manifest.json` (name, category, inputs, toggles, capabilities) and an
`adapter.py` that implements validate, start, progress and stop. The hub never imports a bot's own GUI. Most bots use the
shared `FrameworkBotAdapter`, which gives them worker pools, dedupe, snapshots and RAM Efficiency for free. Adding a bot is
a folder plus a line in `bots.json`.

**Runs.** One active job at a time. Input CSVs are scanned and row-counted before start. Workers run as processes (or
threads for the conversion bot). `queue_supervision.py` and `thread_supervision.py` drain retries in waves and detect
stalls; `ram_efficiency.py` sizes the worker count to free memory.

**Reporting.** Each bot writes `{input}_COMPLETE_<KIND>.csv`. `email_report.py` and `sms_summary.py` turn that file into
the results email and text, so reports always match the output file.

**Fleet.** `fleet_link.py` / `fleet_rpc.py` let the other office PCs send heartbeats and run jobs through the hub over the
office LAN only, with signed requests. `fleet_health_report.py` and `fleet_daily_digest.py` summarize the fleet.

Code: [`command-center/`](../command-center/). Design notes: [`command-center/design-notes/`](../command-center/design-notes/).
Knowledge base: `knowledge-base/Projects/Command Center Hub/`.
