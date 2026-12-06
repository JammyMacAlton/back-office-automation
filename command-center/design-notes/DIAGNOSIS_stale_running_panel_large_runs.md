# Diagnosis — results panel shows "still running" after a large run has finished

**For:** whoever implements the fix (Cursor)
**Written by:** Claude (diagnosis only — no code changed)
**Date:** 2026-09-03
**Target tree:** the **main hub** — `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test`

---

## Symptom

On runs with large input files, the Command Center results panel keeps showing the
run as in-progress for a long time after the bot has actually finished (browsers
closed, work done). Small runs don't show it. The bigger the input, the longer the
lag.

## Verdict

**The panel is not stale — the app genuinely has not been told the run finished yet.**

This is an event-queue backlog. The run's `done` event is stuck behind thousands of
earlier events in a single-threaded queue that drains at roughly **5-14 events per
second** because each event performs blocking disk and IPC work.

Not a UI bug. Do not look in `ui/index.html`.

---

## Root cause — verified, with evidence

### 1. Completion is only registered when the `done` event is *processed*

`command_center/job_manager.py:208` `_pump()` drains the adapter's event queue
strictly FIFO, one event at a time:

```python
            if self._on_event:
                self._on_event(event)        # line 257 — BLOCKING, per event

            if etype in ("done", "error"):   # line 259
                return                        # ← run marked finished only here
```

`record.state` flips to `done` only in the `elif etype == "done":` branch above.
`Api.get_status()` returns `record.state`, and the UI's "is it running" check reads
that. So until the pump physically reaches the `done` event, the UI is correct to
show "running."

### 2. The queue is unbounded, so the backlog grows freely

`command_center/job_manager.py:154`

```python
        event_q: "queue.Queue[dict]" = queue.Queue()     # no maxsize
```

Workers can enqueue far faster than the pump drains. Nothing applies backpressure.

### 3. Each event costs 70-200ms because `_on_event` does blocking I/O

`command_center/app.py:708` `_on_event()` runs **on the pump thread** and does two
slow things for *every* event (not just `done`):

```python
                self.window.evaluate_js(f"window.onBotEvent({json.dumps(event)})")   # line 777
...
            record_bot_event(                                                        # line 781
                event, self.job_manager.status(), self._run_meta, self._bot_catalog(),
            )
```

Measured on this exact code (real Clark Kent runs, instrumented with
`time.perf_counter()` around each call):

| Call | Cost per event |
|---|---|
| `evaluate_js` — blocking round-trip into the WebView2 UI | **1-9 ms** |
| `record_bot_event` — telemetry writes | **65-190 ms** ← dominant |

`record_bot_event` → `fleet_telemetry.py` writes, synchronously, per event:
`state.json` (full rewrite, atomic tmp+replace) across **up to 4 directories, two of
them OneDrive-synced**, plus appends to `events.jsonl` and the per-run
`rows.jsonl` / `logs.jsonl` / `workers.json` / `manifest.json`.

### 4. Do the arithmetic

Each processed row emits roughly 3-5 events (`worker_status`, `result_row`,
`counters`, plus log lines). At ~100 ms/event the pump ceiling is ~10 events/sec.

- 200-row run → ~800 events → ~80 s of drain. Usually finishes as you watch; barely noticed.
- 3,000-row run → ~12,000 events → **~20 minutes** of "still running" after the work is done.

That matches the reported symptom and its size-dependence exactly.

---

## Second, more serious consequence — silent data loss

If Command Center is closed, killed, or restarted **while that backlog is still
draining**, the `done` event is never processed. The run is never recorded as
complete, no finish SMS is sent, and history files it wrong.

This is a plausible mechanism for the known open issue in `CLAUDE.md`:

> *"5 of 11 fully-complete bot runs filed as `stopped` and sent no SMS —
> `job_manager.py` state-tracking bug"*

Worth validating against that symptom once the fix is in.

---

## The fix

Move the telemetry disk I/O **off the pump thread**. Keep everything else identical.

This exact fix has already been implemented and measured on the September build:
**per-event cost dropped from 65-190 ms to 0.1-0.2 ms (~500-1000×)**, verified on
real live runs before/after. Port the same design to the hub.

> The reference implementation lives on the USB at
> `E:\September CC New UI\Command Center\command_center\fleet_telemetry.py`.
> If that drive isn't mounted, the full design is below — it does not need to be
> copied verbatim.

### 4a. `command_center/fleet_telemetry.py` — background writer (the main fix)

In `FleetTelemetryWriter`:

- Add `import queue`, `import threading`.
- In `__init__`, add:
  ```python
  self._state_lock = threading.Lock()
  self._pending_state_text: str | None = None
  self._writer_thread: threading.Thread | None = None
  self._writer_wake = threading.Event()
  self._io_queue: "queue.Queue[Any]" = queue.Queue()
  ```
- Add `_ensure_writer_thread()` — lazily starts one **daemon** thread running `_writer_loop`.
- `_writer_loop()` — loop forever: `self._io_queue.get(timeout=0.15)`; if a job
  arrives run it and drain any others; then call `_drain_pending_state()`.
