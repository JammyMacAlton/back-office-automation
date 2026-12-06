---
tags:
  - fleet
  - backlog
---
# Fleet Backlog — what's left

> Work queue for closing gaps in [[Fleet/Audit]] (code-grounded).
> **Rule: one bot per save point.** If something breaks, that one bot can be undone alone.
>
> Refresh the audit after any change: `python "_internal/dev/audit_fleet.py"`

## Status — 2026-08-20

Everything is done except **one bot**.

| Safety feature | Coverage |
|---|---|
| Rescue wave (FS-P3) · force_stop (FS-P5) · wind-down | 18/18 |
| Input snapshot (FS-P1) · archive prior output (FS-P2) · requeue (FS-P4) | 17/18 |
| Results table (QoL-N5) · COMPLETE file · counters · Twilio · RAM | 18/18 |

**The only bot behind: `NEW CONVERSION BOT`** — missing FS-P1, FS-P2, FS-P4, QoL-N7.
It has no `runs_dir` concept at all, so it is built differently from the other 17 and
needs its own investigation rather than the standard fix.

## Done

**Results tables (QoL-N5) — 2026-08-19.** CRMPC2 Payment Source Match, PrivateCompany1 Apply Pay

**Queue supervision + wind-down — Cursor, 2026-08-19/20.** Save point `f0c3567`. Gave 9
non-framework bots rescue-wave and requeue *without* a framework rewrite, which is what
made the planned 10-bot migration unnecessary.

**Input snapshot (FS-P1) — 2026-08-20.** Shared helper in `command_center/csv_write.py`
(`7485b85`), then wired into 8 bots, one save point each: `66370a5`, `89a2b08`, `3b98760`,
`26fce1d`, `52b9196`, `c98f2de`, `123a4c3`.

## Cancelled — and why

**The 10-bot FrameworkBotAdapter rewrite.** Originally the plan: migrate 10 bots to shared
framework code to gain 5 failsafes. Cancelled after per-bot verification showed 4 of those
5 had already arrived via `queue_supervision.py`. Only input snapshot was genuinely
missing, and that was added directly — no rewriting of payment-handling code required.

**Email (QoL-N4) as its own wave.** Dropped at the user's direction. Still shows 4/18
missing in the audit; left as a known, deliberate gap rather than work.

## Two audit bugs worth remembering

Both inflated the gap list by testing a *proxy* instead of the actual thing:

1. **QoL-05** was scored off manifest `counter_order`, but the hub only uses that for
   display ordering — counters really come from the adapter. Falsely showed 15/18; truly 18/18.
2. **FS-P1–P5** were scored as a bundle off "does it use FrameworkBotAdapter". Once
   `queue_supervision.py` made rescue/requeue standalone, that under-credited 9 bots by 4
   failsafes each — and made a risky 10-bot rewrite look necessary.

Check the mechanism, not a stand-in for it.

## Still open

- `NEW CONVERSION BOT` — the one real remaining gap
- `PC2 Payment Apply Bot` — no manifest or adapter; decide dead / standalone / register
- `present-ui/src/data/fleetQol.ts` — 4 hardcoded QoL items, a third source of truth
- Retro-fit `FS-*` IDs into per-bot `08 Failsafes.md` so [[Fleet/Coverage]] becomes
  ID-accurate instead of keyword-inferred
- Verify the three QoL-N5 results tables actually render in Command Center (never checked)
