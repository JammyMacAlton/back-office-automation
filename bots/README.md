# Bots (curated)

Each bot is a Command Center plugin: `bot_manifest.json` + `adapter.py` + `source/`.

| Folder | Bot |
|---|---|
| `auth-cron/` | CRM payment authorizations (Auth Inhouse and Auth Cron chain steps) |
| `privatecompany2-collection-cron/` | PrivateCompany2 collection charges |
| `privatecompany2-loan-mod/` | PrivateCompany2 loan-mod and mail-in postings |
| `clark-kent/` | Policy analysis and cleanup (hub folder: Remove Processed Payments Bot) |
| `ncb-conversions/` | New contract creation on PrivateCompany2 (hub folder: NEW CONVERSION BOT) |
| `_shared/` | Helpers shared by several bots |
| `_template/` | Starting point for a new bot |

Other bots in the fleet are not included. Smoke scripts, test files and run folders were left out because they are
built on real records.
