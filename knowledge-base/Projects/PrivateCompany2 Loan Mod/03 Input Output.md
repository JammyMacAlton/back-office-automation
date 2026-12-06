---
tags:
  - project
  - bot
  - io
  - privatecompany2-loan-mod
---
# 03 Input Output — PrivateCompany2 Loan Mod

## Input

`Loan Id`, `Amount`

Template: `bots/PrivateCompany2 Loan Mod/input_template.csv` (or xlsx where noted)

## Output

`{input}_COMPLETE_LOANMOD.csv`

QoL-01: filename-only COMPLETE marker — CSV columns unchanged from input where applicable.

## Code-backed details

## Run audit artifacts

| Artifact | Path |
|----------|------|
| Input snapshot | `source/runs/{stamp}/input_snapshot.csv` |
| Prior COMPLETE | `source/runs/{stamp}/prior_*_COMPLETE_LOANMOD.csv` |
| Legacy results | Archives `payment_results.csv` if present |

Duplicate `Loan Id` rows in CSV are deduped before workers start (first row wins).

Constants: `DISCOUNT_AMOUNT_LIMIT` and `ESCALATION_AMOUNT_LIMIT` (cap limited prices) in `payment_core.py`.
