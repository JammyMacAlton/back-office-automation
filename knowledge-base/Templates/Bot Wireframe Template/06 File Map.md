---
tags:
  - template
  - bot
  - files
---
# 06 File Map — {Bot Display Name}

> **Template note:** Mark **required** vs **optional** for your bot. Delete unused lines.  
> **Example:** [[Projects/Remove Processed Payments Bot/06 File Map|Clark Kent tree]]

```
C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots\{Bot Folder Name}/
├── bot_manifest.json          # REQUIRED — id must match bots.json
├── adapter.py                 # REQUIRED — hub plugin
├── README.md                  # REQUIRED — operator setup
├── input_template.csv         # REQUIRED (or xlsx)
├── [OPTIONAL] input_template.xlsx
├── [OPTIONAL] CLARK_KENT_COLUMN_RUBRIC.md   # or bot-specific rubric at root
├── Config.txt / config.txt    # REQUIRED — [login]
├── .env                         # OPTIONAL — Twilio secrets
├── [OPTIONAL] RUN_GUI.bat / run_bot.bat
├── [OPTIONAL] {Bot Name}.exe    # packaged standalone — not used by hub
├── [OPTIONAL] _internal/        # PyInstaller bundle
├── [OPTIONAL] dissection/       # from tools/new_bot.py --exe
├── [OPTIONAL] recovered_src/    # decompiled / hand-reconstructed source
└── source/
    ├── {core_module}.py       # REQUIRED — main Selenium logic
    ├── worker.py              # REQUIRED for Process workers
    ├── [OPTIONAL] twilio_notify.py
    ├── [OPTIONAL] email_notify.py
    ├── [OPTIONAL] gui.py      # standalone only
    ├── [OPTIONAL] local_run.py
    ├── [OPTIONAL] test_*.py
    ├── [OPTIONAL] eta_tracker.py
    └── runs/{YYYYMMDD_HHMMSS}/
        ├── worker_{n}.log
        ├── worker_{n}_results.csv
        ├── [OPTIONAL] input_snapshot.csv
        ├── [OPTIONAL] download_log.csv
        └── prior_*              # archived COMPLETE outputs
```

## Hub registry

- **`C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots.json`** — `{ "id": "{bot-id}", "folder": "{Bot Folder Name}", "enabled": true }`

## Reference docs (E: — read only)

| Doc | Purpose |
|-----|---------|
| `docs/BOT_PLUGIN_CONTRACT.md` | Adapter API |
| `docs/BOT_DISSECTION_WORKFLOW.md` | exe → recovered source |
| `docs/COMMAND_CENTER_SPEC.md` | Hub UI spec |
| `bots/_template/` | Scaffold copied by `tools/new_bot.py` |

## Code-backed details

- {Any file not listed above that exists in this bot}
