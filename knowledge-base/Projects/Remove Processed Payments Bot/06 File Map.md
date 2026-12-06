---
tags:
  - project
  - bot
  - files
  - remove-processed-payments-bot
---
# 06 File Map — Remove Processed Payments Bot

```
bots/Remove Processed Payments Bot/
├── CLARK_KENT_COLUMN_RUBRIC.md   # ← root, not source/
├── RUN_GUI.bat
├── input_template.xlsx          # generated
└── source/
    ├── payment_core.py          # CK pipeline + xlsx template builder
    ├── gui.py                   # standalone test UI
    ├── local_run.py
    ├── twilio_notify.py
    └── email_notify.py
```

Hub registry: `bots.json` → id `remove-processed-payments-bot`

## Code-backed details

```
bots/Remove Processed Payments Bot/
├── CLARK_KENT_COLUMN_RUBRIC.md   # ← root, not source/
├── RUN_GUI.bat
├── input_template.xlsx          # generated
└── source/
    ├── payment_core.py          # CK pipeline + xlsx template builder
    ├── gui.py                   # standalone test UI
    ├── local_run.py
    ├── twilio_notify.py
    └── email_notify.py
```