- `_enqueue_io(fn)` — `self._io_queue.put(fn)`, ensure thread, `self._writer_wake.set()`.
- `_drain_io_queue()` — run every queued job now (used at run end).
- **`_flush_state()` becomes CPU-only:** serialize `self._state` to a string,
  store it in `self._pending_state_text` under the lock, wake the thread. It must
  no longer touch the disk.
- `_drain_pending_state()` — take the pending string and write `state.json` to all
  host dirs. (This is what the background thread does.)
- `_flush_state_now()` — `_flush_state()` then `_drain_pending_state()`.
- `_emit_event()` — enqueue the `events.jsonl` append instead of doing it inline.
- Add `_write_run_file(run_id, name, text)` and `_append_run_file(run_id, name, line)`
  helpers, and in each per-event branch (`started`, `counters`, `worker_status`,
  `result_row`, `log`) **enqueue** those run-directory writes instead of performing them.
- In the `done` / `error` branch: call `_flush_state_now()` **and** `_drain_io_queue()`
  synchronously, so the final state is never delayed or lost.
- Add a module-level `flush_pending()` that drains both (see 4b).

**Critical correctness rule:** each closure handed to `_enqueue_io` must capture
**already-serialized strings and a snapshotted `run_id`** — never `self._state` or
`self._run_id` directly, since those keep mutating. Serialize on the calling
thread, hand only immutable values across the thread boundary.

### 4b. `command_center/app.py` — don't lose queued writes on shutdown

`window.destroy()` / `os._exit(0)` do not wait for the background thread. Register a
`closing` handler (it fires **synchronously** and blocks the close):

```python
    window.events.closing += _on_closing     # calls fleet_telemetry.flush_pending()
```

Place it just before the existing `window.events.closed += lambda: os._exit(0)`.
Wrap the call in try/except so it can never block shutdown.

### 4c. Optional follow-up (only if lag persists after 4a)

`evaluate_js` is still one blocking IPC call per event (1-9 ms), capping the pump
around 100-1000 events/sec. That is ~20× better than today and likely sufficient.
If not, batch multiple events into a single `evaluate_js` call — the JS side needs
no change if you replay them with
`evts.forEach(function(e){ window.onBotEvent(e); })`.

Do **not** change `job_manager.py`'s `_pump` structure or state machine. The state
handling is correct; only the per-event cost is wrong.

---

## ⚠ THE STEP THAT MAKES OR BREAKS THIS — rebuild the exe

`Launch Command Center.bat` runs `dist\Command Center\Command Center.exe`, a
PyInstaller build. **`job_manager`, `twilio_notify`, `sms_summary` and
`fleet_telemetry` are compiled inside that exe.** PyInstaller's `FrozenImporter`
precedes filesystem finders on `sys.meta_path`, so the baked-in copies win and the
`.py` files sitting next to the exe are **never loaded**.

The current exe was built **2026-08-28**. Editing these files and relaunching will
do **nothing**.

After making changes you must run:

```
_admin\REBUILD COMMAND CENTER (SAFE).bat
```

(Requires Command Center closed on this PC. Keeps `bots\`, run logs,
`user_state.json`, CSVs and configs — replaces the exe + `_internal` only.)

### Verify the rebuild actually took — do not skip this

"The .py file has my change" is **not** proof. Confirm the compiled binary does:

```python
from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
import tempfile, os
exe = r"...\dist\Command Center\Command Center.exe"
ca = CArchiveReader(exe)
tmp = os.path.join(tempfile.gettempdir(), "pyz.pyz")
open(tmp, "wb").write(ca.extract("PYZ.pyz"))
z = ZlibArchiveReader(tmp)
for name in ("fleet_telemetry", "job_manager", "command_center.fleet_telemetry"):
    if name in z.toc:
        co = z.extract(name); names = set()
        def walk(c):
            names.update(c.co_names)
            for k in c.co_consts:
                if hasattr(k, "co_names"): walk(k)
        walk(co)
        print(name, "has _enqueue_io:", any("_enqueue_io" in n for n in names))
```

This same trap has already burned a separate feature: a fully-written, tested
"start SMS" feature (`maybe_send_start_sms` in `twilio_notify.py`, wired in
`job_manager.py`) has shipped twice and never once executed, because the exe was
never rebuilt. Verified by extracting the PYZ — zero `start_sms` symbols in the
running binary.

---

## How to verify the fix end-to-end

1. `python -m unittest discover command_center` — existing tests still pass.
2. Rebuild, then run the PYZ check above → must report the new symbols present.
3. Run a **large** input (the bigger the better — this bug is size-dependent).
4. The results panel should flip to finished within a second or two of the browsers
   closing, not minutes later.
5. Confirm the finish SMS and history entry still fire correctly (no regression).
6. Optional but valuable: instrument `_on_event` with `time.perf_counter()` around
   `record_bot_event` and log per-event ms. Expect **~0.1-0.2 ms**, down from 65-190 ms.

---

## Scope guards

- This is a **hub** change. Don't edit anything under `E:\September CC New UI\`.
- Don't touch `command_center/ui/index.html` — this is not a UI bug. Never
  bulk-replace that file (it caused a production incident on 2026-08-28).
- The 15 per-bot `bots/*/source/twilio_notify.py` copies are **not** involved.
- After rebuilding and verifying, coworkers need `PUBLISH TO SHARED DRIVE.bat` to
  get the fix — they currently run the same stale exe.
