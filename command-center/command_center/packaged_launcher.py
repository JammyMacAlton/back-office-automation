"""
Shared helper for hub bots that ship as a packaged .exe (+ _internal).

Launches the vendor UI without modifying Documents BOTS originals.
Command Center still validates config files and tracks process lifetime.
"""

from __future__ import annotations

import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any


class PackagedExeAdapter:
    def __init__(
        self,
        bot_id: str,
        name: str,
        exe_name: str,
        capabilities: list[str] | None = None,
        config_files: list[str] | None = None,
    ) -> None:
        self.bot_id = bot_id
        self.name = name
        self.exe_name = exe_name
        self.capabilities = capabilities or ["packaged_exe"]
        self.config_files = config_files or []
        self._root = Path(__file__).resolve().parent  # overwritten by subclass/factory
        self._jobs: dict[str, dict[str, Any]] = {}

    def bind_root(self, root: Path) -> "PackagedExeAdapter":
        self._root = Path(root)
        return self

    def get_info(self) -> dict:
        return {
            "id": self.bot_id,
            "name": self.name,
            "capabilities": list(self.capabilities),
        }

    def ensure_input_template(self) -> str:
        path = self._root / "input_template.csv"
        if not path.is_file():
            path.write_text("QuoteId\n", encoding="utf-8")
        return str(path)

    def validate(self, job: dict) -> list[str]:
        errors: list[str] = []
        exe = self._root / self.exe_name
        if not exe.is_file():
            errors.append(f"Missing packaged exe: {self.exe_name}")
        internal = self._root / "_internal"
        if not internal.is_dir():
            errors.append("Missing _internal folder next to the exe (required for packaged bots).")
        for rel in self.config_files:
            if not (self._root / rel).is_file():
                errors.append(f"Missing config file: {rel}")
        # csv optional for packaged GUI bots — warn only if provided and missing
        csv_path = job.get("csv_path")
        if csv_path and not Path(csv_path).is_file():
            errors.append(f"CSV not found: {csv_path}")
        return errors

    def start(self, job: dict, event_queue) -> str:
        errors = self.validate(job)
        if errors:
            raise ValueError("; ".join(errors))

        exe = self._root / self.exe_name
        job_id = uuid.uuid4().hex[:8]
        stop = {"flag": False}
        self._jobs[job_id] = {
            "state": "running",
            "message": f"Launched {self.exe_name}",
            "stop": stop,
            "proc": None,
            "counters": {},
        }

        def emit(evt: dict) -> None:
            evt["bot_id"] = self.bot_id
            evt["job_id"] = job_id
            event_queue.put(evt)

        def run() -> None:
            emit(
                {
                    "type": "started",
                    "message": (
                        f"Opened packaged UI: {self.exe_name}. "
                        "Use that window to pick CSV / run; hub tracks until it closes."
                    ),
                }
            )
            try:
                proc = subprocess.Popen(
                    [str(exe)],
                    cwd=str(self._root),
                )
                self._jobs[job_id]["proc"] = proc
                while proc.poll() is None:
                    if stop["flag"]:
                        try:
                            proc.terminate()
                        except Exception:
                            pass
                        time.sleep(0.8)
                        if proc.poll() is None:
                            try:
                                proc.kill()
                            except Exception:
                                pass
                        break
                    time.sleep(0.4)
                code = proc.returncode
                stopped = stop["flag"]
                self._jobs[job_id]["state"] = "stopped" if stopped else "done"
                msg = (
                    f"{self.name} UI closed (exit {code})."
                    if not stopped
                    else f"{self.name} stop requested."
                )
                self._jobs[job_id]["message"] = msg
                emit(
                    {
                        "type": "done",
                        "stopped": stopped,
                        "message": msg,
                        "counters": {},
                    }
                )
            except Exception as exc:  # noqa: BLE001
                self._jobs[job_id]["state"] = "error"
                self._jobs[job_id]["message"] = str(exc)
                emit({"type": "error", "message": str(exc)})
                emit(
                    {
                        "type": "done",
                        "stopped": True,
                        "message": f"Failed to launch: {exc}",
                        "counters": {},
                    }
                )

        threading.Thread(target=run, daemon=True).start()
        return job_id

    def stop(self, job_id: str) -> None:
        st = self._jobs.get(job_id)
        if st:
            st["stop"]["flag"] = True

    def force_stop(self, job_id: str) -> None:
        self.stop(job_id)
        st = self._jobs.get(job_id)
        proc = st.get("proc") if st else None
        if proc and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass

    def status(self, job_id: str) -> dict:
        st = self._jobs.get(job_id)
        if not st:
            return {"state": "unknown", "counters": {}, "message": "unknown job_id"}
        return {
            "state": st["state"],
            "counters": st.get("counters") or {},
            "message": st.get("message", ""),
        }
