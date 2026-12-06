---
tags:
  - index
  - bots
  - command-center
---
# Bot Wireframes Index

> **Vault:** `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\ObsidianVault\New Vault`  
> **Command Center code (canonical):** `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test`

## Fleet reference (canonical)

- [[Fleet/QoL Catalog]] — every `QoL-*` ID
- [[Fleet/Failsafes Catalog]] — every `FS-P*` / `FS-B*` ID
- [[Fleet/Coverage]] — per-bot adoption matrix

## Coverage audit (vs `bots.json`)

| Status | Count | Notes |
|--------|------:|-------|
| Bots registered | 16 | All enabled in hub |
| Bot folders on E: (disk) | 18 | Includes 2 not in `bots.json` |
| Obsidian `Projects/<Name>/` | 17 | 16 registered + **Remove Unprocessed Payments** (unregistered) |
| Hub docs | 1 | `Projects/Command Center Hub/` |
| Optional deep-dive | 1 | PrivateCompany3 `10 Downpayment Date Detail` |
| Code-backed supplements | 16 | Section **Code-backed details** in 00–09 where enriched |

## 10-step wireframe (per bot)

Each bot under `Projects/<Name>/` has files **00–09** plus **10 Analysis**:

| # | Note |
|---|------|
| 00 | Overview |
| 01 | Architecture |
| 02 | UI Wireframe |
| 03 | Input Output |
| 04 | Process Steps |
| 05 | Multi-Worker |
| 06 | File Map |
| 07 | Checklist for Next Bot |
| 08 | Failsafes |
| 09 | Quality of Life |
| **10** | **Analysis** — data collection, COMPLETE/Excel outputs, Twilio |

Template (Clark Kent–grade superset): [[Templates/Bot Wireframe Template/README|Bot Wireframe Template README]] — copy 00–10 into `Projects/<Name>/`  
Fleet QoL reference: [[Templates/Bot Wireframe Template/09 Quality of Life]]  
**Code audit:** [[Code Audit Summary]] — adapter patterns, notifications matrix, manifest drift

## Analysis (fleet data map)

- [[Projects/Command Center Hub/09 Analysis Blueprint|Hub 09 Analysis Blueprint]] — **start here**: data domains, COMPLETE catalog, Twilio catalog, bot overlap
- Per-bot drill-down: `Projects/<Name>/10 Analysis` (linked from each bot overview)

## Clark Kent run notes (vault)

- [[Bots/Clark Kent - Remove Only Setup]]
- [[Bots/Clark Kent - AW-AZ Toggle Cheat Sheet]]
- [[Bots/Clark Kent - Input Template (Excel)]]
- [[Bots/Clark Kent - Inhouse Schedule Run 2026-08-12]]

## Command Center Hub

- [[Projects/Command Center Hub/00 Overview|Hub Overview]]
- [[Projects/Command Center Hub/01 Architecture|Hub Architecture]]
- [[Projects/Command Center Hub/02 UI Wireframe|Hub UI]] (RAM + CPU live chip)
- [[Projects/Command Center Hub/06 Adding Bots|Adding Bots]]
- [[Projects/Command Center Hub/07 Twilio Notify Map|Twilio map]]
- [[Projects/Command Center Hub/08 Bot Run Feedback Loop|QoL-N8 Bot Run Feedback Loop]] — success template + live issue tracker
- [[Projects/Command Center Hub/09 Analysis Blueprint|Analysis Blueprint]] — fleet data domains, COMPLETE/Excel + Twilio catalog

## Payment Sourcing Tasks

- [[Projects/CRMPC2 Payment Source Match/00 Overview|CRMPC2 Payment Source Match]] (`crmpc2-match`)
- [[Projects/PrivateCompany1 Apply Pay Source_/00 Overview|PrivateCompany1 Apply Pay Source_]] (`privatecompany1-apply-pay-source`)
- [[Projects/Apply to PrivateCompany1/00 Overview|Apply to PrivateCompany1]] (`apply-to-privatecompany1`)
- [[Projects/PrivateCompany1 Apply Loan ID/00 Overview|PrivateCompany1 Apply Loan ID]] (`privatecompany1-apply-loan-id`)

## PrivateCompany2 Tasks

- [[Projects/PrivateCompany2 Upload Bot New/00 Overview|PrivateCompany2 Upload Bot New]] (`privatecompany2-upload`)
- [[Projects/PrivateCompany2 Loan Mod/00 Overview|PrivateCompany2 Loan Mod]] (`privatecompany2-loan-mod`)
- [[Projects/PrivateCompany2 Disable Autopay/00 Overview|PrivateCompany2 Disable Autopay]] (`privatecompany2-disable-autopay`)
- [[Projects/PrivateCompany2 Collection Cron/00 Overview|PrivateCompany2 Collection Cron]] (`privatecompany2-collection-cron`)
- [[Projects/NEW CONVERSION BOT/00 Overview|NEW CONVERSION BOT]] (`new-conversion-bot`) — **expanded**

## PrivateCompany1 Conversion Tasks

- [[Projects/PrivateCompany1 Bring Inhouse/00 Overview|PrivateCompany1 Bring Inhouse]] (`privatecompany1-bring-inhouse`)
- [[Projects/PrivateCompany1 Cancellation Cron/00 Overview|PrivateCompany1 Cancellation Cron]] (`privatecompany1-cancellation-cron`)
- [[Projects/Auth Cron/00 Overview|Auth Cron]] (`auth-cron`)
- [[Projects/Remove Processed Payments Bot/00 Overview|Remove Processed Payments Bot]] (`remove-processed-payments-bot`) — **Clark Kent / expanded**
- [[Projects/Remove Unprocessed Payments/00 Overview|Remove Unprocessed Payments]] (`remove-unprocessed-payments`) — **on E: disk, not in bots.json yet**

## PrivateCompany3 Bots

- [[Projects/PrivateCompany3 Policy Conversion/00 Overview|PrivateCompany3 Policy Conversion]] (`privatecompany3-policy-conversion`) — also [[Projects/PrivateCompany3 Policy Conversion/10 Downpayment Date Detail|10 Downpayment Date Detail]]
- [[Projects/PrivateCompany1 New Sale Conversions/00 Overview|PrivateCompany1 New Sale Conversions]] (`privatecompany1-new-sale-conversions`)

## Payment pipeline (typical)


## Source of truth when docs drift

1. **`C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots\<Name>\`** — `README.md` + `bot_manifest.json`
2. `bots/<Name>/source/` worker/scrape code
3. Obsidian **Code-backed details** / **E: manifest results_ui** sections

## Enrichment status

Process Steps + Failsafes (**04**, **08**) are **source-depth** for all 16 bots (multi-agent pass from Command Center code). Deepest: Payment Sourcing, PrivateCompany2, PrivateCompany1 Conversion, PrivateCompany3 + New Sale.
