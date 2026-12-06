---
tags:
  - project
  - bot
  - failsafes
  - privatecompany2-collection-cron
---
# 08 Failsafes — PrivateCompany2 Collection Cron

**Source:** `payment_core.py`, `worker.py`

## Skip rules (no charge attempted)

| Status | Trigger |
|--------|---------|
| `escalation_account` | `parse_amount(amount) > escalation_limit` (default cap limited price) |
| `already_paid` | Today's **Approved Automated Payment** in Payment History |
| `already_attempted` | Today's card attempt (Profile Sale, failed txn, pending row, or page-text fallback) |

Skip path: `_finish_skip` — log, close modals, return result (worker moves to next loan).

## Double gate (duplicate charge prevention)

```mermaid
flowchart LR
  G1[Payment History gate] -->|pass| G2[Scheduled Payments gate]
  G2 -->|pass| CHARGE[Submit payment]
  G1 -->|block| SKIP[Skip — no tab charge]
  G2 -->|block| SKIP
```

Second gate reuses **cached** attempt rows from first scan — avoids re-crawling DOM on same loan page.

## Payment History scan tiers

| Tier | When | Method |
|------|------|--------|
| 1 Fast | Always first | Page text "profile sale" + `tr.pending` global |
| 1b Expand | No block, no attempts | Click today's history rows to expose nested attempts |
| 2 Deep | Still inconclusive | Panel selectors across payment-history + scheduled-payments |

`fast_dom_scan` sets implicit wait **0** for fast negative checks.

## Attempt row detection heuristics

Treats as blocking attempt when dated today AND any of:

- Row class contains `pending`
- Description/type contains **profile sale**
- **transaction failed** / **error code**
- Payment method CREDITCARD / debit card

Page-text fallback when Selenium misses AJAX-rendered nested tables.

## Charge outcome failsafes

| Outcome | Handling |
|---------|----------|
| Known decline / NSF / expired | Classified status — row recorded, worker continues |
| Timeout on modal/field | `error` — Timed out waiting for page element |
| WebDriverException | `error` — Browser error |
| Unrecognized flash | `other` |

No automatic retry of declined payments same run — operator must fix funding/card and re-run (gate may block if attempt logged today).

## Navigation retries

- Payment History navigate: **3** attempts
- Scheduled Payments activate: attempt 1 tab-click from current page; attempts 2–3 full page load `#scheduled-payments_tab`
- JS hash fallback for Foundation tabs

## Worker policy

- Per-loan exceptions → error row; browser stays open
- No mid-worker browser restart (unlike Disable Autopay)
- Queue mode: poison pill; stop → `worker_stopped`

## Operator notes

- **Same-day manual payment** — `already_paid` even if CSV amount differs
- **Failed card earlier today** — `already_attempted` blocks second cron pass
- **Escalation accounts** — large amounts never hit portal (configurable limit)
- **Flash empty on success** — rare; would classify as `other` — check portal manually

## Fleet overlays

- Command Center stop → partial processed count
- Step delay via hub pause (stop-aware when integrated)
- Dealer prompt "DEALER" dismissed after login
