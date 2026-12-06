---
tags:
  - project
  - bot
  - files
  - auth-cron
---
# 06 File Map — Auth Cron

```
bots/Auth Cron/
├── adapter.py              # Custom BotAdapter
├── README.md               # Grid routing table
└── source/
    ├── auth_core.py        # authorize_payment, grid scan
    ├── auth_bot.py         # CLI fallback
    ├── app.py              # Standalone desktop UI (not hub)
    ├── worker.py
    ├── test_auth_duplicates.py
    ├── twilio_notify.py
    └── email_notify.py
```

Hub registry: `bots.json` → id `auth-cron`

## Code-backed details

```
bots/Auth Cron/
├── adapter.py              # Custom BotAdapter
├── README.md               # Grid routing table
└── source/
    ├── auth_core.py        # authorize_payment, grid scan
    ├── auth_bot.py         # CLI fallback
    ├── app.py              # Standalone desktop UI (not hub)
    ├── worker.py
    ├── test_auth_duplicates.py
    ├── twilio_notify.py
    └── email_notify.py
```
