---
tags:
  - project
  - bot
  - files
  - new-conversion-bot
---
# 06 File Map — NEW CONVERSION BOT

```
bots/NEW CONVERSION BOT/
├── bot_manifest.json       # v8.10.10
├── adapter.py              # load_bot_chain isolation (memory_stats shadowing)
├── README.md
├── config.txt / config.sample.txt
├── Samples/                # preferred hub templates
├── VERSION.txt / BUILD_STAMP.txt
└── source/
    ├── privatecompany2_combined_conversion.py  # core Selenium + GUI
    ├── conversion_runner.py          # thread worker pool
    ├── hub_run.py                    # Command Center entry (no Tk)
    ├── thread_ram_supervisor.py      # RAM Efficiency for threads
    ├── memory_stats.py               # RAM/CPU telemetry
    ├── qol_helpers.py                # Complete/Incomplete publish
    ├── bot_version.py
    └── conversion_gui_layout.py      # standalone GUI layout
```

Hub registry: `bots.json` → id `new-conversion-bot`

## Code-backed details

```
bots/NEW CONVERSION BOT/
├── bot_manifest.json       # v8.10.10
├── adapter.py              # load_bot_chain isolation (memory_stats shadowing)
├── README.md
├── config.txt / config.sample.txt
├── Samples/                # preferred hub templates
├── VERSION.txt / BUILD_STAMP.txt
└── source/
    ├── privatecompany2_combined_conversion.py  # core Selenium + GUI
    ├── conversion_runner.py          # thread worker pool
    ├── hub_run.py                    # Command Center entry (no Tk)
    ├── thread_ram_supervisor.py      # RAM Efficiency for threads
    ├── memory_stats.py               # RAM/CPU telemetry
    ├── qol_helpers.py                # Complete/Incomplete publish
    ├── bot_version.py
    └── conversion_gui_layout.py      # standalone GUI layout
```
