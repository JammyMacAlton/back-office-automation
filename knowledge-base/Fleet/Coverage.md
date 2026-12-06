---
tags:
  - fleet
  - catalog
  - coverage
---
# Fleet Coverage Matrix

> Generated 2026-08-19 by scanning each `Projects/<Bot>/09 Quality of Life.md` and
> `08 Failsafes.md`. **Reflects what each note documents, not what the code does** —
> a gap here may mean undocumented rather than unimplemented. Regenerate after edits.

> Definitions: [[Fleet/QoL Catalog]] · [[Fleet/Failsafes Catalog]]

## QoL adoption

| Bot                           | 01  | 01b | 01c | 02  | 03  | 04  | 05  | 06  | N1  | N2  | N3  | N4  | N5  | N6  | N7  | N8  | N9  | N10 |   # |
| ----------------------------- | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | --: |
| Apply to PrivateCompany1               |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  .  |  .  |  .  |  .  |  .  | 7 |
| Auth Cron                     |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  x  |  x  |  x  |  x  |  .  |  .  |  .  |  x  |  x  |  .  | 10 |
| CRMPC2 Payment Source Match    |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  .  |  .  |  .  |  .  |  .  | 7 |
| Command Center Hub            |  .  |  .  |  .  |  .  |  .  |  .  |  .  |  .  |  .  |  .  |  .  |  .  |  .  |  .  |  .  |  .  |  .  |  .  | 0 |
| PrivateCompany1 Apply Loan ID          |  x  |  .  |  .  |  x  |  x  |  .  |  .  |  .  |  x  |  x  |  x  |  x  |  x  |  x  |  .  |  .  |  .  |  .  | 9 |
| PrivateCompany1 Apply Pay Source_      |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  .  |  .  |  .  |  .  |  .  | 7 |
| PrivateCompany1 Bring Inhouse          |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  x  |  x  |  x  |  x  |  .  |  .  |  .  |  .  |  .  |  .  | 8 |
| PrivateCompany1 Cancellation Cron      |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  x  |  x  |  x  |  x  |  .  |  .  |  .  |  .  |  .  |  .  | 8 |
| PrivateCompany1 New Sale Conversions   |  x  |  .  |  .  |  x  |  x  |  x  |  x  |  .  |  x  |  x  |  x  |  .  |  .  |  .  |  .  |  .  |  .  |  .  | 8 |
| PrivateCompany2 Collection Cron         |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  .  |  .  |  x  |  x  |  .  | 9 |
| PrivateCompany2 Disable Autopay         |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  .  |  .  |  .  |  .  |  .  | 7 |
| PrivateCompany2 Loan Mod                |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  .  |  .  |  x  |  x  |  .  | 9 |
| PrivateCompany2 Upload Bot New          |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  x  |  x  |  x  |  x  |  .  |  .  |  .  |  .  |  .  |  .  | 8 |
| NEW CONVERSION BOT            |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  .  |  .  |  .  |  .  |  x  |   8 |
| Remove Processed Payments Bot |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  x  |  x  |  x  |  .  |  .  |  .  |  .  |  .  |  .  |  .  | 7 |
| Remove Unprocessed Payments   |  x  |  .  |  .  |  .  |  x  |  .  |  x  |  x  |  x  |  x  |  x  |  x  |  .  |  .  |  .  |  .  |  .  |  .  | 8 |
| PrivateCompany3 Policy Conversion       |  x  |  x  |  .  |  x  |  x  |  x  |  x  |  .  |  x  |  x  |  x  |  x  |  x  |  x  |  x  |  x  |  .  |  .  | 14 |

## Failsafes documented

Tier P = inherited from `FrameworkBotAdapter`; a blank P column often means
*not written down*, not *not present*.

| Bot | B1 | B2 | B3 | B4 | B6 | B7 | B8 | B10 | B14 | P1 | P2 | P3 | P4 | P5 | P6 | P8 | # |
|---|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|:-:|--:|
| Apply to PrivateCompany1 | x | . | x | . | . | . | . | x | . | . | . | . | . | . | x | . | 4 |
| Auth Cron | x | . | x | . | x | . | . | . | . | . | x | . | . | . | x | . | 5 |
| CRMPC2 Payment Source Match | x | . | x | . | . | . | . | . | . | . | . | . | . | . | x | . | 3 |
| Command Center Hub | . | . | . | . | . | . | . | . | . | . | . | . | . | . | . | . | 0 |
| PrivateCompany1 Apply Loan ID | x | . | x | . | . | . | . | . | x | . | . | . | . | . | x | . | 4 |
| PrivateCompany1 Apply Pay Source_ | x | . | x | x | . | . | . | x | . | . | . | . | x | . | x | . | 6 |
| PrivateCompany1 Bring Inhouse | x | x | x | . | . | . | . | . | . | . | . | . | . | x | x | . | 5 |
| PrivateCompany1 Cancellation Cron | x | x | x | . | . | . | . | . | . | . | . | . | . | x | x | . | 5 |
| PrivateCompany1 New Sale Conversions | x | x | x | . | x | . | x | x | . | . | x | . | . | x | x | . | 9 |
| PrivateCompany2 Collection Cron | x | . | x | . | . | . | . | x | . | . | . | . | . | . | . | . | 3 |
| PrivateCompany2 Disable Autopay | x | . | x | . | . | . | . | x | . | . | . | . | . | . | . | . | 3 |
| PrivateCompany2 Loan Mod | . | . | x | . | . | . | . | x | . | . | . | . | . | . | . | . | 2 |
| PrivateCompany2 Upload Bot New | x | . | x | . | . | . | . | . | . | . | . | . | . | . | x | x | 4 |
| NEW CONVERSION BOT | x | . | x | . | . | . | . | x | . | . | . | . | . | . | . | x | 4 |
| Remove Processed Payments Bot | x | x | x | . | x | . | . | . | . | . | x | . | . | x | x | . | 7 |
| Remove Unprocessed Payments | x | x | x | . | x | x | x | x | x | x | x | x | . | x | x | . | 13 |
| PrivateCompany3 Policy Conversion | x | . | x | . | x | . | . | . | . | . | x | . | . | x | x | x | 7 |

## Biggest documentation gaps

| Bot | QoL cited | FS documented | Total |
|---|--:|--:|--:|
| Command Center Hub | 0 | 0 | 0 |
| CRMPC2 Payment Source Match | 7 | 3 | 10 |
| PrivateCompany2 Disable Autopay | 7 | 3 | 10 |
| Apply to PrivateCompany1 | 7 | 4 | 11 |
| PrivateCompany2 Loan Mod | 9 | 2 | 11 |
