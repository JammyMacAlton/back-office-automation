---
tags:
  - project
  - command-center
  - twilio
---
# 07 Twilio Notify Map

Per-bot finish SMS when `[twilio] notify_phones` configured and drawer **send_sms** is on.

Job field: `send_sms: false` skips hub finish SMS for that run only.

Most bots: `Config.txt` [twilio] + `.env` SID/token/from.

**Fleet analysis:** [[09 Analysis Blueprint]] — Twilio catalog + per-bot section C in each `10 Analysis`.
