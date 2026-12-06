---
tags:
  - template
  - bot
  - process
---
# 04 Process Steps — {Bot Display Name}

> **Template note:** Replace Clark Kent example below with your bot's real portal flow.  
> **Example:** [[Projects/Remove Processed Payments Bot/04 Process Steps|Clark Kent CK pipeline]]

Source: `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots\{Bot Folder}\source\{core_module}.py`

## Pipeline overview (example: Clark Kent)

```mermaid
flowchart TD
  q[Step 1 Open policy] --> gate2{Toggle or condition}
  gate2 -->|run| p2[Step 2 Portal action]
  gate2 -->|skip| gate3
  p2 --> gate3{Next toggle}
  gate3 --> p3[Step 3 …]
  p3 --> done[Write result row]
```

**Fixed order for this bot:** {Step1 → Step2 → …} — document if order differs from CK.

## Per-row lifecycle

1. **Load row** — normalize IDs, apply pre-queue skips
2. **Navigate** — open policy/loan URL or login if needed
3. **Portal steps** — numbered list below
4. **Write result** — append to worker results + live COMPLETE
5. **Next row** — shared queue or thread pool

## Numbered portal steps

### Step 1 — {Name} (always)

- URL: `{POLICY_URL template}`
- Wait: `{element id or CSS}`
- Fail if: login redirect, page error text, URL timeout

### Step 2 — `[OPTIONAL]` {Toggle-gated action}

- Gate: column `{Run_*}` — blank/Y = run, N = skip
- Action: {CRM menu / dialog / form post}
- Element IDs: `{ctl00_…}`

### Step 3 — {…}

{Continue for each step.}

## `[OPTIONAL]` Toggle-gated steps table (Clark Kent pattern)

| Col | Field | Step | Gate |
|-----|-------|------|------|
| A | QuoteId | CK-1 Open | Required |
| AW | Run_FinanceProgram | CK-2 Program | N skips |
| AX | Run_RemoveUnprocessedPayments | CK-4 Remove menu | N skips |
| AY | Run_CCUpdate | CK-3 Card on file | N skips |
| AZ | Run_SchedulePayments | CK-5 Schedule | N skips |

## Key element IDs

| Element | ID / selector |
|---------|---------------|
| {Policy tabs} | `{…}` |
| {Payments menu} | `{…}` |
| {Confirm dialog} | RadConfirm / `{…}` |

## Timing

- Element wait: **{N}s**
- AJAX settle: **{N}s**
- Hub `step_delay` → `step_delay()` / `selenium_pause` between actions

## Batch lifecycle (adapter)

0. **CSV ingest** — {dedupe, digit filter, xlsx sheet name}
1. **Archive** prior COMPLETE → `source/runs/{stamp}/prior_*`
2. **Start workers** — Manual or RAM Efficiency
3. **Supervise** — rescue wave, wind-down
4. **Finish** — publish COMPLETE, Twilio, email, auto-open

## Code-backed details

- {Progress log tags e.g. `[1/2 PrivateCompany1]` / `[2/2 PrivateCompany2]`}
- {Re-queue once on retryable worker error}
