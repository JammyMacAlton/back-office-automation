---
tags:
  - fleet
  - catalog
  - audit
---
# Fleet Audit — code-grounded

> Generated 2026-08-20 by `_internal/dev/audit_fleet.py` from each bot's
> `bot_manifest.json` and adapter source. **Regenerate after every change.**

> Not the same as [[Fleet/Coverage]], which reflects what the *notes* say.
> A gap here is a real missing capability; a gap only in Coverage is a writing gap.

> Definitions: [[Fleet/QoL Catalog]] · [[Fleet/Failsafes Catalog]] · Work queue: [[Fleet/Backlog]]

## QoL (from manifest + adapter code)

| Bot | ver | 01 | 05 | N1 | N3 | N4 | N5 | N7 | N8 | # |
|---|---|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|--:|
| Apply to PrivateCompany1 | 2.0.0 | x | x | x | x | x | x | x | . | 7 |
| Auth Cron | 1.1.1 | x | x | x | x | x | x | x | x | 8 |
| CRMPC2 Payment Source Match | 1.1.1 | x | x | x | x | . | x | x | . | 6 |
| PrivateCompany1 Apply Loan ID | 1.1.0 | x | x | x | x | x | x | x | . | 7 |
| PrivateCompany1 Apply Pay Source_ | 1.1.1 | x | x | x | x | . | x | x | . | 6 |
| PrivateCompany1 Bring Inhouse | 2.0.1 | x | x | x | x | x | x | x | . | 7 |
| PrivateCompany1 Cancellation Cron | 2.0.1 | x | x | x | x | x | x | x | . | 7 |
| PrivateCompany1 New Sale Conversions | 1.1.0 | x | x | x | x | x | x | x | . | 7 |
| PrivateCompany2 Collection Cron | 2.0.5 | x | x | x | x | x | x | x | x | 8 |
| PrivateCompany2 Disable Autopay | 1.1.0 | x | x | x | x | x | x | x | . | 7 |
| PrivateCompany2 Loan Mod | 1.1.0 | x | x | x | x | x | x | x | x | 8 |
| PrivateCompany2 Upload Bot New | 1.1.2 | x | x | x | x | x | x | x | . | 7 |
| NEW CONVERSION BOT | 8.10.22 | x | x | x | x | . | x | . | . | 5 |
| Remove Processed Payments Bot | 1.1.1 | x | x | x | x | x | x | x | . | 7 |
| Remove Unprocessed Payments | 1.0.0 | x | x | x | x | x | x | x | . | 7 |
| PrivateCompany3 Policy Conversion | 1.2.4 | x | x | x | x | x | x | x | . | 7 |

## Platform failsafes (inherited via `FrameworkBotAdapter`)

All five arrive together — a bot either uses the framework or it does not.

| Bot | P1 | P2 | P3 | P4 | P5 | inherits |
|---|:-:|:-:|:-:|:-:|:-:|:-:|
| Apply to PrivateCompany1 | x | x | x | x | x | yes |
| Auth Cron | x | x | x | x | x | yes |
| CRMPC2 Payment Source Match | x | x | x | x | x | yes |
| PrivateCompany1 Apply Loan ID | x | x | x | x | x | yes |
| PrivateCompany1 Apply Pay Source_ | x | x | x | x | x | yes |
| PrivateCompany1 Bring Inhouse | x | x | x | x | x | yes |
| PrivateCompany1 Cancellation Cron | x | x | x | x | x | yes |
| PrivateCompany1 New Sale Conversions | x | x | x | x | x | yes |
| PrivateCompany2 Collection Cron | x | x | x | x | x | yes |
| PrivateCompany2 Disable Autopay | x | x | x | x | x | yes |
| PrivateCompany2 Loan Mod | x | x | x | x | x | yes |
| PrivateCompany2 Upload Bot New | x | x | x | x | x | yes |
| NEW CONVERSION BOT | . | . | x | . | x | **no** |
| Remove Processed Payments Bot | x | x | x | x | x | yes |
| Remove Unprocessed Payments | x | x | x | x | x | yes |
| PrivateCompany3 Policy Conversion | x | x | x | x | x | yes |

## Gaps

Scoped IDs are excluded — their absence is by design, not a gap.

| Signal | Have | Missing |
|---|--:|---|
| QoL-01 | 18/18 | — |
| QoL-05 | 18/18 | — |
| QoL-N1 | 18/18 | — |
| QoL-N3 | 18/18 | — |
| QoL-N5 | 18/18 | — |
| QoL-N7 | 17/18 | NEW CONVERSION BOT |
| QoL-N8 | 3/18 | _scoped: payment bots only (PAYMENT_BOTS_WITH_FEEDBACK) — not a gap_ |
| FS-P1–P5 | 17/18 | NEW CONVERSION BOT |
| Wind-down | 18/18 | — |

## Worker wind-down (Twilio + Chrome cleanup on finish)

A bot is covered if it uses `supervise_with_winddown`, `FrameworkBotAdapter`, or `emit_chrome_cleanup`.

| Bot | wind-down |
|---|:-:|
| Apply to PrivateCompany1 | yes |
| Auth Cron | yes |
| CRMPC2 Payment Source Match | yes |
| PrivateCompany1 Apply Loan ID | yes |
| PrivateCompany1 Apply Pay Source_ | yes |
| PrivateCompany1 Bring Inhouse | yes |
| PrivateCompany1 Cancellation Cron | yes |
| PrivateCompany1 New Sale Conversions | yes |
| PrivateCompany2 Collection Cron | yes |
| PrivateCompany2 Disable Autopay | yes |
| PrivateCompany2 Loan Mod | yes |
| PrivateCompany2 Upload Bot New | yes |
| NEW CONVERSION BOT | yes |
| Remove Processed Payments Bot | yes |
| Remove Unprocessed Payments | yes |
| PrivateCompany3 Policy Conversion | yes |

## Not hub-registered

No `bot_manifest.json` — excluded from all counts above.

- `PC2 Payment Apply Bot`

