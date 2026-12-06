"""
Remove Processed Payments Bot — desktop test UI.

Run:
  python gui.py
  or double-click RUN_GUI.bat (bot root) / run_bot.bat
"""

from __future__ import annotations

import queue
import os
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

SCRIPT_DIR = Path(__file__).resolve().parent
BOT_ROOT = SCRIPT_DIR.parent
HUB_ROOT = BOT_ROOT.parent.parent
if str(HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(HUB_ROOT))

from local_run import run, run_single  # noqa: E402
from payment_core import ensure_input_templates, read_payments, resolve_config_path  # noqa: E402


class RemoveProcessedGUI:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title("Clark Kent Bot")
        self.root.geometry("820x640")
        self.root.minsize(640, 480)

        self.csv_path = tk.StringVar(value=str(BOT_ROOT / "input_template.xlsx"))
        self.config_path = tk.StringVar(value=str(self._default_config()))
        self.output_path = tk.StringVar(
            value=str(SCRIPT_DIR / "remove_processed_results.csv")
        )
        self.single_quote = tk.StringVar(value="")
        self.worker_count = tk.IntVar(value=1)
        self.headless = tk.BooleanVar(value=False)
        self.step_delay = tk.DoubleVar(value=1.5)

        self._msg_q: queue.Queue[tuple[str, object]] = queue.Queue()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._running = False

        self._build()
        self._poll()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    @staticmethod
    def _default_config() -> Path:
        for candidate in (
            SCRIPT_DIR / "Config.txt",
            BOT_ROOT / "Config.txt",
            BOT_ROOT.parent / "PrivateCompany1 Bring Inhouse" / "source" / "Config.txt",
        ):
            if candidate.is_file():
                return candidate
        return SCRIPT_DIR / "Config.txt"

    def _build(self) -> None:
        pad = {"padx": 10, "pady": 4}
        frm = ttk.Frame(self.root, padding=10)
        frm.pack(fill="both", expand=True)

        ttk.Label(frm, text="Quote ID input").grid(row=0, column=0, sticky="w", **pad)
        row0 = ttk.Frame(frm)
        row0.grid(row=0, column=1, sticky="ew", **pad)
        ttk.Entry(row0, textvariable=self.csv_path, width=52).pack(side="left", fill="x", expand=True)
        ttk.Button(row0, text="Browse", command=self._browse_csv).pack(side="left", padx=4)
        ttk.Button(row0, text="Template", command=self._make_template).pack(side="left")

        ttk.Label(frm, text="Config.txt").grid(row=1, column=0, sticky="w", **pad)
        row1 = ttk.Frame(frm)
        row1.grid(row=1, column=1, sticky="ew", **pad)
        ttk.Entry(row1, textvariable=self.config_path, width=52).pack(side="left", fill="x", expand=True)
        ttk.Button(row1, text="Browse", command=self._browse_config).pack(side="left", padx=4)

        ttk.Label(frm, text="Output CSV").grid(row=2, column=0, sticky="w", **pad)
        row2 = ttk.Frame(frm)
        row2.grid(row=2, column=1, sticky="ew", **pad)
        ttk.Entry(row2, textvariable=self.output_path, width=52).pack(side="left", fill="x", expand=True)
        ttk.Button(row2, text="Browse", command=self._browse_output).pack(side="left", padx=4)

        opts = ttk.LabelFrame(frm, text="Options", padding=8)
        opts.grid(row=3, column=0, columnspan=2, sticky="ew", **pad)
        ttk.Checkbutton(opts, text="Headless Chrome", variable=self.headless).pack(side="left", padx=8)
        ttk.Label(opts, text="Workers").pack(side="left")
        ttk.Spinbox(opts, from_=1, to=12, width=4, textvariable=self.worker_count).pack(
            side="left", padx=4
        )
        ttk.Label(opts, text="Max step delay (s)").pack(side="left", padx=(12, 0))
        ttk.Spinbox(
            opts, from_=0, to=10, increment=0.5, width=5, textvariable=self.step_delay
        ).pack(side="left", padx=4)

        test = ttk.LabelFrame(frm, text="Quick test (single policy)", padding=8)
        test.grid(row=4, column=0, columnspan=2, sticky="ew", **pad)
        ttk.Label(test, text="Quote ID").pack(side="left")
        ttk.Entry(test, textvariable=self.single_quote, width=14).pack(side="left", padx=6)
        ttk.Button(test, text="Test One", command=self._start_single).pack(side="left", padx=4)

        actions = ttk.Frame(frm)
        actions.grid(row=5, column=0, columnspan=2, sticky="ew", **pad)
        self.start_btn = ttk.Button(actions, text="Start CSV Run", command=self._start_batch)
        self.start_btn.pack(side="left", padx=4)
        self.stop_btn = ttk.Button(actions, text="Stop", command=self._stop_run, state="disabled")
        self.stop_btn.pack(side="left", padx=4)
        self.status = ttk.Label(actions, text="Idle")
        self.status.pack(side="left", padx=12)

        self.log = scrolledtext.ScrolledText(frm, height=22, font=("Consolas", 10))
        self.log.grid(row=6, column=0, columnspan=2, sticky="nsew", **pad)
        frm.grid_columnconfigure(1, weight=1)
        frm.grid_rowconfigure(6, weight=1)

    def _log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log.insert("end", f"[{stamp}] {message}\n")
        self.log.see("end")

    def _browse_csv(self) -> None:
        path = filedialog.askopenfilename(
            filetypes=[("Excel", "*.xlsx"), ("CSV", "*.csv"), ("All", "*.*")]
        )
        if path:
            self.csv_path.set(path)

    def _browse_config(self) -> None:
        path = filedialog.askopenfilename(filetypes=[("Text", "*.txt"), ("All", "*.*")])
        if path:
            self.config_path.set(path)

    def _browse_output(self) -> None:
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if path:
            self.output_path.set(path)

    def _make_template(self) -> None:
        path, warning = ensure_input_templates(BOT_ROOT)
        self.csv_path.set(str(path))
        self._log(f"Template written: {path}")
        if warning:
            self._log(warning)
            messagebox.showwarning("Template", warning)

    def _validate_config(self) -> bool:
        cfg = Path(self.config_path.get().strip())
        if not cfg.is_file():
            messagebox.showerror("Config", f"Config not found:\n{cfg}")
            return False
        try:
            resolve_config_path(cfg)
        except Exception as exc:
            messagebox.showerror("Config", str(exc))
            return False
        return True

    def _set_running(self, running: bool) -> None:
        self._running = running
        self.start_btn.configure(state="disabled" if running else "normal")
        self.stop_btn.configure(state="normal" if running else "disabled")
        self.status.configure(text="Running…" if running else "Idle")

    def _start_single(self) -> None:
        if self._running:
            return
        if not self._validate_config():
            return
        qid = self.single_quote.get().strip()
        if not qid:
            messagebox.showerror("Quote ID", "Enter a Quote ID to test.")
            return
        self._stop.clear()
        self._set_running(True)
        os.environ["BOT_PAUSE_SECONDS"] = str(float(self.step_delay.get() or 0))
        self._log(f"Single test — Quote ID {qid}")

        def worker() -> None:
            try:
                result = run_single(
                    quote_id=qid,
                    config_path=self.config_path.get().strip(),
                    headless=bool(self.headless.get()),
                    step_delay_seconds=float(self.step_delay.get() or 0),
                    emit=lambda m: self._msg_q.put(("log", m)),
                )
                self._msg_q.put(("single_done", result))
            except Exception as exc:
                self._msg_q.put(("log", f"ERROR: {exc}"))
                self._msg_q.put(("done", None))

        self._worker = threading.Thread(target=worker, daemon=True)
        self._worker.start()

    def _start_batch(self) -> None:
        if self._running:
            return
        csv_file = Path(self.csv_path.get().strip())
        if not csv_file.is_file():
            messagebox.showerror("CSV", "Choose a valid CSV file.")
            return
        if not self._validate_config():
            return
        try:
            rows = read_payments(csv_file)
        except Exception as exc:
            messagebox.showerror("CSV", str(exc))
            return

        self._stop.clear()
        self._set_running(True)
        os.environ["BOT_PAUSE_SECONDS"] = str(float(self.step_delay.get() or 0))
        self._log(f"Batch run — {len(rows)} quote(s), {self.worker_count.get()} worker(s)")

        def worker() -> None:
            try:
                run(
                    csv_path=csv_file,
                    config_path=self.config_path.get().strip(),
                    output_path=self.output_path.get().strip(),
                    worker_count=int(self.worker_count.get()),
                    headless=bool(self.headless.get()),
                    step_delay_seconds=float(self.step_delay.get() or 0),
                    emit=lambda m: self._msg_q.put(("log", m)),
                    stop_event=self._stop,
                )
            except Exception as exc:
                self._msg_q.put(("log", f"ERROR: {exc}"))
            self._msg_q.put(("done", None))

        self._worker = threading.Thread(target=worker, daemon=True)
        self._worker.start()

    def _stop_run(self) -> None:
        self._stop.set()
        self._log("Stop requested — workers finish current quote then exit.")
        self.status.configure(text="Stopping…")

    def _poll(self) -> None:
        try:
            while True:
                kind, payload = self._msg_q.get_nowait()
                if kind == "log":
                    self._log(str(payload))
                elif kind == "single_done":
                    result = payload if isinstance(payload, dict) else {}
                    self._log(
                        f"Result: {result.get('quote_id')} | {result.get('status')} | "
                        f"{result.get('message')}"
                    )
                    self._set_running(False)
                elif kind == "done":
                    self._set_running(False)
                    self._log("Run finished.")
        except queue.Empty:
            pass
        self.root.after(150, self._poll)

    def _on_close(self) -> None:
        if self._running:
            if not messagebox.askyesno("Exit", "A run is active. Stop and exit?"):
                return
            self._stop.set()
        self.root.destroy()


def main() -> None:
    app = RemoveProcessedGUI()
    app.mainloop()


if __name__ == "__main__":
    main()
