---
tags:
  - project
  - bot
  - overview
  - auth-cron
---
# 00 Overview — Auth Cron

> Command Center id: `auth-cron` · Category: **PrivateCompany1 Conversion Tasks**  
> Code: `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots\Auth Cron\`

## Summary

PrivateCompany1 CRM Add Payment authorization — Credit Card or Paper Check.

| Field | Value |
|-------|-------|
| Systems | PrivateCompany1 CRM |
| Workers | Process, default 4; **no paste-only** (Amount required) |
| Input | Quote ID, Policy No, Amount + drawer: Payment Type, Method Source |
| Output | `{input}_COMPLETE_AUTH.csv` |
| Config | Config.txt [login], .env [twilio] |

## Navigation

- [[Bot Wireframes Index]]
- [[01 Architecture|Architecture]] · [[04 Process Steps|Process Steps]] · [[08 Failsafes|Failsafes]] · [[09 Quality of Life|QoL]] · [[10 Analysis|Analysis]]

## Code-backed details

| Manifest | **v1.0.0** · Badge **AUTH** · Color `#22c55e` |
| Adapter | Custom `BotAdapter` (manual + RAM Efficiency) — **not** FrameworkBotAdapter |
| Workers | Default 4; **paste QuoteIds disabled** (Amount required) |
| Capabilities | `privatecompany1_auth_cron`, `csv_quote_policy_amount_input`, `credit_card`, `paper_check`, `add_payment`, `ram_efficiency_workers` |

**Key differentiator:** Reads Payments grid (cols 5–10) and routes: skip duplicate, skip declined, edit & authorize same-day Not Processed CC row, or Add Payment.

## Canonical install (E:)

> **Source of truth:** `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots\Auth Cron\`  
> Hub root: `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\` · Registry: `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots.json`
