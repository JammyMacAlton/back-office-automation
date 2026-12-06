---
tags:
  - project
  - bot
  - overview
  - new-conversion-bot
---
# 00 Overview — NEW CONVERSION BOT

> Command Center id: `new-conversion-bot` · Category: **PrivateCompany2 Tasks**  
> Code: `OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots\NEW CONVERSION BOT\`

## Summary

PrivateCompany2 Combined Conversion **8.10.24** — creates Auto, Home, or Mixed warranty quotes from CSV. Hub runs via `source/hub_run.py` (no Tk GUI). Standalone EXE still exists for solo use.

| Field   | Value                                                                                                                  |
| ------- | ---------------------------------------------------------------------------------------------------------------------- |
| Systems | PrivateCompany2 portal (Chrome required on host)                                                                                 |
| Workers | **Threads** (not Process farm): default **2**, max **12**; Manual or **RAM Efficiency** via `thread_ram_supervisor.py` |
| Input   | Auto / Home / Mixed CSV — see `Samples/` and [[03 Input Output]]                                                     |
| Output  | `{input}_Complete.csv` or `{input}_Incomplete.csv`; `{input}_Fixes.xlsx` when FAIL rows |
| Config  | `source/config.txt` — `[CREDENTIALS] email` / `password`; optional `[BROWSER] chromium_path`                         |

## Modes

| Mode | Detected by |
|------|-------------|
| Auto | VIN, Mileage, Unit Type, vehicle columns |
| Home | Year of Construction, Square Footage, Bedrooms, … |
| Mixed | `Policy Type` column = Auto \| Home |

## Navigation

- [[Bot Wireframes Index]]
- [[04 Process Steps]] · [[05 Multi-Worker]] · [[08 Failsafes]] · [[09 Quality of Life]] · [[10 Analysis|Analysis]]

## Code-backed details

| Version | **8.10.24** (manifest) |
| Workers | Threads (not Process); default **2**, max 12 |
| Hub flags | `low_resource` — lighter Chrome flags (also auto-on in standalone when RAM Efficiency selected) |
| Hub notifications | Twilio SMS only (`send_sms`); **no hub email** (standalone `[email]` unused by hub_run) |
| Counters | Total, Attempted, Remaining, Success, Failed, **VIN Exists**, Workers |

## Canonical install (Desktop → sync elsewhere)

> **Source of truth:** `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\`  
> Bot folder: `bots\NEW CONVERSION BOT\` · Registry: `bots.json` at hub root  
> **Workflow:** edit on Desktop first; then publish/sync to `E:\`, `dist\Command Center\`, Data Shared Drive, etc.
