---
tags:
  - index
  - audit
  - command-center
---
# Code Audit Summary

> **Read-only audit** of Command Center bots vs Obsidian wireframes.  
> **Canonical source:** `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots\`  
> **Vault:** `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\ObsidianVault\New Vault\`  
> **Last enriched:** 2026-08-13 (E: drive sync)

Each bot note **00–09** includes **`## Code-backed details`** and/or **`## Canonical install (E:)`** where enriched from source. Bots with `results_ui` in manifest also have **`## E: manifest results_ui`** in `02 UI Wireframe`.

## Coverage

| Item | Count |
|------|------:|
| Bots in `bots.json` (E:) | 16 |
| Bot folders on E: disk | 18 |
| Obsidian project folders | 17 |
| Notes per registered bot (00–09) | 10 each |
| Remove Unprocessed Payments | 00–09 (unregistered) |

## On E: disk but NOT in `bots.json`

| Folder | Has adapter | Obsidian |
|--------|:-----------:|:--------:|
| **Remove Unprocessed Payments** | Yes | Yes (00–09) |
| **PC2 Payment Apply Bot** | No (stub `payment_apply_core.py` only) | No |

## Adapter patterns (from E: code)

| Pattern | Bots |
|---------|------|
| `FrameworkBotAdapter` | Apply to PrivateCompany1, PrivateCompany2 Loan Mod, PrivateCompany2 Collection Cron, PrivateCompany1 Bring Inhouse, PrivateCompany1 Cancellation Cron, **Remove Unprocessed Payments** |
| `ClarkKentAdapter` | Remove Processed Payments Bot |

## Clark Kent manifest vs adapter (E:)

| Source | Capabilities |
|--------|--------------|
| `bot_manifest.json` | `privatecompany1_crm_login`, `remove_processed_payments`, `csv_quoteid_input`, `ram_efficiency_workers` |
| `adapter.py` | Full CK pipeline: + `update_finance_program`, `remove_unprocessed_payments`, `card_on_file`, `schedule_finance_payments` |

Manifest says **50-column** export; rubric/doc uses **52 columns A–AZ**.

## Remove Unprocessed vs Clark Kent

| | Remove Unprocessed Payments | Clark Kent |
|--|----------------------------|------------|
| id | `remove-unprocessed-payments` | `remove-processed-payments-bot` |
| Registered | No | Yes |
| Scope | Single Payments-menu action | CK-1…CK-5 pipeline |
| CK-4 overlap | Same PrivateCompany1 menu action | Gated by `Run_RemoveUnprocessedPayments` |

## Known manifest vs code drift

| Bot | Issue |
|-----|-------|
| NEW CONVERSION BOT | `[email]` standalone only; hub SMS only |
| Clark Kent | Manifest capabilities shorter than adapter |

## Payment pipeline

```mermaid
flowchart LR
  A --> C[PrivateCompany1 Apply Pay Source_]
  C --> D
  E[Apply to PrivateCompany1] --> F[PrivateCompany1 CRM payments grid]
  G[Remove Unprocessed Payments] --> H[PrivateCompany1 Payments menu only]
  I[Clark Kent] --> J[Full CK pipeline incl CK-4]
```

## Index

→ [[Bot Wireframes Index]]
