---
tags:
  - fleet
  - catalog
  - failsafes
---
# Fleet Failsafes Catalog — canonical

> **This is the single source of truth for failsafe IDs.** Adding a failsafe means adding its ID
> here *in the same change*. Per-bot notes cite these IDs — they never invent parallel names.
>
> Per-bot adoption: [[Fleet/Coverage|Coverage matrix]] · QoL: [[Fleet/QoL Catalog]]

## Why this exists

Failsafes previously had **no ID system** while QoL did. Per-bot `08 Failsafes.md` notes drifted
into freeform prose ranging 13 → 53 items, and the same concept got two names — `Fleet overlays`
in 7 bots, `Fleet overlays (Command Center)` in 6. Nothing lined up, so bots *looked* unevenly
protected even where the code was equivalent.

**The key distinction this catalog introduces:** platform failsafes are *inherited*, not
per-bot. `FrameworkBotAdapter` supplies snapshot, archive, rescue wave, requeue and `force_stop`
to every bot that uses it — 8 of 19 today — but only 1–2 notes ever mentioned them. A bot is not
missing a failsafe just because its note is silent. Tier P vs Tier B makes that readable.

## Tier P — Platform failsafes (inherited)

Provided by `FrameworkBotAdapter` / the hub. **Do not re-document per bot** — cite the ID and
note only bot-specific deviations.

| ID | Failsafe | Source | Notes |
|----|----------|--------|-------|
| FS-P1 | Input snapshot per run | `FrameworkBotAdapter` | Also [[Fleet/QoL Catalog\|QoL-N7]] |
| FS-P2 | Archive prior COMPLETE → `source/runs/prior_*` | `FrameworkBotAdapter` | Also QoL-06 |
| FS-P3 | Rescue wave when all workers die, queue non-empty | `FrameworkBotAdapter` | 3–4 workers |
| FS-P4 | Worker cross-queue requeue | `FrameworkBotAdapter` | `retry_count < 1`; transient errors only, **not** Bad Address |
| FS-P5 | `force_stop()` after `stop()` if workers hang | `FrameworkBotAdapter` | User Stop path |
| FS-P6 | Renderer failsafe — refresh → browser restart | Hub module | Requires hub present |
| FS-P7 | Excel lock fallback → `{stem}_{timestamp}.csv` | Hub | `resolve_latest_complete_output` |
| FS-P8 | Incomplete CSV when `attempted < total_jobs` | Adapter | Also QoL-01b |

## Tier B — Bot-level failsafes

Implemented per bot. These genuinely vary and **should** be documented in each note.

### Session and navigation

| ID | Condition | Status | Action |
|----|-----------|--------|--------|
| FS-B1 | Redirect to `login.aspx` | failure | Session expired; optional single re-login retry |
| FS-B2 | Policy / loan / record not found | failure | Log page error text |
| FS-B3 | URL or page load timeout | failure | Do not proceed to portal steps |
| FS-B4 | Bad Address / Ineligible | failure | Skip row, specific message, never requeue |
| FS-B5 | Empty / missing key field (e.g. Quote ID) | error | Missing required input |

### UI resilience (PrivateCompany1 CRM patterns)

| ID | Failsafe | Notes |
|----|----------|-------|
| FS-B6 | Telerik menu fallback chain | `FindTelerikObject` → `$find` → DOM XPath → menu re-click |
| FS-B7 | RadConfirm OK not shown | Choose hard fail vs soft success ("may be nothing to remove") |
| FS-B8 | `dismiss_alerts()` before/after confirm | Plus `_wait_ajax_settle()` |
| FS-B9 | Native click where JS confirm deadlocks | e.g. New Sale sell button |

### Run control and business rules

| ID | Failsafe | Notes |
|----|----------|-------|
| FS-B10 | Status taxonomy defined (`success` / `failure` / `error` + custom) | Hub counters depend on it |
| FS-B11 | Toggle / guard matrix (`Run_*` columns, drawer flags) | Per-step hard fail vs soft skip |
| FS-B12 | Re-login retry, 1× per row | First failure mid-row only |
| FS-B13 | Domain-specific guards | CK-3 ACH/CC rule, CK-5 date shift, Auth duplicate-day skip, same-card dedupe |
| FS-B14 | `Config.txt` fallback to sibling bot folder | Before validate error |

## How to cite in a bot note

```markdown
## Failsafes

**Platform (inherited):** FS-P1–FS-P5, FS-P7 — via FrameworkBotAdapter
**Bot-level:** FS-B1, FS-B2, FS-B3, FS-B6, FS-B7, FS-B10
**Deviations:** FS-B7 → soft success; confirm OK absent means nothing to remove
```

Cite the ID, then add only what is genuinely bot-specific. That keeps every note comparable
and makes [[Fleet/Coverage|Coverage]] meaningful.

## Adoption snapshot (2026-08-19)

Measured across the 19 project folders by scanning `08 Failsafes.md`. Low Tier-P numbers reflect
**documentation**, not capability — 8 bots use `FrameworkBotAdapter` and inherit FS-P1–FS-P5.

| Mechanism | Bots documenting |
|-----------|-----------------:|
| URL / page timeout (FS-B3) | 18 |
| Session redirect to login (FS-B1) | 17 |
| Fleet overlays section | 13 |
| Status taxonomy table (FS-B10) | 9 |
| `force_stop` / User Stop (FS-P5) | 7 |
| Telerik fallback (FS-B6) | 5 |
| Record not found (FS-B2) | 5 |
| Renderer failsafe (FS-P6) | 5 |
| Archive prior COMPLETE (FS-P2) | 5 |
| `Config.txt` fallback (FS-B14) | 3 |
| Incomplete CSV (FS-P8) | 3 |
| `dismiss_alerts` (FS-B8) | 2 |
| RadConfirm (FS-B7) | 1 |
| Rescue wave (FS-P3) | 1 |
| Input snapshot (FS-P1) | 1 |
| Cross-queue requeue (FS-P4) | 1 |
| Bad Address (FS-B4) | 1 |
