---
tags:
  - template
  - bot
  - analysis
---
# 10 Analysis — {Bot Display Name}

> **Analysis role:** What this bot can gather day-to-day, how to read its COMPLETE/Excel outputs, and what Twilio/email report on finish.  
> **Fleet map:** [[Projects/Command Center Hub/09 Analysis Blueprint|Hub 09 Analysis Blueprint]]  
> **Raw I/O:** [[03 Input Output]]

## A. Data this bot can collect (day-to-day)

### Systems touched

{PrivateCompany1 CRM / PrivateCompany2 / both}

### Input keys (from CSV/XLSX)

{List required and optional input columns — link to [[03 Input Output]] for aliases.}

### Runtime harvest (what Selenium already sees)

{Fields read from the portal during a run but not always written to COMPLETE.}

### Worker sidecar (`source/runs/`)

| Artifact | Columns / purpose |
|----------|-------------------|
| `{path}` | {columns} |

### Related bots (same data domain)

- [[Projects/{Sibling Bot}/10 Analysis|{Sibling Bot}]] — {shared key}

---

## B. Output analysis (Excel / COMPLETE CSV)

> Most bots write `{input}_COMPLETE_{TAG}.csv` beside the input file. Open in Excel for pivot tables.

### Primary output

| File | When |
|------|------|
| `{filename}` | {condition} |

### Key columns

| Column | Analysis use |
|--------|----------------|
| {col} | {how to pivot / filter} |

### Status values

| status | Meaning | Count as |
|--------|---------|----------|
| {status} | {meaning} | success / failure / skip |

### Excel input (if applicable)

{Only Clark Kent, PrivateCompany3, Apply Pay Source — describe Input sheet, Rules sheet, date serials.}

### How to analyze this sheet

- {Pivot suggestion 1}
- {Pivot suggestion 2}

---

## C. Twilio (and email) outputs

> **Run-level only** — one SMS per finished job, not per row. Toggle: drawer **`send_sms`** (default on). Job flag `send_sms: false` skips.

### SMS

**Title:** `{Bot Name} Run Complete`

**Body pattern:**

```
{paste example or stat keys}
```

**Stats keys:** {list from summarize_results}

### Email (QoL-N4)

{Subject, attachment name, or "No email module."}

---

## D. Maximize collection (recommendations only)

Fields already visible during the run but **not** in COMPLETE today:

| Field | Where seen | Suggested use |
|-------|------------|---------------|
| {field} | {worker / page} | Add to COMPLETE or SMS |

---

## Links

- [[00 Overview]] · [[03 Input Output]] · [[09 Quality of Life]]
- [[Projects/Command Center Hub/07 Twilio Notify Map|Twilio map]] · [[Projects/Command Center Hub/09 Analysis Blueprint|Fleet analysis map]]
