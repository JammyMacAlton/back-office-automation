"""NEW CONVERSION BOT — Command Center adapter (PrivateCompany2 Combined Conversion 8.10)."""

from __future__ import annotations

import os
import sys
import threading
import uuid
from pathlib import Path
from typing import Any

_BOT_ROOT = Path(__file__).resolve().parent
_SOURCE = _BOT_ROOT / "source"
_HUB_ROOT = _BOT_ROOT.parent.parent
if str(_HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(_HUB_ROOT))
# Keep bot source importable at runtime (conversion_runner workers, dynamic imports).
if str(_SOURCE) not in sys.path:
    sys.path.insert(0, str(_SOURCE))

from command_center import ram_efficiency as ram  # noqa: E402
from command_center.isolated_import import load_bot_chain  # noqa: E402

# app.py preloads command_center/memory_stats.py as top-level `memory_stats`.
# Load this bot's source in isolation so conversion_runner gets pc2 memory helpers.
_chain = load_bot_chain(
    _SOURCE,
    [
        "memory_stats",
        "qol_helpers",
        "thread_ram_supervisor",
        "privatecompany2_combined_conversion",
        "conversion_runner",
        "hub_run",
    ],
    "newconv",
)
# isolated_import removes bare module names after load; pin them for runtime worker imports.
for _mod_name in (
    "memory_stats",
    "qol_helpers",
    "thread_ram_supervisor",
    "privatecompany2_combined_conversion",
    "conversion_runner",
    "hub_run",
):
    _tagged = f"newconv_{_mod_name}"
    if _tagged in sys.modules:
        sys.modules[_mod_name] = sys.modules[_tagged]
_hub = _chain["hub_run"]
load_credentials = _hub.load_credentials
run_conversion = _hub.run_conversion
validate_csv = _hub.validate_csv
_privatecompany2 = _chain["privatecompany2_combined_conversion"]
PRIVATECOMPANY2_STORE_SLUGS = _privatecompany2.PRIVATECOMPANY2_STORE_SLUGS

BOT_ID = "new-conversion-bot"
MAX_WORKERS = 12
STOP_JOIN_SECONDS = 8.0


def _quiet_quit(driver: Any) -> None:
    try:
        driver.quit()
    except Exception:
        pass


