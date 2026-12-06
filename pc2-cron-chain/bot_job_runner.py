#!/usr/bin/env python3
"""
PC2 Cron Chain - REAL-START runner for ONE Command Center bot (headless, no Command Center window).

Used ONLY when every real_start switch is on. chain.py never launches this in a dry run.
Load the bot's adapter.py from the
dist folder, adapter.validate(job), adapter.start(job, event_queue), read events until 'done'.
Command Center files are loaded, never modified.

Safety patches (in THIS process only, nothing on disk changes):
  * scope_chrome_cleanup_to_this_run: the adapters finish with command_center.cleanup.emit_chrome_cleanup(),
    which taskkills EVERY chromedriver.exe plus any chrome.exe with automation flags (incl. --remote-debugging-port)
    on the PC. Replaced by a cleanup that only kills chromedriver processes descended from THIS runner.
    The same switch also replaces command_center.cleanup.kill_chromedriver_leftovers (a global taskkill of every driver on the PC)
    with the scoped cleanup, and kill_other_command_center_processes with a no-op. See apply_chrome_scope().
  * wait_after_done_seconds (optional): some adapters emit 'done' and THEN send their own
    emails and clean up on a daemon thread. The runner waits up to this many seconds for those threads to end
    before it exits, so that work is not cut off. Missing/0 = old behaviour (exit right after 'done').
UNTESTED until Owner approves the first real start.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import csv
import queue
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def log_line(path: Path, msg: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(line, flush=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


class LaunchRecord:
    """2026-10-23 harden (Owner: "Close processes by PID only: its cleanup should close only the process IDs it started itself, never
    anything by name"). Records the processes THIS runner started, by PID + start time, while they are alive:
      * workers  = multiprocessing workers this process started (Process.start hook) - recorded, never closed by the cleanup
      * tree     = every process whose parent is this runner or an already-recorded process (the workers' chromedrivers and their
                   Chrome) - found by parent PID only. A 'child' that started before its parent is a recycled PID and is skipped.
    The cleanup closes recorded, still-alive, non-worker PIDs whose start time still matches. No process name is read or compared,
    so personal Chrome, Excel, Command Center or another bot's browser can never be chosen (none of them descends from this runner)."""

    def __init__(self, me: int | None = None, started=None, plist=None):
        import threading
        self.me = int(me or os.getpid())
        self._started = started
        self._plist = plist
        self.workers: dict[int, float | None] = {}
        self.tree: dict[int, float | None] = {}
        self._lock = threading.Lock()
        self._thread = None

    def _ps(self):
        import procsafe as PS
        return PS

    def started_at(self, pid: int):
        return (self._started or self._ps().created_at)(int(pid))

    def note_worker(self, pid) -> None:
        if pid:
            with self._lock:
                self.workers[int(pid)] = self.started_at(int(pid))
                self.tree.setdefault(int(pid), self.workers[int(pid)])

    def observe(self, procs=None) -> None:
        """One look at the process list: add children of this runner / of recorded processes (repeat until nothing new)."""
        procs = (self._plist or self._ps().process_list)() if procs is None else procs
        with self._lock:
            me_t = self.started_at(self.me)
            grew = True
            while grew:
                grew = False
                for pid, ppid, _exe in procs:
                    pid, ppid = int(pid), int(ppid)
                    if pid in self.tree or pid == self.me or pid == ppid:
                        continue
                    if ppid != self.me and ppid not in self.tree:
                        continue
                    t = self.started_at(pid)
                    pt = me_t if ppid == self.me else self.tree.get(ppid)
                    if t is None or (pt is not None and t + 1.0 < pt):
                        continue   # cannot verify, or started before its 'parent' = recycled PID: not ours
                    self.tree[pid] = t
                    grew = True

    def targets(self, procs=None) -> set[int]:
        """Recorded PIDs to close now: alive, not a worker, not this runner, start time unchanged since it was recorded."""
        procs = (self._plist or self._ps().process_list)() if procs is None else procs
        self.observe(procs)
        alive = {int(p) for p, _, _ in procs}
        out = set()
        with self._lock:
            for pid, t in self.tree.items():
                if pid == self.me or pid in self.workers or pid not in alive or t is None:
                    continue
                now_t = self.started_at(pid)
                if now_t is None or abs(now_t - t) > 1.0:
                    continue   # gone or the PID was reused by another program
                out.add(pid)
        return out

    def install(self, interval: float = 10.0) -> None:
        """Hook multiprocessing worker starts in THIS process and record the tree every `interval` s on a daemon thread."""
        import multiprocessing.process as mpp
        import threading
        rec = self
        if not getattr(mpp.BaseProcess.start, "_pc2_recorded", False):
            orig = mpp.BaseProcess.start

            def start(self_, *a, **k):
                r = orig(self_, *a, **k)
                try:
                    rec.note_worker(self_.pid)
                except Exception:  # noqa: BLE001
                    pass
                return r
            start._pc2_recorded = True
            mpp.BaseProcess.start = start
        if self._thread is None:
            def loop():
                while True:
                    try:
                        rec.observe()
                    except Exception:  # noqa: BLE001
                        pass
                    time.sleep(interval)
            self._thread = threading.Thread(target=loop, daemon=True, name="pc2-launch-record")
            self._thread.start()


LAUNCHES = LaunchRecord()


def descendant_pids(root_pid: int, procs=None, record: "LaunchRecord | None" = None) -> set[int]:
    """PIDs this run started (recorded by LaunchRecord) that the cleanup may close. 2026-10-23 harden: PID-only - nothing is chosen
    by process name any more (before: this runner's tree filtered to 'chromedriver.exe'). root_pid must be the recording process."""
    rec = record or LAUNCHES
    if int(root_pid) != rec.me:
        return set()
    return rec.targets(procs)


def make_scoped_cleanup(log_path: Path):
    me = os.getpid()

    def scoped_cleanup(emit=None) -> None:
        try:
            import procsafe as PS
            drivers = descendant_pids(me)
            for pid in sorted(drivers):  # recorded PIDs of this run only; personal Chrome is never recorded
                PS.kill_tree(pid)   # PID tree only; refuses recycled pids, this runner, its parents and protected programs
            msg = (f"Scoped cleanup: closed {len(drivers)} process(es) this run started (recorded by PID: its browsers/drivers; "
                   f"workers, personal Chrome and other programs untouched)")
        except Exception as exc:  # noqa: BLE001
            msg = f"Scoped cleanup skipped: {exc}"
        log_line(log_path, msg)
        if emit:
            try:
                emit({"type": "log", "message": msg})
            except Exception:  # noqa: BLE001
                pass
    return scoped_cleanup


def make_scoped_kill(scoped_cleanup, log_path: Path):
    """Stand-in for command_center.cleanup.kill_chromedriver_leftovers: only THIS run's chromedriver(s) (and their own
    Chrome) are closed - never 'taskkill /IM chromedriver.exe', never personal Chrome, never another bot's browser."""
    def scoped_kill(*_a, **_k) -> dict:
        scoped_cleanup(None)
        return {"ok": True, "killed": False, "browsers_closed": 0, "scoped": True,
                "detail": "scoped to this run (PC2 Cron Chain)", "message": "Scoped cleanup: only this run's chromedriver(s)"}
    return scoped_kill


def _no_cc_kill(*_a, **_k) -> dict:
    return {"ok": True, "killed": 0, "skipped": 0, "detail": "disabled by PC2 Cron Chain (never closes Command Center)"}


def apply_chrome_scope(mod, log_path: Path) -> None:
    """scope_chrome_cleanup_to_this_run: every global Chrome / chromedriver / Command Center kill this process could
    reach is replaced IN THIS PROCESS ONLY (nothing on disk changes):
      * command_center.cleanup.emit_chrome_cleanup (and the copies bound in framework/ram/queue modules + the adapter)
      * command_center.cleanup.kill_chromedriver_leftovers (adapters that import it at call time)
      * command_center.cleanup.kill_other_command_center_processes (no-op)"""
    scoped = make_scoped_cleanup(log_path)
    scoped_kill = make_scoped_kill(scoped, log_path)
    import command_center.cleanup as cc_cleanup
    cc_cleanup.emit_chrome_cleanup = scoped
    cc_cleanup.kill_chromedriver_leftovers = scoped_kill
    if hasattr(cc_cleanup, "kill_other_command_center_processes"):
        cc_cleanup.kill_other_command_center_processes = _no_cc_kill
    for name in ("command_center.framework_bot_adapter", "command_center.ram_efficiency",
                 "command_center.queue_supervision", "command_center.app"):
        m = sys.modules.get(name)
        if m is not None and hasattr(m, "emit_chrome_cleanup"):
            setattr(m, "emit_chrome_cleanup", scoped)
        if m is not None and hasattr(m, "kill_chromedriver_leftovers"):
            setattr(m, "kill_chromedriver_leftovers", scoped_kill)
    if hasattr(mod, "emit_chrome_cleanup"):
        mod.emit_chrome_cleanup = scoped
    if hasattr(mod, "kill_chromedriver_leftovers"):
        mod.kill_chromedriver_leftovers = scoped_kill
    log_line(log_path, "Safety: global Chrome cleanup replaced by scoped cleanup "
                       "(emit_chrome_cleanup + kill_chromedriver_leftovers -> this run's chromedriver(s) only)")


def wait_for_post_done_threads(seconds: float, log_path: Path) -> int:
    """After 'done': wait (bounded) for the adapter's own threads (emails, ledger view, scoped cleanup) to finish.
    Returns how many threads were still alive when the wait ended."""
    import threading
    if not seconds or seconds <= 0:
        return 0
    deadline = time.time() + float(seconds)
    me = threading.current_thread()
    def ours(t) -> bool:   # 2026-10-23 harden: the PID recorder is the runner's own daemon, never adapter work to wait for
        return t.name == "pc2-launch-record"
    for t in list(threading.enumerate()):
        if t is me or t is threading.main_thread() or ours(t):
            continue
        left = deadline - time.time()
        if left <= 0:
            break
        t.join(left)
    alive = [t for t in threading.enumerate() if t is not me and t is not threading.main_thread() and not ours(t) and t.is_alive()]
    if alive:
        log_line(log_path, f"WARN: {len(alive)} adapter thread(s) still running after {int(seconds)}s post-done wait - exiting anyway")
    else:
        log_line(log_path, "Post-done work finished (emails / cleanup)")
    return len(alive)


def _clean_emails(raw) -> list[str]:
    """config value (list or 'a, b; c' string) -> unique addresses (case-insensitive), junk dropped."""
    if isinstance(raw, str):
        raw = raw.replace(";", ",").split(",")
    out: list[str] = []
    for e in raw or []:
        e = str(e).strip()
        if e and "@" in e and " " not in e and e.lower() not in {x.lower() for x in out}:
            out.append(e)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--adapter", required=True)
    ap.add_argument("--job", required=True)
    ap.add_argument("--result", required=True)
    ap.add_argument("--log", required=True)
    ap.add_argument("--progress", default="", help="live progress JSON for the chain panel")
    a = ap.parse_args()
    log_path, result_path = Path(a.log), Path(a.result)
    spec_in = json.loads(Path(a.job).read_text(encoding="utf-8"))
    job, safety = dict(spec_in["job"]), dict(spec_in.get("safety", {}))
    result = {"ok": False, "stopped": False, "message": "", "counters": {}, "output_path": "", "results_seen": 0}

    prog_path = Path(a.progress) if a.progress else None
    prog = {"total": 0, "done": 0, "statuses": {}, "last_loan": "", "last_status": "", "phase": "starting",
            "started": datetime.now().isoformat(timespec="seconds"), "updated": ""}
    prog_last = [0.0]

    def write_progress(force: bool = False) -> None:
        if prog_path is None or (not force and time.time() - prog_last[0] < 2.0):
            return
        prog_last[0] = time.time()
        prog["updated"] = datetime.now().isoformat(timespec="seconds")
        try:
            tmp = prog_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(prog, default=str), encoding="utf-8")
            os.replace(tmp, prog_path)
        except OSError:
            pass

    def write_result() -> None:
        result_path.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")

    try:
        adapter_path = Path(a.adapter).resolve()
        hub = adapter_path.parent.parent.parent
        if str(hub) not in sys.path:
            sys.path.insert(0, str(hub))
        os.chdir(adapter_path.parent)
        spec = importlib.util.spec_from_file_location("pc2chain_bot_adapter", adapter_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        adapter = mod.adapter
        if safety.get("scope_chrome_cleanup_to_this_run", True):
            apply_chrome_scope(mod, log_path)
            try:   # 2026-10-23 harden: record what this run starts (PID + start time) so the cleanup closes only those
                LAUNCHES.install()
                log_line(log_path, "Safety: recording this run's own processes by PID (cleanup never selects by name)")
            except Exception as exc:  # noqa: BLE001
                log_line(log_path, f"WARN: process recording not started ({exc}) - the cleanup will close nothing")

        errors = adapter.validate(job)
        if errors:
            result["message"] = "VALIDATE FAILED: " + "; ".join(errors)
            log_line(log_path, result["message"])
            write_result()
            return 2
        try:
            with open(job["csv_path"], newline="", encoding="utf-8-sig") as fh:
                prog["total"] = max(0, sum(1 for _ in csv.reader(fh)) - 1)
        except OSError:
            pass
        prog["phase"] = "running"
        write_progress(True)
        events: queue.Queue = queue.Queue()
        job_id = adapter.start(job, events)
        log_line(log_path, f"STARTED job_id={job_id} csv={Path(job['csv_path']).name}")
        n = 0
        last = time.time()
        # 2026-10-23 review fix #9: no event for stall_warn_minutes = the run is marked STALLED in the progress file (the chain and
        # its report show it). The bot is NEVER stopped or killed for it (Owner: "the bot is never killed") - a person decides.
        stall_s = float(safety.get("stall_warn_minutes") or 30) * 60
        last_event = time.time()
        while True:
            try:
                ev = events.get(timeout=30.0)
            except queue.Empty:
                if time.time() - last >= 300:
                    last = time.time()
                    log_line(log_path, f"still running - {n} result row(s) so far")
                if time.time() - last_event >= stall_s and prog.get("phase") != "stalled":
                    prog["phase"] = "stalled"
                    prog["stalled_since"] = datetime.fromtimestamp(last_event).isoformat(timespec="seconds")
                    log_line(log_path, f"STALLED: no event from the bot for {int((time.time() - last_event) / 60)} min "
                                       f"({n} result row(s) so far) - left running, never killed")
                    write_progress(True)
                continue
            last_event = time.time()
            if prog.get("phase") == "stalled":
                prog["phase"] = "running"
                prog.pop("stalled_since", None)
                log_line(log_path, "bot is sending events again - no longer stalled")
                write_progress(True)
            et = ev.get("type")
            if isinstance(ev.get("counters"), dict) and ev["counters"]:
                c = ev["counters"]  # same numbers Command Center shows (Total / Attempted / Remaining / outcomes)
                prog["counters"] = c
                if c.get("Total") is not None:
                    prog["total"] = int(c.get("Total") or 0)
                if c.get("Attempted") is not None:
                    prog["done"] = int(c.get("Attempted") or 0)
                write_progress()
            if et == "result_row":
                n += 1
                row = ev.get("row") or {}
                stt = str(row.get("status") or row.get("Status") or "?")
                prog["done"] = max(prog["done"], n) if not prog.get("counters") else prog["done"]
                prog["statuses"][stt] = prog["statuses"].get(stt, 0) + 1
                prog["last_status"] = stt
                prog["last_loan"] = str(next((row.get(k) for k in ("Loan Id", "loan_id", "loan", "quote_id", "Quote ID", "quote_id", "Policy No",
                                                                    "policy_no", "id") if row.get(k)), ""))
                write_progress()
                if n == 1 or n % 50 == 0:
                    row = ev.get("row") or {}
                    log_line(log_path, f"progress {n} rows (last status={row.get('status')})")
            elif et == "done":
                result.update(ok=not ev.get("stopped"), stopped=bool(ev.get("stopped")),
                              message=str(ev.get("message") or ""), counters=ev.get("counters") or {},
                              output_path=str(ev.get("output_path") or ev.get("output_paths") or ""), results_seen=n)
                log_line(log_path, f"DONE: {result['message']}")
                prog["phase"] = "stopped" if result["stopped"] else "done"
                write_result()     # the chain sees the result even while the post-done work below runs
                try:
                    wait_for_post_done_threads(float(safety.get("wait_after_done_seconds") or 0), log_path)
                except Exception as exc:  # noqa: BLE001
                    log_line(log_path, f"post-done wait skipped: {exc}")
                break
            elif et == "error":
                result["message"] = f"ERROR event: {ev}"
                log_line(log_path, result["message"])
                prog["phase"] = "error"
                break
            elif et == "log":
                log_line(log_path, "bot: " + str(ev.get("message") or ""))
    except Exception as exc:  # noqa: BLE001
        result["message"] = f"runner crashed: {type(exc).__name__}: {exc}"
        log_line(log_path, result["message"])
        prog["phase"] = "error"
    write_progress(True)
    write_result()
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    import multiprocessing as mp
    mp.freeze_support()
    raise SystemExit(main())
