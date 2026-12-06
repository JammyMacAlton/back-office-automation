---
tags:
  - template
  - bot
  - qol
---
# 09 Quality of Life — Fleet reference + per-bot section

> **Command Center registration rule:** When adding a **source adapter**, adopt applicable QoL items in one pass.  
> **Per-bot:** Copy the "Built in this bot" table into each `Projects/<Name>/09 Quality of Life.md`.

## Fleet QoL catalog

> **Moved.** The canonical catalog now lives at [[Fleet/QoL Catalog]].
> Do not redefine IDs here — cite them. Adoption: [[Fleet/Coverage]].

## Hub telemetry (not per-bot)

| Element | Behavior |
|---------|----------|
| `#cc-ram` (header) | RAM % · CPU % · Chrome MB · driver MB — ~1s poll |
| `#dr-ram` (drawer) | Visible when job running **or** Chrome/chromedriver processes exist |
| `resolve_latest_complete_output` | Open newest sibling COMPLETE if Excel locked primary file |

See [[Projects/Command Center Hub/02 UI Wireframe|Hub UI Wireframe]].

## Packaged EXE bots

Vendor `.exe` with no hub adapter: exempt from RAM/Twilio/email wiring (standalone UI only).

---

## Built in this bot (copy to project note)

| ID | Built? | Notes |
|----|:------:|-------|
| QoL-01 | ☐ | suffix: `_COMPLETE_{TAG}.csv` |
| QoL-01b | ☐ | Incomplete on partial batch |
| QoL-02 | ☐ | |
| QoL-03 | ☐ | default step delay: {N}s |
| QoL-04 | ☐ | |
| QoL-05 | ☐ | counters: {list} |
| QoL-06 | ☐ | archive names: {list} |
| QoL-N1 | ☐ | SMS title: `{…}` |
| QoL-N2 | ☐ | |
| QoL-N3 | ☐ | adapter wired? yes/no |
| QoL-N4 | ☐ | `[email] enabled` |
| QoL-N5 | ☐ | tabs: {list or none} |
| QoL-N6 | ☐ | auto-open: yes/no |
| QoL-N7 | ☐ | |
| QoL-N8 | ☐ | link fleet [[Projects/Command Center Hub/08 Bot Run Feedback Loop\|08 Feedback Loop]]; bot-specific rows below |

## Bot run feedback (QoL-N8)

**Fleet note:** [[Projects/Command Center Hub/08 Bot Run Feedback Loop|08 Bot Run Feedback Loop]]

After each run, add bot-specific issues here (fleet note holds shared patterns):

| Status | Issue | QuoteIds / rows | Notes |
|--------|-------|-----------------|-------|
| ☐ | {error signature} | {ids} | {precondition vs success template} |

## Not yet wired (document drift)

| Item | Manifest says | Adapter actually |
|------|---------------|------------------|
| {e.g. RAM Efficiency} | yes | Manual only |

## Reference bots

| QoL depth | Bot |
|-----------|-----|
| Full | [[Projects/Remove Processed Payments Bot/09 Quality of Life\|Clark Kent]] — tabs, email, XLSX |
| Email + dollars | [[Projects/Apply to PrivateCompany1/09 Quality of Life\|Apply to PrivateCompany1]] |
