# Fleet phased rollout — reference

Living roadmap for **remote fleet monitoring** (now) and **multi-PC CSV orchestration** (later). Implement **one phase at a time**. Do not skip ahead without passing that phase's success check.

Related code/docs:

| Piece | Path |
|-------|------|
| Fleet telemetry (Layer 2, shipped) | `command_center/fleet_telemetry.py` |
| Fleet heartbeats (Layer 1) | `command_center/publish_sync.py` → `Fleet/<hostname>.json` |
| Hub Computers UI | `command_center/ui/index.html` |
| CLI monitor | `_internal/dev/watch_fleet.py` |
| Architecture constraints | `CLAUDE.md` (no web server in CC) |
| Future AI control (defer) | `docs/FUTURE_AI_CONTROL.md` |

**Golden rule:** Bot source under `bots/` stays untouched until **Phase 5 (manual shards)** / **Phase 6 (auto-assign)**. Phases 0–4 touch only `command_center/`, `_internal/dev/`, and shared `Fleet/` files on disk.

**Control rule:** Remote **start/stop** is **hub admin only** (your machine). Coworker PCs never accept control requests from each other.

---

## Remote access and control (hub admin only)

You asked for full **access and control when needed** — not just heartbeats. This maps to shared-folder **Fleet RPC** (no web server), with strict auth and phased rollout.

### Control matrix (what you want → how we ship it)

| Capability | When you need it | Mechanism | Phase |
|------------|------------------|-----------|-------|
| **View** rows, errors, workers, logs | Supervise live runs | Fleet telemetry (push) | 0–1 |
| **Stop** active bot on a coworker PC | Stuck run, bad CSV, end of day | RPC `stop_run` → local `job_manager.stop()` | **4C** |
| **Start** bot on coworker PC | Offload work, rerun fixes remotely | RPC `start_job` `{bot_id, csv_path, workers}` | **4C** |
| **Kill CC** on one PC | Force close their Command Center | RPC `close_cc` or per-host `shutdown.flag` | **4C** |
| **Fleet shard** assign + multi-PC | Max workers across machines | RPC `start_shard_job` + `Fleet/Jobs/` | 5–6 |

**Who can invoke:** Hub admin only (`is_hub_admin` + optional `command_center/fleet_rpc_secret.txt`, gitignored). Requests include `requested_by` hostname; remote CC rejects if secret mismatch or caller not in hub allowlist.

**What remote CC never does without explicit RPC + guards:** force-stop without wind-down, start second job while one is running, start bots outside an allowlist.

### Why heartbeats alone failed (Aug 28 — PRIV-PC3)

- Counters frozen at 37 attempted / 7 failed — could not tell if run stopped or sync stalled
- No way to **request** a fresh snapshot or **stop** from hub

Phases 0–3 fix visibility; **Phase 4C** fixes control.

### OneDrive conflict files (Aug 29 — phantom PCs)

When two machines write the same `Fleet/<hostname>.json`, OneDrive leaves copies named like
`OPS-PC-HUB-PC.json`. `publish_sync._is_fleet_conflict_filename()` **skips them on
read** — but they are still being *created* (fresh ones observed Sep 1, plus a telemetry-side
`Telemetry/<host>/state-<other-host>.json`). Filtering is a read-side guard, not a fix. Delete
leftovers manually, and never design a new shared file that two machines write to the same
path — see the Phase 2 layout note.

---

## Phase checklist

| Phase | Status | Rebuild? | One-line goal |
|-------|--------|----------|----------------|
| 0 — Deploy | ☑ | — | Publish; coworkers emit telemetry |
| 1 — Validate | ☑ | — | Confirm monitoring (view) on a real coworker run |
| 4 — Manual shards | ☑ | no | `fleet_shard.py` split/collect/merge; humans run shards in CC |
| 2 — RPC read-only | ☐ | **yes** | Shared-folder request/response (no job control) |
| 3 — RPC UI | ☐ | **yes** | Hub "Request snapshot" + CLI `--request` |
| **4C — RPC control** | ☐ | **yes** | **Hub-only:** `stop_run`, `start_job`, `close_cc` on one PC |
| 5 — Auto-assign | ☐ | **yes** | `start_shard_job` RPC; NC pilot only |
| 6 — Full orchestration | ☐ | **yes** | Hub wizard; more bots one at a time |

