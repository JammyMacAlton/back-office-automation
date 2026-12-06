---
tags:
  - project
  - command-center
  - hub
---
# 00 Overview — Command Center Hub

> Code: `OneDrive\Desktop\New UI for Bot Test` · **Command Center v0.2.7**

## Canonical install (E:)

> **Source of truth:** `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\`  
> Command Center: `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\command_center\`  
> Bot registry: `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots.json` · Bot folders: `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots\`

One pywebview shell drives **16 registered bots** (+ 2 on disk not registered) via `bots.json` + per-bot `adapter.py`.

## Zones (manifest.category)

| Zone | Bots |
|------|------|
| PrivateCompany1 Conversion Tasks | Bring Inhouse, Cancellation Cron, Auth Cron, Remove Processed Payments, **Remove Unprocessed Payments** (disk only) |
| PrivateCompany3 Bots | PrivateCompany3 Policy Conversion, PrivateCompany1 New Sale Conversions |

## Notes

- One active job at a time
- Adapters never import bot `gui.py`
- Live telemetry: RAM + CPU + Chrome in header `#cc-ram` (~1s poll)
- RAM Efficiency via `command_center/ram_efficiency.py`
- Twilio: drawer toggle `send_sms` gates finish SMS
- **v0.2.4:** CSV input row count safecheck in bot drawer + **Input rows** counter at run start

## Links

- [[02 UI Wireframe]] · [[06 Adding Bots]] · [[07 Twilio Notify Map]] · [[08 Bot Run Feedback Loop|QoL-N8 Feedback Loop]] · [[09 Analysis Blueprint|Analysis Blueprint]]
- [[Bot Wireframes Index]]
