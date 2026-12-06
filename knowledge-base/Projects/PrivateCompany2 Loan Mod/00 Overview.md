---
tags:
  - project
  - bot
  - overview
  - privatecompany2-loan-mod
---
# 00 Overview — PrivateCompany2 Loan Mod

> Command Center id: `privatecompany2-loan-mod` · Category: **PrivateCompany2 Tasks**  
> Code: `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots\PrivateCompany2 Loan Mod\`

## Summary

Apply loan-modification discounts as payments from Loan Id + Amount CSV.

| Field | Value |
|-------|-------|
| Systems | PrivateCompany2 (dealer <dealer-store-2>) |
| Workers | FrameworkBotAdapter Process, default 4 |
| Input | `Loan Id`, `Amount` |
| Output | `{input}_COMPLETE_LOANMOD.csv` |
| Config | Config.txt [login], [rules] escalation_limit, .env |

## Navigation

- [[Bot Wireframes Index]]
- [[01 Architecture|Architecture]] · [[04 Process Steps|Process Steps]] · [[08 Failsafes|Failsafes]] · [[09 Quality of Life|QoL]] · [[10 Analysis|Analysis]]

## Code-backed details

| Adapter | `FrameworkBotAdapter` (shared hub framework — RAM Efficiency, dedupe, snapshots) |
| Notifications | Twilio + optional email (`[email]` in Config.txt, hub `send_email`) |
| Also shipped | `PrivateCompany2 Loan Mod.exe` for double-click standalone runs |

## Canonical install (E:)

> **Source of truth:** `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots\PrivateCompany2 Loan Mod\`  
> Hub root: `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\` · Registry: `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots.json`