Update checkboxes as you complete each phase.

**Phase 4 was pulled ahead of 2/3/4C deliberately.** It is the only phase that delivers the
multi-PC throughput win, and the only one needing no exe rebuild. Ordering note below.

### The rebuild cost — read before scheduling any RPC phase

`dist/Command Center/_internal/` contains **no loose `command_center/` package**; every module
is sealed in the PyInstaller PYZ. So:

| Changed | Reaches PCs by |
|---|---|
| `bots/…`, `command_center/ui/index.html` | publish sync — no rebuild |
| `_internal/dev/*.py` (hub-side scripts) | nothing to deploy; hub-only |
| **anything in `command_center/*.py`, incl. a new `fleet_rpc.py`** | **rebuild exe + republish + every coworker closes and reopens CC** |

Phases 2, 3 and 4C are one capability split across three phases. Shipping them separately means
**three fleet-wide disruptions** for it. Land them as **one rebuild**.

---

## How sync works (no live API today)

Command Center has **no HTTP server**. Remote PCs **write JSON files**; OneDrive (or SMB) copies them to the Data Shared Drive and your hub `dist/Command Center/Fleet/`. Your hub **reads** those files.

| Layer | Path | Updates | What you get |
|-------|------|---------|--------------|
| Heartbeat | `Fleet/PRIV-PC3.json` | Every 15s | Success / Failed / Remaining counters |
| Telemetry | `Fleet/Telemetry/<hostname>/state.json` | Each bot event | Rows, workers, logs |
| RPC (Phase 2+) | `Fleet/Requests/` + `Fleet/Responses/` | On demand | Control actions (**not** a fresher snapshot — see below) |

Typical OneDrive lag: **15 seconds to a few minutes**. Same LAN does not help unless the folder is a direct UNC share or you add LAN HTTP (deferred).

**RPC cannot be fresher than telemetry.** A request *and* its response ride the same OneDrive
folder as the telemetry push, so a "refresh" round trip is structurally **slower** than simply
waiting for the next one-way push. It helps only when the remote has stopped writing — and a
remote that stopped writing will not answer the RPC either. Build Phases 2–3 as the **control
bus** that 4C and 5 require, and judge them on that, not on latency.

---

## Phase 0 — Deploy what you already built

**Ops only. No new code. — DONE (v0.3.76 published 2026-09-08, 4 hosts reporting).**

Repeat this whenever you publish.

### Do

- Wait for active coworker runs to finish; coworkers **close** Command Center
- Run `PUBLISH TO SHARED DRIVE.bat` from hub
- Wait for OneDrive green checkmark on shared folder
- Coworkers reopen via shared `RUN COMMAND CENTER.bat`

### Do not

- Publish while a coworker has CC open
- Rebuild unless `app.py` changed again

### Success check

- `Data Shared Drive/.../dist/Command Center/Fleet/Telemetry/<hostname>/state.json` appears during a run
- Hub **Computers** panel: click PC → see row detail

### Risk

None to bot logic.

---

## Phase 1 — Validate read-only monitoring — **DONE**

**No RPC yet.** Telemetry trees (`rows.jsonl`, `logs.jsonl`, `workers.json`, per-run
`manifest.json`) are present for real coworker runs.

### Do

- Use **Computers** view during a real NEW CONVERSION BOT run on a coworker PC
- Run: `python "_internal/dev/watch_fleet.py" --host PRIV-PC3 --live`
- Note whether OneDrive lag is acceptable for your workflow

### Do not

- Build `fleet_rpc.py` yet
- Change anything under `bots/`

### Success check

You can answer: *how many ok/fail, what's remaining, last few quote IDs* — without calling the coworker.

### Risk

None (read-only).

---

## Phase 2 — Fleet RPC, read-only actions

**New module:** `command_center/fleet_rpc.py`  
**Touch:** `command_center/` only (plus `app.py` heartbeat hook).

### Shared folder layout

```
Fleet/
  Requests/<hostname>/<request_id>.json     ← one file per request, never rewritten
  Responses/<hostname>/<request_id>.json
  Jobs/<job_id>/                    ← Phase 4 (shipped)
    manifest.json
    shards/<hostname>.csv
    results/<hostname>_Complete.csv
```

