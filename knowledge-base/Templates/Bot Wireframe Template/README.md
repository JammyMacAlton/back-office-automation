---
tags:
  - template
  - bot
  - index
---
# Bot Wireframe Template — README

Clark Kent–grade **annotated superset** for documenting Command Center bots in Obsidian. Each file includes `[OPTIONAL]` sections — delete what does not apply to your bot.

## Quick start

1. Duplicate folder `Templates/Bot Wireframe Template/` → `Projects/{Your Bot Name}/`
2. Rename note titles: replace `{Bot Display Name}` and `{bot-id}`
3. Work through **07 Checklist for Next Bot** while implementing on `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test`
4. Fill **04 Process Steps** and **08 Failsafes** from source last (deepest content)
5. Add link in [[Bot Wireframes Index]]

## The 11 notes (00–10)

| # | File | Purpose |
|---|------|---------|
| 00 | [[00 Overview]] | Summary, manifest, E: path, navigation |
| 01 | [[01 Architecture]] | Adapter pattern, components, job keys, events |
| 02 | [[02 UI Wireframe]] | Drawer ASCII, counters, results_ui, tabs |
| 03 | [[03 Input Output]] | Columns, statuses, config, outputs |
| 04 | [[04 Process Steps]] | Portal steps, mermaid, element IDs |
| 05 | [[05 Multi-Worker]] | Queue, RAM, rescue, shutdown |
| 06 | [[06 File Map]] | Folder tree, bots.json entry |
| 07 | [[07 Checklist for Next Bot]] | Scaffold → hub → Obsidian |
| 08 | [[08 Failsafes]] | Skip/retry/stop matrix |
| 09 | [[09 Quality of Life]] | Fleet QoL + per-bot checklist |
| 10 | [[10 Analysis]] | Data collection, COMPLETE/Excel analysis, Twilio outputs |

## Reference bots by complexity

| Tier | Bot | Copy ideas from |
|------|-----|-----------------|
| **Framework** | Apply to PrivateCompany1 | FrameworkBotAdapter, results_ui, email, dollar SMS |
| **Auth / grid** | Auth Cron | Drawer params, payment grid routing, dynamic_pause |
| **PrivateCompany3** | PrivateCompany3 Policy Conversion | XLSX, Incomplete file, live step_done, QoL-N3–N5 |
| **Max features** | Remove Processed Payments (Clark Kent) | 52-col rubric, Excel, results tabs, CK pipeline |

This template is **modeled on Clark Kent** because it exercises the most Command Center features in one bot.

## What to delete for simple bots

| Section | Safe to remove when |
|---------|---------------------|
| Results tabs / results_hint | No `results_ui.tabs` in manifest |
| Drawer parameters | All inputs come from CSV |
| Toggle-gated steps | Single-action bot (e.g. Remove Unprocessed Payments) |
| XLSX / rubric | CSV-only, few columns |
| Email QoL-N4 | No `email_notify.py` |
| Incomplete QoL-01b | Bot always completes all rows or fails atomically |
| Thread / low_resource | Process-based scrape bot |

## Source of truth (E: drive)

| Resource | Path |
|----------|------|
| Bot code | `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots\{Name}\` |
| Registry | `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots.json` |
| Plugin contract | `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\docs\BOT_PLUGIN_CONTRACT.md` |
| Dissection workflow | `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\docs\BOT_DISSECTION_WORKFLOW.md` |

## Related vault notes

- [[Bot Wireframes Index]] — all 16+ documented bots
- [[Code Audit Summary]] — adapter patterns, notifications matrix
- [[Projects/Command Center Hub/00 Overview|Command Center Hub]]
- [[Projects/Command Center Hub/09 Analysis Blueprint|Fleet Analysis Blueprint (Hub 09)]]
- [[Templates/Command Center UI Template/02 UI Wireframe|Hub UI template]]
- [[Templates/Command Center Hub Template/README|Hub template (QoL-N8 feedback loop)]]

## After first hub run

- [ ] Paste real counter names into 02
- [ ] Paste manifest `results_ui` column keys into 02
- [ ] Add **Code-backed details** sections with source-only facts
- [ ] Update [[Projects/Command Center Hub/07 Twilio Notify Map|Twilio map]] if new SMS format
- [ ] **QoL-N8:** Log run outcomes in [[Projects/Command Center Hub/08 Bot Run Feedback Loop|fleet feedback loop]] + bot **09 QoL** (see [[Templates/Command Center Hub Template/08 Bot Run Feedback Loop|template]])
