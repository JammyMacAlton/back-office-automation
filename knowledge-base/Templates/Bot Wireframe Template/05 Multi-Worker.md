---
tags:
  - template
  - bot
  - workers
---
# 05 Multi-Worker — {Bot Display Name}

> **Template note:** Pick the worker model your adapter actually implements (verify in `adapter.py`).  

## Worker model (pick one)

| Model | Implementation | Bots |
|-------|----------------|------|
| **Process + shared queue** | `multiprocessing.Queue`, `worker.py` | Most PrivateCompany1 / PrivateCompany2 scrape bots |
| **RAM Efficiency** | `ram_efficiency.py` + `retire_event` | When manifest has `ram_efficiency_workers` |
| **Thread pool** | `conversion_runner` / `thread_ram_supervisor` | NEW CONVERSION BOT |
| **FrameworkBotAdapter** | Built-in Manual + RAM paths | Apply to PrivateCompany1, Loan Mod, Bring Inhouse |

> **Drift check:** manifest may list RAM Efficiency while adapter is Manual-only (document in 00 if true).

## Manual mode

- Fixed worker count from drawer (default **{N}**, max 12)
- Shared task queue; poison pill `None` to signal shutdown
- Spawn stagger: **~1.25s** between workers (`STAGGER_SECONDS`)
- Idle exit: ~6s empty queue (unless RAM retire polling)

## RAM Efficiency mode

- `worker_mode=ram_efficiency` in job dict
- Dynamic cap from RAM + row count
- Workers retire when idle; supervisor may spawn replacements
- Live counters: **Workers** + **Workers Max**

## `[OPTIONAL]` Rescue wave

When all workers die but queue has items:

- `queue_supervision.try_spawn_rescue_wave` — up to **4** new workers (scrape bots)
- Custom drain waves — e.g. PrivateCompany2 Upload max **3** waves

## Counter mapping

Document how adapter maps internal stats → hub chips:

| Hub counter | Source |
|-------------|--------|
| Total | `total_jobs` at start |
| Attempted | `len(results)` |
| Remaining | `total_jobs - attempted` |
| {Custom} | `summarize_results()[key]` or status filter |

Example (Clark Kent): **Scheduled** = rows where `ck5_outcome` starts with `done`

## `[OPTIONAL]` Queue economics

- **`total_jobs`** = all input rows (including pre-skipped)
- **Queue** = deduped subset only (Apply Pay same-card dedupe)
- Pre-skipped rows written immediately with `worker_id=0`

## Shutdown semantics

| Behavior | When |
|----------|------|
| `stop()` | Cooperative — set event, wait for workers |
| `force_stop()` | Terminate + kill Process workers (threads: cooperative only) |
| **20s wind-down** | After last result — force-terminate stragglers (shared-queue PrivateCompany2 bots) |
| Poison pill | Post `None` × workers+2 to close idle workers |

## `[OPTIONAL]` Per-worker artifacts

- `source/runs/{stamp}/worker_{n}.log`
- `source/runs/{stamp}/worker_{n}_results.csv`

## Code-backed details

- {Thread supervisor: 0.25s loop, ramp every 10s}
- {Cross-worker requeue: `retry_count < 1`}