**Do not use a single mutable `inbox.json`.** An earlier draft of this doc specified one; two
machines writing one path is exactly what OneDrive cannot do, and the evidence is already in
the Fleet folder — conflict renames like `OPS-PC-HUB-PC{,-2,-3}.json` and
`Telemetry/PC-02/state-OPS-PC.json`. Requests must be **immutable, one file each**;
the remote deletes or moves a request only after writing its response.

**Reuse the multi-root fan-out.** `fleet_telemetry.telemetry_write_dirs()` /
`telemetry_read_roots()` already write to every Fleet root and merge newest-wins. An RPC that
writes to one root while the remote polls another is a silent no-op — there is more than one
live `Fleet/` folder.

### Request example

```json
{
  "id": "20260828_174500_abc12",
  "action": "get_run_detail",
  "params": { "row_limit": 100, "include_logs": true },
  "requested_by": "HUB-PC",
  "requested_at": "2026-08-28T17:45:00-05:00"
}
```

### Allowed actions (Phase 2 only)

| Action | Response |
|--------|----------|
| `ping` | `{ ok, cc_version, hostname }` |
| `get_run_detail` | `job_manager.status()`, workers, last N rows |
| `get_memory_stats` | RAM + Chrome/chromedriver counts |

### Remote loop

In `app.py` `_heartbeat`: read inbox → handle fast → write response → never call `adapter.start()`.

Optional: `command_center/fleet_rpc_secret.txt` (gitignored) on hub + coworkers.

### Do not

- Implement `start_shard_job` or any start/stop actions yet
- Modify bot adapters

### Success check

Hub request → coworker response within ~1–2 OneDrive cycles → fresher than stale `state.json`.

### Risk

Low — no job control in this phase.

---

## Phase 3 — Hub UI + scripts for RPC

### Do

- `app.request_fleet_info(hostname, action, params)` in pywebview API
- Computers panel: **Request snapshot** button
- `watch_fleet.py --request ping`
- Run `id_check.py` before any UI promote; rebuild exe if `app.py` changed

### Success check

Click coworker PC → Request snapshot → panel shows response.

### Risk

Low.

---

## Phase 4C — Remote control (hub admin only)

**Prerequisite:** Phases 2–3 working (RPC inbox/outbox + hub auth).  
**Touch:** `command_center/fleet_rpc.py`, `app.py`, Computers panel control buttons. Rebuild exe + publish.

### RPC actions (write — hub admin only)

| Action | Params | Remote behavior |
|--------|--------|-----------------|
| `stop_run` | `{}` | `job_manager.stop()` if a job is running; Chrome wind-down |
| `start_job` | `bot_id`, `csv_path`, `workers`, optional `worker_mode` | Validate CSV exists; refuse if already running; `job_manager.start()` |
| `close_cc` | `{}` | Write local `shutdown.flag` or `window.destroy()` after stop |

### Hub UI (Computers panel — selected PC)

- **Request snapshot** (Phase 3)
- **Stop bot** — confirms dialog; sends `stop_run`
- **Start bot…** — pick bot + CSV on shared drive + workers; sends `start_job`
- **Close Command Center** — sends `close_cc` (single PC; fleet-wide kill stays separate admin button)

### Guards (required)

- Hub-only: reject RPC unless `is_hub_admin(requester)` + shared secret match
- Refuse `start_job` if `job_manager.is_running()` on target PC
- Bot allowlist file (start with `new-conversion-bot` only; expand per phase)
- `csv_path` must be under shared dist or approved paths — no arbitrary paths
- Log every control RPC to `Fleet/Telemetry/<host>/control_log.jsonl`

### Success check


### Risk

Medium — mitigated by hub-only auth, confirm dialogs, and allowlist. **Do not ship until Phase 2–3 are stable.**

---

## Phase 4 — Manual multi-PC CSV (scripts only) — **SHIPPED**

**Script:** `_internal/dev/fleet_shard.py` — hub-side only, no rebuild, no bot code touched.

    fleet_shard.py verify    --hosts A,B,C
    fleet_shard.py split     input.csv --hosts A=6,B=8,C=4
    fleet_shard.py collect   <job_id> [--search <folder>]
    fleet_shard.py rebalance <job_id> [--hosts A=8,C=4] [--drop B]
    fleet_shard.py merge     <job_id> -o out.csv