class BotAdapter:
    def __init__(self) -> None:
        self._root = _BOT_ROOT
        self._jobs: dict[str, dict[str, Any]] = {}

    def get_info(self) -> dict:
        return {
            "id": BOT_ID,
            "name": "NEW CONVERSION BOT",
            "capabilities": [
                "privatecompany2_conversion",
                "csv_input",
                "auto_home_mixed",
                "ram_efficiency_workers",
            ],
        }

    def ensure_input_template(self) -> str:
        """Write input_template.csv and input_template.xlsx with current columns."""
        dest = self._root / "input_template.csv"
        samples = self._root / "Samples"
        for name in (
            "sample_combined_input.csv",
            "sample_auto_input.csv",
            "sample_home_input.csv",
        ):
            path = samples / name
            if path.is_file():
                dest.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
                break
        if not dest.is_file():
            dest.write_text(
                "Quote ID,Policy Number,Customer First Name,Customer Last Name,Policy Type\n",
                encoding="utf-8",
            )
        try:
            from qol_helpers import generate_input_template_xlsx

            generate_input_template_xlsx(self._root / "input_template.xlsx")
        except Exception:
            pass
        return str(dest)

    def _resolve_config(self) -> Path:
        for candidate in (_SOURCE / "config.txt", self._root / "config.txt"):
            if candidate.is_file():
                return candidate.resolve()
        return (_SOURCE / "config.txt").resolve()

    def validate(self, job: dict) -> list[str]:
        errors: list[str] = []
        csv_path = job.get("csv_path")
        if not csv_path:
            errors.append("Conversion CSV is required.")
        else:
            errors.extend(validate_csv(Path(csv_path)))
        try:
            workers = int(job.get("worker_count", 2))
            if not (1 <= workers <= MAX_WORKERS):
                errors.append(f"Workers must be between 1 and {MAX_WORKERS}.")
        except (TypeError, ValueError):
            errors.append("Workers must be a whole number.")

        mode_err = ram.validate_worker_mode(job)
        if mode_err:
            errors.append(mode_err)

        store = str(job.get("privatecompany2_store") or "").strip()
        if not store:
            errors.append("PrivateCompany2 Store is required — choose Store 2 or Store 3.")
        elif store not in PRIVATECOMPANY2_STORE_SLUGS:
            errors.append("PrivateCompany2 Store must be 2 or 3.")

        cfg = self._resolve_config()
        if not cfg.is_file():
            errors.append(
                f"Missing {cfg.name} — copy source/config.sample.txt to source/config.txt"
            )
        else:
            try:
                load_credentials(cfg)
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
        return errors

    def preview_input(self, csv_path: str) -> dict:
        from command_center.input_preview import err_preview, ok_preview

        from qol_helpers import read_conversion_input_csv

        path = Path(csv_path)
        errors = validate_csv(path)
        if errors:
            return err_preview("; ".join(errors))
        df, _enc = read_conversion_input_csv(path)
        return ok_preview(len(df))

    def scan_input(self, csv_path: str, *, manifest: dict | None = None) -> dict:
        from command_center.input_scan import merge_scan_results, scan_file

        path = Path(csv_path)
        m = manifest or {}
        shared = scan_file(
            path,
            bot_id=BOT_ID,
            bot_name=str(m.get("name") or "NEW CONVERSION BOT"),
            manifest=m,
        )
        errors = validate_csv(path)
        bot_part: dict[str, Any] = {
            "ok": not errors,
            "row_count": 0,
            "warnings": [],
            "errors": list(errors),
            "stats": {},
        }
        if not errors:
            try:
                from privatecompany2_combined_conversion import (
                    detect_mode,
                    normalize_input_columns,
                    validate_mixed_rows,
                )
                from qol_helpers import read_conversion_input_csv

                df, _enc = read_conversion_input_csv(path)
                bot_part["row_count"] = len(df)
                df = normalize_input_columns(df)
                if detect_mode(list(df.columns)) == "mixed":
                    preflight = validate_mixed_rows(df)
                    if preflight:
                        bot_part["warnings"].append(
                            f"{len(preflight)} row(s) will skip at run (CSV preflight — Fixes after run)"
                        )
                        bot_part["stats"]["preflight_skip"] = len(preflight)
            except Exception as exc:  # noqa: BLE001
                bot_part["ok"] = False
                bot_part["errors"] = [str(exc)]
        return merge_scan_results(shared, bot_part)

    def start(self, job: dict, event_queue) -> str:
        errors = self.validate(job)
        if errors:
            raise ValueError("; ".join(errors))

        csv_path = Path(job["csv_path"]).resolve()
        worker_count = max(1, min(MAX_WORKERS, int(job.get("worker_count", 2))))
        headless = bool(job.get("headless", False))
        worker_mode = str(job.get("worker_mode") or "manual").strip().lower()
        low_resource = bool(job.get("low_resource", False))
        send_sms = bool(job.get("send_sms", True))
        step_delay = float(job.get("step_delay", 1.5) or 0)
        output_dir = Path(job.get("output_dir") or csv_path.parent)
        cfg = self._resolve_config()
        privatecompany2_store = str(job.get("privatecompany2_store") or "").strip()

        job_id = uuid.uuid4().hex[:8]
        stop_event = threading.Event()
        live_bots: list = []
        self._jobs[job_id] = {
            "stop_event": stop_event,
            "state": "running",
            "message": "Starting conversion…",
            "counters": {},
            "live_bots": live_bots,
            "thread": None,
        }

        def emit(evt: dict) -> None:
            evt["bot_id"] = BOT_ID
            evt["job_id"] = job_id
            if evt.get("type") == "started":
                self._jobs[job_id]["message"] = evt.get("message", "")
            if evt.get("type") == "counters":
                self._jobs[job_id]["counters"] = evt.get("counters") or {}
            if evt.get("type") == "done":
                self._jobs[job_id]["state"] = (
                    "stopped" if evt.get("stopped") else "done"
                )
                self._jobs[job_id]["message"] = evt.get("message", "")
                self._jobs[job_id]["counters"] = evt.get("counters") or {}
            event_queue.put(evt)

        def run() -> None:
            prev = os.getcwd()
            try:
                os.chdir(str(_SOURCE))
                os.environ["PRIVATECOMPANY2_STORE"] = privatecompany2_store
                run_conversion(
                    csv_path=csv_path,
                    config_path=cfg,
                    worker_count=worker_count,
                    headless=headless,
                    output_dir=output_dir,
                    event_emit=emit,
                    stop_event=stop_event,
                    worker_mode=worker_mode,
                    low_resource=low_resource,
                    send_sms=send_sms,
                    step_delay=step_delay,
                    live_bots=live_bots,
                    privatecompany2_store=privatecompany2_store,
                )
            except Exception as exc:  # noqa: BLE001
                self._jobs[job_id]["state"] = "error"
                self._jobs[job_id]["message"] = str(exc)
                emit({"type": "error", "message": str(exc)})
                emit(
                    {
                        "type": "done",
                        "stopped": True,
                        "message": f"Failed: {exc}",
                        "counters": self._jobs[job_id].get("counters") or {},
                    }
                )
            finally:
                try:
                    os.chdir(prev)
                except Exception:
                    pass

        runner = threading.Thread(target=run, daemon=True)
        self._jobs[job_id]["thread"] = runner
        runner.start()
        return job_id

    def stop(self, job_id: str) -> None:
        self.force_stop(job_id)

    def force_stop(self, job_id: str) -> None:
        st = self._jobs.get(job_id)
        if not st:
            return
        st["stop_event"].set()

        # Workers are threads, so they cannot be terminated. Quitting each
        # driver makes any in-flight Selenium call raise immediately, which is
        # what actually unwinds a worker stuck mid-row. quit() can itself block,
        # and this runs on the UI request thread, so fan out and never wait here.
        def _tear_down() -> None:
            quitters = []
            for bot in list(st.get("live_bots") or []):
                driver = getattr(bot, "driver", None)
                if driver is None:
                    continue
                t = threading.Thread(target=_quiet_quit, args=(driver,), daemon=True)
                quitters.append(t)
                t.start()
            for t in quitters:
                t.join(timeout=STOP_JOIN_SECONDS)

            runner = st.get("thread")
            if runner is not None:
                runner.join(timeout=STOP_JOIN_SECONDS)
                if runner.is_alive():
                    st["message"] = (
                        "Stopped — a worker thread is still unwinding in the background."
                    )

        threading.Thread(target=_tear_down, daemon=True).start()

    def status(self, job_id: str) -> dict:
        st = self._jobs.get(job_id)
        if not st:
            return {"state": "unknown", "counters": {}, "message": "unknown job_id"}
        return {
            "state": st["state"],
            "counters": st.get("counters") or {},
            "message": st.get("message", ""),
        }


adapter = BotAdapter()
