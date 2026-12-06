#!/usr/bin/env python3
"""
PC2 Cron Chain - 'Inception Transaction Auth' (ITA) update step.

Runs inside the chain right after the refresh that precedes Auth Inhouse Cron, and before its export:
  cutoff = last date in Inception E minus 1 day (yesterday + today; or an explicit override such as 2026-10-03)
  -> delete the Inception rows dated >= cutoff (one contiguous bottom block, else refuse)
  -> paste PrivateCompany8 Trans A:P rows dated cutoff..today under the kept rows (values only, 5,000-row chunks)
  -> FillDown Inception's OWN Q formula to the new last row, clear Q below it
  -> verify -> CalculateFull -> fit 'Auth Inhouse Cron' dependents -> safety copy + ONE Save
TEST MODE (default; config ita.real_write=false, and always when the chain runs --dry-run): read-only, logs the plan.

Excel: attaches to the running Excel (GetActiveObject) after the refresh bot's READY gate; only the Test PC2 workbook;
never Quits Excel, never touches other workbooks, never writes a formula (only FillDown of the existing Q),
PrivateCompany8 Trans is only read. Busy/RPC_E_CALL_REJECTED calls are retried like the refresh scripts.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import ita_core as core  # noqa: E402

STATE = ROOT / "state"
SCRIPTS = ROOT / "scripts"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BUSY_HR = {-2147418111, -2147417850, -2146827282}   # RPC_E_CALL_REJECTED, RPC_E_SERVERCALL_RETRYLATER, VBA_E_IGNORE
DEAD_HR = {-2147023170, -2147023169, -2147417848, -2147023174}


class Log:
    def __init__(self, path: Path | None):
        self.path = path

    def _w(self, level: str, msg: str) -> None:
        line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {level:<5}  {msg}"
        print(line, flush=True)
        if self.path:
            for t in range(5):
                try:
                    with self.path.open("a", encoding="utf-8") as fh:
                        fh.write(line + "\n")
                    return
                except OSError:
                    time.sleep(0.2 * (t + 1))

    def info(self, m): self._w("INFO", m)
    def ok(self, m): self._w("OK", m)
    def warn(self, m): self._w("WARN", m)
    def fail(self, m): self._w("FAIL", m)
    def test(self, m): self._w("TEST", m)


# ----------------------------------------------------------------------------- Excel (real COM)
class ComOps:
    """Thin, retrying wrapper. Only scalars / Value2 tuples cross this boundary."""

    def __init__(self, cfg: dict, log: Log):
        import pythoncom  # noqa: F401  (pywin32)
        import win32com.client
        self._pc = __import__("pythoncom")
        self._w32 = win32com.client
        self.cfg, self.log = cfg, log
        self.xl = self.wb = self.inc = self.aut = None

    def call(self, fn, label: str, tries: int = 60):
        for t in range(1, tries + 1):
            try:
                return fn()
            except self._pc.com_error as e:
                hr = e.args[0] if e.args else 0
                if hr in DEAD_HR:
                    raise RuntimeError(f"Excel crashed/disconnected during {label} (hr={hr})") from e
                if hr in BUSY_HR and t < tries:
                    if t in (1, 10, 30):
                        self.log.info(f"Excel busy on {label} - retry {t}/{tries}")
                    time.sleep(0.3 * min(t, 10))
                    continue
                raise
            except AttributeError:   # null-valued COM object right after a recalc - re-attach and retry
                if t < tries:
                    time.sleep(1.0)
                    self.attach(quiet=True)
                    continue
                raise

    def gate(self, label: str) -> None:
        gate = SCRIPTS / "pc2_excel_gate.ps1"
        ps = (f". '{gate}'; $env:WORKBOOK_PATH='{self.cfg['workbook_name']}'; "
              f"Wait-PC2ExcelReady -Label '{label}' | Out-Host; if ($script:PC2Gate.Ok) {{ exit 0 }} else {{ exit 1 }}")
        cp = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps],
                            capture_output=True, text=True, timeout=900, creationflags=NO_WINDOW)
        if cp.returncode != 0:
            raise core.ItaRefuse(f"Excel READY gate failed ({label}): {(cp.stdout or cp.stderr).strip()[-300:]}")

    def attach(self, quiet: bool = False) -> None:
        self.xl = self._w32.GetActiveObject("Excel.Application")
        want = self.cfg["workbook_name"]
        self.wb = None
        for i in range(1, self.xl.Workbooks.Count + 1):
            w = self.xl.Workbooks(i)
            if w.Name == want:
                self.wb = w
        if self.wb is None:
            raise core.ItaRefuse(f"'{want}' is not open in Excel")
        names = [self.wb.Worksheets(i).Name for i in range(1, self.wb.Worksheets.Count + 1)]
        ita = self.cfg["ita"]
        inc = [n for n in names if n == ita["inception_sheet"]] or \
              [n for n in names if n.lower().endswith(ita["inception_sheet"].lower())]
        aut = [n for n in names if n.lower().startswith(ita["privatecompany8_prefix"].lower())]
        if len(inc) != 1:
            raise core.ItaRefuse(f"expected exactly one '{ita['inception_sheet']}' tab, found {inc}")
        if len(aut) != 1:
            raise core.ItaRefuse(f"expected exactly one '{ita['privatecompany8_prefix']}...' tab, found {aut}")
        self.inc, self.aut = self.wb.Worksheets(inc[0]), self.wb.Worksheets(aut[0])
        if not quiet:
            self.log.info(f"Attached to Excel: '{self.wb.Name}' | target '{inc[0]}' | source '{aut[0]}' (read only)")

    def _ws(self, which):
        return self.inc if which == "inc" else self.aut

    def headers(self, which):
        return list(self.call(lambda: self._ws(which).Range("A1:P1").Value2, "headers")[0])

    def last_row(self, which):
        ws = self._ws(which)
        return max(self.call(lambda c=c: ws.Cells(ws.Rows.Count, c).End(-4162).Row, f"last row col {c}") for c in (1, 5, 16))

    def col_e(self, which, r1, r2):
        if r2 < r1:
            return []
        v = self.call(lambda: self._ws(which).Range(f"E{r1}:E{r2}").Value2, "read E")
        return [v] if not isinstance(v, tuple) else [row[0] for row in v]

    def rows_ap(self, which, r1, r2):
        if r2 < r1:
            return []
        v = self.call(lambda: self._ws(which).Range(f"A{r1}:P{r2}").Value2, "read A:P")
        return [tuple(r) for r in v] if isinstance(v[0], tuple) else [tuple(v)]

    def q_formula(self, row):
        c = self.inc.Cells(row, 17)
        return str(self.call(lambda: c.Formula, f"Q{row}.Formula")) if self.call(lambda: c.HasFormula, f"Q{row}.HasFormula") else ""

    def q_value(self, row):
        return self.call(lambda: self.inc.Cells(row, 17).Value2, f"Q{row}")

    def q_last_row(self):
        ws = self.inc
        return self.call(lambda: ws.Cells(ws.Rows.Count, 17).End(-4162).Row, "Q last row")

    def wb_saved(self):
        return bool(self.call(lambda: self.wb.Saved, "Saved"))

    # ---- writes (REAL mode only)
    def set_manual_calc(self):
        prev = self.call(lambda: self.xl.Calculation, "Calculation")
        self.call(lambda: setattr(self.xl, "Calculation", -4135), "Calculation=manual")
        return prev

    def delete_rows(self, r1, r2):
        self.call(lambda: self.inc.Range(f"A{r1}:A{r2}").EntireRow.Delete(), f"delete rows {r1}-{r2}", tries=200)

    def write_ap(self, r1, r2, block):
        data = tuple(tuple(core.excel_cell(v) for v in r[:16]) for r in block)
        self.call(lambda: setattr(self.inc.Range(f"A{r1}:P{r2}"), "Value2", data),
                  f"paste A{r1}:P{r2}", tries=200)

    def copy_formats(self, src_row, r1, r2):
        for c in range(1, 17):
            fmt = self.call(lambda c=c: self.inc.Cells(src_row, c).NumberFormat, "NumberFormat")
            col = chr(64 + c)
            self.call(lambda col=col, fmt=fmt: setattr(self.inc.Range(f"{col}{r1}:{col}{r2}"), "NumberFormat", fmt),
                      f"format {col}")

    def fill_down_q(self, r1, r2):
        if r2 > r1:
            self.call(lambda: self.inc.Range(f"Q{r1}:Q{r2}").FillDown(), f"FillDown Q{r1}:Q{r2}", tries=200)

    def clear_q(self, r1, r2):
        if r2 >= r1:
            self.call(lambda: self.inc.Range(f"Q{r1}:Q{r2}").ClearContents(), f"clear Q{r1}:Q{r2}", tries=200)


# ----------------------------------------------------------------------------- the step
def load_cfg(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def ita_history() -> dict:
    p = STATE / "ita_history.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"runs": []}


def write_json(p: Path, data: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")


def choose_cutoff(args, cfg: dict, log: Log):
    if args.ita_from:
        return core.iso_to_day(args.ita_from), f"--ita-from {args.ita_from}"
    first = (cfg.get("ita") or {}).get("first_cutoff")
    if first:
        done = [r for r in ita_history().get("runs", []) if r.get("mode") == "REAL" and r.get("ok")]
        if not done:
            return core.iso_to_day(first), f"config ita.first_cutoff {first} (first catch-up run)"
        log.info(f"config ita.first_cutoff {first} ignored: a real ITA update already ran on {done[-1].get('date')}")
    return None, ""


def run_step(ops, cfg: dict, log: Log, real: bool, args, today: int | None = None) -> dict:
    """Shared by the real run and the box unit tests (ops = ComOps or a fake)."""
    res = {"ok": False, "mode": "REAL" if real else "TEST", "refused": False, "error": ""}
    log.info(f"Inception Trans Auth update - {'REAL WRITE' if real else 'TEST MODE (read-only, no writes, no Save)'}")
    ops.gate("ITA update start")
    ops.attach()
    inc_hdr, aut_hdr = ops.headers("inc"), ops.headers("aut")
    core.check_headers(inc_hdr, aut_hdr)
    log.ok("Headers A1:P1 match between Inception Transaction Auth and PrivateCompany8 Trans")
    inc_last, aut_last = ops.last_row("inc"), ops.last_row("aut")
    inc_e = ops.col_e("inc", 2, inc_last)
    aut_rows = ops.rows_ap("aut", 2, aut_last)
    log.info(f"Read Inception E rows 2..{inc_last:,} and PrivateCompany8 A:P rows 2..{aut_last:,}")
    ov, ov_label = choose_cutoff(args, cfg, log)
    plan = core.build_plan(inc_e, aut_rows, override_cutoff=ov, override_label=ov_label, today=today)
    for line in plan.summary_lines():
        log.info("   " + line)
    q2 = ops.q_formula(2)
    qk = ops.q_formula(plan.keep_last_row)
    if not q2 or core.formula_pattern(qk, plan.keep_last_row) != core.formula_pattern(q2, 2):
        raise core.ItaRefuse(f"Q{plan.keep_last_row:,} ({qk!r}) is not the same formula as Q2 ({q2!r}) - refusing")
    log.info(f"   Q formula (kept exactly, only dragged): {q2}")
    res.update(cutoff=core.day_to_iso(plan.cutoff), cutoff_source=plan.cutoff_source, inc_last_row=plan.inc_last_row,
               delete_count=plan.delete_count, delete_first_row=plan.delete_first_row,
               delete_per_day={core.day_to_iso(k): v for k, v in sorted(plan.delete_per_day.items())},
               paste_count=len(plan.paste_rows),
               paste_per_day={core.day_to_iso(k): v for k, v in sorted(plan.paste_per_day.items())},
               new_last_row=plan.new_last_row, rows_left_to_limit=plan.rows_left_to_limit,
               q_fill=list(plan.q_fill), saved_before=ops.wb_saved())
    if not real:
        log.test(f"TEST MODE: would delete {plan.delete_count:,} row(s), paste {len(plan.paste_rows):,} row(s), "
                 f"FillDown Q{plan.q_fill[0]:,}:Q{plan.q_fill[1]:,}, then CalculateFull, fit 'Auth Inhouse Cron', "
                 f"safety copy + ONE Save. Nothing was written.")
        res.update(ok=True, saved_after=ops.wb_saved())
        return res

    # ------------------------------------------------------------------ REAL WRITE
    ops.gate("ITA before writes")
    prev_calc = ops.set_manual_calc()
    log.info(f"Calculation set to manual for the write (was {prev_calc}); CalculateFull runs after")
    if plan.delete_count:
        ops.delete_rows(plan.delete_first_row, plan.inc_last_row)
        log.ok(f"Deleted Inception rows {plan.delete_first_row:,}..{plan.inc_last_row:,} ({plan.delete_count:,} rows) in one EntireRow.Delete")
    for r1, r2, blk in core.chunks(plan.paste_first_row, plan.paste_rows, int(cfg["ita"].get("chunk_rows", 5000))):
        ops.write_ap(r1, r2, blk)
        log.info(f"   pasted A{r1:,}:P{r2:,} ({len(blk):,} rows)")
    ops.copy_formats(plan.keep_last_row, plan.paste_first_row, plan.new_last_row)
    ops.fill_down_q(plan.q_fill[0], plan.q_fill[1])
    q_last = ops.q_last_row()
    if q_last > plan.new_last_row:
        ops.clear_q(plan.new_last_row + 1, q_last)
        log.info(f"   cleared Q{plan.new_last_row + 1:,}:Q{q_last:,}")
    log.ok(f"Pasted {len(plan.paste_rows):,} rows at {plan.paste_first_row:,}..{plan.new_last_row:,}; Q filled down to row {plan.new_last_row:,}")
    # verify
    e_after = ops.col_e("inc", plan.paste_first_row, plan.new_last_row + 5)
    ap_after = ops.rows_ap("inc", plan.paste_first_row, plan.new_last_row)
    probs = core.verify_after(plan, e_after, ap_after, q2, ops.q_formula(2), ops.q_formula(plan.new_last_row),
                              ops.q_value(plan.new_last_row + 1), ops.q_last_row())
    if probs:
        log.fail("VERIFY FAILED - nothing will be saved. Calculation left MANUAL. Last saved copy = the refresh's Save.")
        for p in probs[:20]:
            log.fail("   " + p)
        res["error"] = "VERIFY FAILED: " + "; ".join(probs)
        res["verify_ok"] = False
        return res
    res["verify_ok"] = True
    log.ok(f"VERIFY OK: per-date counts match PrivateCompany8 for {len(plan.paste_per_day)} date(s); Q2 unchanged; "
           f"Q{plan.new_last_row:,} same formula; nothing in Q below")
    res["ok"] = True
    return res


# ----------------------------------------------------------------------------- post steps (REAL only)
def copy_refresh_scripts(cfg: dict) -> None:
    src = Path(cfg["refresh"]["bot_dir"]) / "scripts"
    for name in ("pc2_excel_gate.ps1", "calc_full.ps1", "fit_cron_dependents.ps1", "final_save_once.ps1"):
        if (src / name).is_file():
            shutil.copyfile(src / name, SCRIPTS / name)   # copies; the refresh bot's files are never modified


def run_ps(script: str, env_extra: dict, timeout: int, log: Log, label: str) -> int:
    env = dict(os.environ)
    env.update(env_extra)
    t0 = time.time()
    cp = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPTS / script)],
                        capture_output=True, text=True, timeout=timeout, env=env, creationflags=NO_WINDOW,
                        encoding="utf-8", errors="replace")
    lines = [ln for ln in (cp.stdout or "").splitlines() if ln.strip()]
    tail = lines[-1] if lines else (cp.stderr or "").strip()[-200:]
    (log.ok if cp.returncode == 0 else log.fail)(f"{label}: exit {cp.returncode} in {int(time.time() - t0)}s - {tail[-220:]}")
    return cp.returncode


def post_steps(cfg: dict, log: Log, run_dir: Path) -> dict:
    ita = cfg["ita"]
    wb_env = {"WORKBOOK_PATH": cfg["workbook_name"]}
    copy_refresh_scripts(cfg)
    if run_ps("calc_full.ps1", wb_env, 3600, log, "CalculateFull (calc_full.ps1)") != 0:
        return {"ok": False, "error": "CalculateFull failed - workbook NOT saved"}
    fit_env = dict(wb_env, CRON_FIT_SHEETS=ita.get("fit_sheets", "Auth Inhouse Cron|spill"))
    if run_ps("fit_cron_dependents.ps1", fit_env, 1800, log, f"Fit dependents ({fit_env['CRON_FIT_SHEETS']})") != 0:
        return {"ok": False, "error": "Auth Inhouse Cron fit failed - workbook NOT saved"}
    summ = run_dir / "ita_final_save_summary.json"
    save_env = dict(wb_env, FINAL_SAVE_SUMMARY=str(summ),
                    PRE_SAVE_SETTLE_SECONDS=str(ita.get("pre_save_settle_seconds", 60)))
    rc = run_ps("final_save_once.ps1", save_env, 1800, log, "Safety copy + ONE Save (final_save_once.ps1)")
    try:
        s = json.loads(summ.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        s = {}
    if rc != 0:
        return {"ok": False, "error": f"Save failed (exit {rc}): {s.get('message')}", "safety_copy": s.get("safety_copy")}
    return {"ok": True, "safety_copy": s.get("safety_copy"), "save_seconds": s.get("save_seconds")}


# ----------------------------------------------------------------------------- refresh-bot run.lock (REAL only)
def take_refresh_lock(cfg: dict, log: Log) -> Path | None:
    """Holds the PC2 Sheet Refresh Bot's logs/run.lock (same JSON format) so a scheduled refresh can't start mid-update."""
    lock = Path(cfg["refresh"]["bot_dir"]) / "logs" / "run.lock"
    try:
        fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise core.ItaRefuse(f"the PC2 Sheet Refresh Bot holds {lock} (a refresh is running) - not writing")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"pid": os.getpid(), "started": datetime.now().isoformat(timespec="seconds"),
                   "started_epoch": time.time(), "what": "PC2 Cron Chain ITA update"}, fh)
    log.info("Holding the refresh bot's run.lock during the ITA write + Save")
    return lock


def release_refresh_lock(lock: Path | None) -> None:
    if not lock:
        return
    try:
        if int(json.loads(lock.read_text(encoding="utf-8")).get("pid") or 0) == os.getpid():
            lock.unlink()
    except Exception:  # noqa: BLE001
        pass


def main() -> int:
    ap = argparse.ArgumentParser(description="Inception Transaction Auth update (TEST MODE unless --real and ita.real_write)")
    ap.add_argument("--config", type=Path, default=ROOT / "config.json")
    ap.add_argument("--log", type=Path, default=None)
    ap.add_argument("--result", type=Path, default=None)
    ap.add_argument("--run-dir", type=Path, default=None)
    ap.add_argument("--real", action="store_true", help="request a real write (also needs config ita.real_write=true)")
    ap.add_argument("--ita-from", default="", help="one-time cutoff override YYYY-MM-DD (e.g. 2026-10-03)")
    ap.add_argument("--override-lock", action="store_true", help="Owner only: allow a second real ITA update today")
    args = ap.parse_args()
    cfg = load_cfg(args.config)
    log = Log(args.log)
    run_dir = args.run_dir or (ROOT / "exports" / datetime.now().strftime("%Y%m%d_%H%M%S"))
    run_dir.mkdir(parents=True, exist_ok=True)
    real = bool(args.real) and bool((cfg.get("ita") or {}).get("real_write"))
    try:
        copy_refresh_scripts(cfg)   # gate/calc/fit/save scripts -> our scripts\ (refresh bot files are only read)
    except OSError as exc:
        log.warn(f"could not refresh copies of the refresh bot scripts: {exc}")
    if args.real and not real:
        log.info("Real write requested but config ita.real_write is false -> TEST MODE")
    today = datetime.now().strftime("%Y-%m-%d")
    day_file = STATE / f"ita_{today}.json"
    res: dict = {"ok": False}
    lock = None
    try:
        if real:
            if day_file.exists():
                prev = json.loads(day_file.read_text(encoding="utf-8"))
                if not args.override_lock:
                    raise core.ItaRefuse(f"ITA update already ran today ({prev.get('status')} at {prev.get('at')}); "
                                         f"only Owner can run it again with --override-lock")
                log.warn(f"ITA once-a-day guard OVERRIDDEN (previous: {prev.get('status')} at {prev.get('at')})")
            write_json(day_file, {"status": "writing", "at": datetime.now().isoformat(timespec="seconds"), "pid": os.getpid()})
            lock = take_refresh_lock(cfg, log)
        else:
            log.info("TEST MODE: once-a-day guard not taken")
        ops = ComOps(cfg, log)
        res = run_step(ops, cfg, log, real, args)
        if real and res.get("ok"):
            post = post_steps(cfg, log, run_dir)
            res["post"] = post
            if not post.get("ok"):
                res["ok"] = False
                res["error"] = post.get("error")
        if real:
            write_json(day_file, {"status": "done" if res.get("ok") else "failed", "at": datetime.now().isoformat(timespec="seconds"),
                                  "error": res.get("error", "")})
    except core.ItaRefuse as exc:
        res.update(ok=False, refused=True, error=f"REFUSED: {exc}")
        if real:
            write_json(day_file, {"status": "refused", "at": datetime.now().isoformat(timespec="seconds"), "error": str(exc)})
    except Exception as exc:  # noqa: BLE001
        res.update(ok=False, error=f"{type(exc).__name__}: {exc}")
        if real:
            write_json(day_file, {"status": "crashed", "at": datetime.now().isoformat(timespec="seconds"), "error": str(exc)})
    finally:
        release_refresh_lock(lock)
    res["mode"] = "REAL" if real else "TEST"
    if res.get("ok"):
        if real:
            log.ok(f"ITA update DONE and SAVED (safety copy {Path(str(res.get('post', {}).get('safety_copy') or '')).name})")
        else:
            log.ok("ITA update TEST done (nothing written)")
    else:
        log.fail(f"ITA update FAILED: {res.get('error')}" + ("  - workbook NOT saved by this step" if real else ""))
    hist = ita_history()
    hist.setdefault("runs", []).append({"date": today, "at": datetime.now().isoformat(timespec="seconds"), "mode": res["mode"],
                                        "ok": bool(res.get("ok")), "cutoff": res.get("cutoff"),
                                        "deleted": res.get("delete_count"), "pasted": res.get("paste_count"),
                                        "error": res.get("error", "")})
    write_json(STATE / "ita_history.json", hist)
    if args.result:
        write_json(args.result, res)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