### What Stop does, and how the slack gets picked up

Pressing Stop on a PC is **local to that PC** - the other shards are separate machines and
separate processes, and keep running.

`stop_run` -> `job_manager.stop(force=True)` -> NC `force_stop`: sets `stop_event`, then quits
each worker's Chrome driver in parallel (workers are threads and cannot be killed; quitting the
driver is what unwinds a worker stuck mid-row), then `kill_chromedriver_leftovers()`.

**A stopped run still publishes.** `conversion_runner` sets `incomplete = done_count < total`,
so the file lands as `<shard>_Incomplete.csv` - rows already done are kept.

> **`"incomplete"` contains `"complete"` as a substring.** Any file matching must test for
> `_Incomplete` FIRST, or a stopped shard silently files as a finished one. This bit
> `fleet_shard.collect` during development.

`collect` marks that host **STOPPED**, records exactly which Quote IDs it still owes, and writes
them to `unfinished_quote_ids.txt`. `rebalance` re-splits those rows (plus whole shards that
never reported) across the remaining hosts - defaulting to the PCs that finished their own
shard, weighted by workers, with `--drop HOST` to exclude anyone who has gone home.

**The pickup is not automatic.** `rebalance` prepares the work; a human presses Start on those
PCs. Auto-assign is Phase 5 (`start_shard_job`), which needs the Phase 4C control bus and an
exe rebuild. Likewise there is no "hub Stop aborts the whole fleet" - the only fleet-wide
control today is `ADMIN - STOP ALL COMMAND CENTERS.bat`, which force-kills CC on **every** PC.

### Flow

1. `verify` — gate on **bot-version parity**, CC open, idle, fresh heartbeat. Non-zero exit
   if any host fails; `split` refuses to run unless `--force`.
2. `split` — dedupes blank/repeated Quote IDs, then partitions into
   `Fleet/Jobs/<job_id>/shards/<hostname>.csv` + `manifest.json`.
3. **Human:** each operator copies their shard **locally**, opens CC, sets their worker count, Start.
4. `collect` — pulls each `*_Complete.csv` into `results/`, marks each shard
   `done` / `partial` / `missing` and names the Quote IDs that never came back.
5. `merge` — one CSV, **deduped by Quote ID** (newest timestamp wins); proceeds on a partial job.

### Worker counts and shard sizing

Host count and per-host workers are both inputs — there is **no fleet-wide cap**. The only
limit is per machine: NC's `adapter.py` `MAX_WORKERS = 12`. Total is `sum(workers per host)`.

Shards are sized **in proportion to each host's worker count**, not evenly. An 8-worker PC
gets twice the rows of a 4-worker PC; splitting evenly would leave the small PC as the long
pole and waste the extra parallelism.

`--workers auto` uses a conservative 8 (`ram_efficiency.RAM_EFFICIENCY_MAX_WORKERS`). It is
**not** true per-host RAM sizing: heartbeats and `state.json` carry no memory figure, so the
hub cannot size a remote PC from its actual RAM. Adding RAM to the heartbeat would fix that.

### Operators run from a local copy

Not out of the synced folder. Writing a COMPLETE straight into OneDrive mid-run is how the
conflict files in `Fleet/` were created. `collect --search <folder>` pulls results back.

### Do not

- Auto-start jobs via RPC
- Change `job_manager` one-job-at-a-time policy

### Success check

Merged row count = sum of shards; no duplicate Quote IDs.

### Risk

Low — bots run exactly as today.

---

## Phase 5 — RPC job assignment (NC pilot only)

### New RPC action

`start_shard_job` with `{ job_id, shard_path, bot_id, workers }`

### Required guards

- Hub UI toggle **Fleet job mode** — off by default
- Refuse if remote `job_manager.is_running()`
- Refuse if manifest shard status ≠ `pending`
- Allowlist: **`new-conversion-bot` only** initially
- Results only under `Fleet/Jobs/.../results/`

### Adapter impact

None — CC calls existing `job_manager.start({ csv_path: shard_path, ... })`. NC `adapter.py` already accepts `csv_path`.

Phase 5 adds **only** the remote "press Start" step; Phase 4 already does the split, the
assignment, the collection and the merge.

### Pilot

