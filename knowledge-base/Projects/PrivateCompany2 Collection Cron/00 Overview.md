---
tags:
  - project
  - bot
  - overview
  - privatecompany2-collection-cron
---
# 00 Overview — PrivateCompany2 Collection Cron

> Command Center id: `privatecompany2-collection-cron` · Category: **PrivateCompany2 Tasks**  
> Code: `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots\PrivateCompany2 Collection Cron\`

## Summary

Submit PrivateCompany2 collection payments from Loan Id + Amount CSV.

| Field | Value |
|-------|-------|
| Systems | PrivateCompany2 |
| Workers | FrameworkBotAdapter Process, default 4 |
| Input | `Loan Id`, `Amount` |
| Output | `{input}_COMPLETE_COLLECTION.csv` |
| Config | Config.txt [login], escalation_limit, [twilio] |

## Navigation

- [[Bot Wireframes Index]]
- [[01 Architecture|Architecture]] · [[04 Process Steps|Process Steps]] · [[08 Failsafes|Failsafes]] · [[09 Quality of Life|QoL]] · [[10 Analysis|Analysis]]

## Code-backed details

| Version | 2.0.0 · badge LC |
| Dealer | `<dealer-store-2>` (hardcoded) |
| Finish summary | Includes **captured dollar total** ($ sum of success rows) |
| Adapter | FrameworkBotAdapter |

## Canonical install (E:)

> **Source of truth:** `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots\PrivateCompany2 Collection Cron\`  
> Hub root: `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\` · Registry: `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots.json`
