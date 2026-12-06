---
tags:
  - template
  - command-center
  - qol
  - feedback-loop
qol: N8
title: Bot Run Feedback Loop (template)
status: template
---
# 08 Bot Run Feedback Loop (QoL-N8) — template

> **Fleet live note (do not duplicate):** [[Projects/Command Center Hub/08 Bot Run Feedback Loop|Command Center Hub — 08 Bot Run Feedback Loop]]  
> **One hub note** holds cross-bot patterns. Per-bot projects **link here** and record bot-specific rows in [[Templates/Bot Wireframe Template/09 Quality of Life|09 Quality of Life]].

## Purpose

After every Command Center run, capture **what worked vs what broke** so Cursor (and you) fix bots by **duplicating the success path**, not guessing from error text alone.

## Where feedback goes

| Layer | Path | What to store |
|-------|------|----------------|
| **Fleet (single)** | `Projects/Command Center Hub/08 Bot Run Feedback Loop.md` | Success templates, shared error signatures, run log index, improvement queue |
| **Per-bot** | `Projects/{Bot Name}/09 Quality of Life.md` | Link to fleet note + bot-specific active issues / shipped fixes |
| **Run logs (disk)** | `bots/{Bot Name}/source/runs/YYYYMMDD_HHMMSS/` | `worker_*.log`, results CSV — source of truth |
| **Auto-append (optional)** | `python command_center/sync_run_feedback.py` | Appends latest run row to fleet **Run log index** |

## After each run (checklist)

1. Open newest `source/runs/<run_id>/` — skim `worker_*.log` + COMPLETE CSV.
2. Update fleet note: **What's working**, **What's breaking**, **Run log index**.
3. Update bot's **09 Quality of Life** if the issue is bot-specific.
4. Before code changes: read fleet note + that bot's 09 QoL.

## Success template (copy per bot when you have a gold path)

```
{canonical Completed message from a known-good QuoteId / row}
```

### Success preconditions (log signals)

- {e.g. no early PIF step}
- {e.g. step completes in N seconds}
- {e.g. full N-step message in results CSV}

---

## What's working (run `{YYYYMMDD_HHMMSS}`, {N} workers)

| QuoteId / row | Notes |
|---------------|-------|
| {id} | {why this is the template} |

---

## What's breaking (active)

| Error signature | IDs | Root cause | Fix status |
|-----------------|-----|------------|------------|
| `{grep-friendly substring}` | {ids} | {precondition diff} | Open / Shipped {date} |

---

## Improvement queue

### Next (priority)

- [ ] {re-test CSV or quote ids}
- [ ] {monitor item}

### Recently shipped

- [x] {fix} ({date}) — {one line}

---

## Run log index

| Run ID | Workers | Outcome | Notes | Log path |
|--------|---------|---------|-------|----------|
| {run_id} | {N} | {summary} | {top failure or "all OK"} | `bots/{Bot}/source/runs/{run_id}/` |

---

## Related

- [[Templates/Bot Wireframe Template/09 Quality of Life|Fleet QoL catalog (QoL-N8)]]
- [[Templates/Bot Wireframe Template/07 Checklist for Next Bot|07 Checklist — post-run section]]
- [[Bot Wireframes Index]]