~20 rows, 2 PCs, 4 workers each → merge → audit COMPLETE.

### Risk

Medium — mitigate with allowlist, feature flag, small CSV.

---

## Phase 6 — Full fleet orchestration

### Do

- Hub **Fleet run** wizard: pick CSV → PCs → split → assign → watch → merge
- Add other CSV bots to allowlist **one at a time**
- Catalog QoL ID in Obsidian if new fleet-specific behavior ships

### Defer indefinitely

- LAN HTTP on each PC
- External HTTP API on hub
- AI auto-control (`docs/FUTURE_AI_CONTROL.md`)

---

## Architecture guardrails (every phase)

1. **Command Center only** until Phase 5 — no bot codebase merges.
2. **One active job per PC** — do not bypass `job_manager` without design review.
3. **Publish discipline** — same CC + bot versions on all PCs before fleet jobs.
4. **No web server in CC** — shared folder is the bus.
5. **Fail safe** — fleet RPC never force-stops remote runs.
6. **Version bumps** — CC semver for `command_center/` edits; bot semver only when bot source changes.

---

## What exists today (Sep 2026)

| Item | Status |
|------|--------|
| Fleet heartbeats | Shipped |
| Fleet telemetry | Shipped **and published** — v0.3.76 live on 4 hosts |
| Fleet heartbeat conflict filter + Computers UI | Shipped |
| Computers click-to-detail UI | In `index.html` |
| `get_fleet_telemetry(hostname)` | Shipped in `app.py` |
| **Multi-PC split / collect / merge** | **Shipped — `_internal/dev/fleet_shard.py`** |
| `merge_complete_csvs.py --dedupe` | Shipped (was warn-only; still the default) |
| `fleet_rpc.py` | Not built (Phase 2) |
| Per-host remote start/stop | Not built (Phase 4C) |

### Known fleet hazards

- **Version drift is real and unpoliced outside `fleet_shard.py verify`.** Observed Sep 8:
  PC-02 on `new-conversion-bot` 8.11.3 while the hub and the other PCs were on 8.11.8.
  Sharding across that mix would run two different bot logics into one audit file.
- **The only remote control today is a broadcast force-kill.**
  `ADMIN - STOP ALL COMMAND CENTERS.bat` writes `shutdown.flag`; `watch_shutdown.ps1` polls it
  and calls `Stop-Process -Force`. It hits **every** PC and does not wind Chrome down —
  contradicting guardrail #5 below. Phase 4C should supersede it with a per-host, graceful stop.
- **Two launch roots.** Per `FLEET_OWNER_SHARE_WORKFLOW.md`, PCs launching from
  `PrivateCompany\Owner Owner - New UI for Bot Test` are **not** reached by
  `PUBLISH TO SHARED DRIVE.bat`. A future remote-start would silently fail on those PCs.
  Settle this before Phase 4C.

---

## Multi-PC vision (Phase 5–6)

```mermaid
sequenceDiagram
  participant Hub as Hub_CC
  participant Share as SharedFolder
  participant GS as PRIV-PC3_CC
  participant PC2 as Other_PC_CC

  Hub->>Share: job manifest + shard CSVs
  Hub->>Share: Requests per hostname
  GS->>Share: poll inbox start_shard_job
  GS->>GS: job_manager.start shard
  GS->>Share: Telemetry + shard COMPLETE
  PC2->>Share: same
  Hub->>Share: merge COMPLETE CSVs
```

**Gain:** 8 workers on GS + 8 on another PC = 16 parallel Chrome sessions, one merged audit CSV.

**Constraints:** separate PrivateCompany2 credentials per PC; no row overlap; partial merge if one shard fails; all PCs on same published bot version.

---

## Suggested pace

| When | Phase |
|------|-------|
| This week | 0 → 1 (publish, then validate on next coworker run) |
| When telemetry lag hurts | 2 → 3 |
| When you need more workers across PCs | **4 — shipped, use `fleet_shard.py`** |
| When you want to press Start without asking anyone | 2 → 3 → 4C, **as one rebuild** |
| After the manual pilot succeeds | 5 → 6 |

---

*Last updated: 2026-09-08 — Phases 0/1 confirmed done, Phase 4 shipped, RPC request layout
corrected, rebuild cost documented. Bump this doc when a phase ships or guardrails change.*
