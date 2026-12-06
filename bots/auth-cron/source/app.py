"""
Updated Auth Cron In Progress Bot — desktop UI with multi-worker orchestration.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime
from multiprocessing import Event, Process, Queue
from pathlib import Path

import customtkinter as ctk
from tkinter import filedialog, messagebox

from auth_core import (
    BASE_DIR,
    DEFAULT_CONFIG,
    DEFAULT_METHOD_SOURCE,
    DEFAULT_PAYMENT_TYPE,
    DEFAULT_RESULTS,
    METHOD_SOURCE_OPTIONS,
    PAYMENT_TYPE_OPTIONS,
    STATUS_LABELS,
    generate_template_csv,
    read_authorizations,
    split_into_chunks,
    summarize_results,
    write_results,
)
from email_notify import is_email_configured, load_email_settings, send_results_email
from twilio_notify import load_twilio_settings, send_completion_sms
from worker import auth_worker

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

COLORS = {
    "bg": "#080c14",
    "surface": "#111827",
    "surface_alt": "#1a2236",
    "border": "#243049",
    "text": "#f8fafc",
    "muted": "#94a3b8",
    "accent": "#0ea5e9",
    "accent_hover": "#38bdf8",
    "success": "#10b981",
    "error": "#dc2626",
    "warning": "#f59e0b",
    "skipped": "#64748b",
    "info": "#38bdf8",
}

STAT_CARDS = [
    ("total", "Total", COLORS["info"], "ALL"),
    ("processed", "Processed", COLORS["success"], "OK"),
    ("declined", "Declined", COLORS["warning"], "DEC"),
    ("skipped", "Skipped", COLORS["skipped"], "SKIP"),
    ("duplicate", "Duplicate", COLORS["info"], "DUP"),
    ("auth_error", "Auth Error", COLORS["error"], "AUTH"),
    ("error", "Errors", COLORS["error"], "ERR"),
]


class StatCard(ctk.CTkFrame):
    def __init__(self, master, key: str, title: str, accent: str, badge: str):
        super().__init__(
            master,
            fg_color=COLORS["surface"],
            corner_radius=16,
            border_width=1,
            border_color=COLORS["border"],
        )
        self.key = key
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=(14, 4))
        ctk.CTkLabel(
            top,
            text=badge,
            width=34,
            height=34,
            corner_radius=10,
            fg_color=accent,
            text_color=COLORS["bg"],
            font=ctk.CTkFont(size=11, weight="bold"),
        ).pack(side="left")
        ctk.CTkLabel(
            top,
            text=title,
            text_color=COLORS["muted"],
            font=ctk.CTkFont(size=13),
        ).pack(side="left", padx=(10, 0))
        self.value_label = ctk.CTkLabel(
            self,
            text="0",
            text_color=COLORS["text"],
            font=ctk.CTkFont(size=28, weight="bold"),
        )
        self.value_label.pack(anchor="w", padx=16, pady=(0, 14))

    def set_value(self, value: int | str) -> None:
        self.value_label.configure(text=str(value))


class WorkerCard(ctk.CTkFrame):
    def __init__(self, master, worker_id: int, total: int):
        super().__init__(
            master,
            fg_color=COLORS["surface_alt"],
            corner_radius=14,
            border_width=1,
            border_color=COLORS["border"],
        )
        self.worker_id = worker_id
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=14, pady=(12, 6))
        ctk.CTkLabel(
            header,
            text=f"Worker {worker_id}",
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color=COLORS["text"],
        ).pack(side="left")
        self.status_label = ctk.CTkLabel(
            header,
            text="Queued",
            font=ctk.CTkFont(size=12),
            text_color=COLORS["muted"],
        )
        self.status_label.pack(side="right")
        self.progress = ctk.CTkProgressBar(self, height=10, corner_radius=8)
        self.progress.pack(fill="x", padx=14, pady=(0, 6))
        self.progress.set(0)
        self.meta_label = ctk.CTkLabel(
            self,
            text=f"0 / {total} quotes",
            font=ctk.CTkFont(size=12),
            text_color=COLORS["muted"],
        )
        self.meta_label.pack(anchor="w", padx=14, pady=(0, 12))

    def update_state(self, processed: int, total: int, status: str, last_quote: str = "") -> None:
        total = max(total, 1)
        self.progress.set(processed / total)
        self.meta_label.configure(text=f"{processed} / {total} quotes")
        self.status_label.configure(text=status)
        if last_quote:
            self.status_label.configure(text=f"{status} · Quote {last_quote}")


class AuthCronApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("Updated Auth Cron In Progress Bot")
        self.geometry("1440x920")
        self.minsize(1180, 760)
        self.configure(fg_color=COLORS["bg"])

        self.csv_path = ctk.StringVar(value=str(BASE_DIR / "auth_cron_input.csv"))
        self.worker_count = ctk.IntVar(value=1)
        self.headless = ctk.BooleanVar(value=False)
        self.send_sms = ctk.BooleanVar(value=True)
        self.send_email = ctk.BooleanVar(value=True)
        self.step_delay = ctk.StringVar(value="0")
        self.payment_type = ctk.StringVar(value=DEFAULT_PAYMENT_TYPE)
        self.method_source = ctk.StringVar(value=DEFAULT_METHOD_SOURCE)

        self.processes: list[Process] = []
        self.stop_event: Event | None = None
        self.event_queue: Queue | None = None
        self.run_started_at: float | None = None
        self.all_results: list[dict] = []
        self.worker_totals: dict[int, int] = {}
        self.worker_processed: dict[int, int] = {}
        self.worker_cards: dict[int, WorkerCard] = {}
        self.stat_cards: dict[str, StatCard] = {}
        self.is_running = False
        self.total_jobs = 0
        self.workers_finished = 0

        self._build_layout()
        self._refresh_twilio_status()
        self._refresh_email_status()
        self._update_file_meta()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_layout(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        self._build_header()
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew", padx=24, pady=(0, 24))
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(3, weight=1)

        self._build_controls(body)
        self._build_stats(body)
        self._build_progress(body)
        self._build_tabs(body)

    def _build_header(self) -> None:
        header = ctk.CTkFrame(self, fg_color=COLORS["surface"], corner_radius=0, height=78)
        header.grid(row=0, column=0, sticky="ew")
        header.grid_propagate(False)

        title_wrap = ctk.CTkFrame(header, fg_color="transparent")
        title_wrap.pack(side="left", padx=24, pady=16)
        ctk.CTkLabel(
            title_wrap,
            text="Updated Auth Cron",
            font=ctk.CTkFont(size=26, weight="bold"),
            text_color=COLORS["accent"],
        ).pack(side="left")
        ctk.CTkLabel(
            title_wrap,
            text="In Progress",
            font=ctk.CTkFont(size=26, weight="bold"),
            text_color=COLORS["text"],
        ).pack(side="left", padx=(10, 0))

        right = ctk.CTkFrame(header, fg_color="transparent")
        right.pack(side="right", padx=24)
        self.run_state_badge = ctk.CTkLabel(
            right,
            text="● Idle",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=COLORS["muted"],
        )
        self.run_state_badge.pack(side="right", padx=(16, 0))
        self.twilio_badge = ctk.CTkLabel(
            right,
            text="Twilio: checking...",
            font=ctk.CTkFont(size=13),
            text_color=COLORS["muted"],
        )
        self.twilio_badge.pack(side="right")
        self.email_badge = ctk.CTkLabel(
            right,
            text="Email: checking...",
            font=ctk.CTkFont(size=13),
            text_color=COLORS["muted"],
        )
        self.email_badge.pack(side="right", padx=(0, 16))

    def _build_controls(self, parent) -> None:
        panel = ctk.CTkFrame(
            parent,
            fg_color=COLORS["surface"],
            corner_radius=18,
            border_width=1,
            border_color=COLORS["border"],
        )
        panel.grid(row=0, column=0, sticky="ew", pady=(0, 16))
        panel.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            panel,
            text="Run Configuration",
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color=COLORS["text"],
        ).grid(row=0, column=0, columnspan=4, sticky="w", padx=18, pady=(16, 10))

        ctk.CTkLabel(panel, text="CSV File", text_color=COLORS["muted"]).grid(
            row=1, column=0, sticky="w", padx=18, pady=8
        )
        file_row = ctk.CTkFrame(panel, fg_color="transparent")
        file_row.grid(row=1, column=1, columnspan=2, sticky="ew", padx=(0, 12), pady=8)
        file_row.grid_columnconfigure(0, weight=1)
        ctk.CTkEntry(file_row, textvariable=self.csv_path, height=40).grid(row=0, column=0, sticky="ew")
        ctk.CTkButton(
            file_row,
            text="Browse",
            width=100,
            height=40,
            fg_color=COLORS["surface_alt"],
            hover_color=COLORS["border"],
            command=self._browse_csv,
        ).grid(row=0, column=1, padx=(10, 0))
        ctk.CTkButton(
            file_row,
            text="Template",
            width=100,
            height=40,
            fg_color=COLORS["surface_alt"],
            hover_color=COLORS["border"],
            command=self._generate_template,
        ).grid(row=0, column=2, padx=(10, 0))

        ctk.CTkLabel(panel, text="Workers", text_color=COLORS["muted"]).grid(
            row=2, column=0, sticky="w", padx=18, pady=8
        )
        worker_row = ctk.CTkFrame(panel, fg_color="transparent")
        worker_row.grid(row=2, column=1, sticky="w", pady=8)
        self.worker_slider = ctk.CTkSlider(
            worker_row,
            from_=1,
            to=12,
            number_of_steps=11,
            width=220,
            command=self._on_worker_slider,
        )
        self.worker_slider.set(1)
        self.worker_slider.pack(side="left")
        self.worker_value_label = ctk.CTkLabel(
            worker_row,
            text="1 worker",
            width=90,
            text_color=COLORS["text"],
            font=ctk.CTkFont(size=14, weight="bold"),
        )
        self.worker_value_label.pack(side="left", padx=(12, 0))

        ctk.CTkLabel(panel, text="Payment Type", text_color=COLORS["muted"]).grid(
            row=3, column=0, sticky="w", padx=18, pady=8
        )
        payment_values = [v for v in PAYMENT_TYPE_OPTIONS if v]
        self.payment_type_menu = ctk.CTkOptionMenu(
            panel,
            values=payment_values,
            variable=self.payment_type,
            width=260,
            height=36,
            fg_color=COLORS["surface_alt"],
            button_color=COLORS["border"],
            button_hover_color=COLORS["accent"],
        )
        self.payment_type_menu.grid(row=3, column=1, sticky="w", pady=8)

        ctk.CTkLabel(panel, text="Method Source", text_color=COLORS["muted"]).grid(
            row=4, column=0, sticky="w", padx=18, pady=8
        )
        self.method_source_menu = ctk.CTkOptionMenu(
            panel,
            values=list(METHOD_SOURCE_OPTIONS),
            variable=self.method_source,
            width=260,
            height=36,
            fg_color=COLORS["surface_alt"],
            button_color=COLORS["border"],
            button_hover_color=COLORS["accent"],
        )
        self.method_source_menu.grid(row=4, column=1, sticky="w", pady=8)
        ctk.CTkLabel(
            panel,
            text="Credit Card or Paper Check (from original Auth Cron)",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(size=12),
        ).grid(row=4, column=2, sticky="w", padx=12, pady=8)

        options_row = ctk.CTkFrame(panel, fg_color="transparent")
        options_row.grid(row=5, column=2, sticky="w", padx=12, pady=8)
        ctk.CTkCheckBox(
            options_row,
            text="Headless browsers",
            variable=self.headless,
            text_color=COLORS["muted"],
        ).pack(side="left", padx=(0, 18))
        ctk.CTkCheckBox(
            options_row,
            text="Text results via Twilio",
            variable=self.send_sms,
            text_color=COLORS["muted"],
        ).pack(side="left", padx=(0, 18))
        ctk.CTkCheckBox(
            options_row,
            text="Email results CSV",
            variable=self.send_email,
            text_color=COLORS["muted"],
        ).pack(side="left")

        ctk.CTkLabel(panel, text="Step delay", text_color=COLORS["muted"]).grid(
            row=6, column=0, sticky="w", padx=18, pady=8
        )
        delay_row = ctk.CTkFrame(panel, fg_color="transparent")
        delay_row.grid(row=6, column=1, columnspan=2, sticky="w", pady=8)
        ctk.CTkEntry(delay_row, textvariable=self.step_delay, width=90, height=40).pack(side="left")
        ctk.CTkLabel(
            delay_row,
            text="seconds between browser actions (0 = fastest)",
            text_color=COLORS["muted"],
        ).pack(side="left", padx=(12, 0))

        self.file_meta_label = ctk.CTkLabel(
            panel,
            text="Select a CSV to preview chunk sizes",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(size=12),
        )
        self.file_meta_label.grid(row=7, column=0, columnspan=3, sticky="w", padx=18, pady=(4, 8))

        button_row = ctk.CTkFrame(panel, fg_color="transparent")
        button_row.grid(row=8, column=0, columnspan=3, sticky="ew", padx=18, pady=(8, 16))
        self.start_button = ctk.CTkButton(
            button_row,
            text="Start Auth Run",
            height=44,
            width=180,
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            font=ctk.CTkFont(size=15, weight="bold"),
            command=self._start_run,
        )
        self.start_button.pack(side="left")
        self.stop_button = ctk.CTkButton(
            button_row,
            text="Stop",
            height=44,
            width=120,
            fg_color=COLORS["error"],
            hover_color="#b91c1c",
            state="disabled",
            command=self._stop_run,
        )
        self.stop_button.pack(side="left", padx=(12, 0))

    def _build_stats(self, parent) -> None:
        stats = ctk.CTkFrame(parent, fg_color="transparent")
        stats.grid(row=1, column=0, sticky="ew", pady=(0, 16))
        for col in range(len(STAT_CARDS)):
            stats.grid_columnconfigure(col, weight=1)
        for col, (key, title, accent, badge) in enumerate(STAT_CARDS):
            card = StatCard(stats, key, title, accent, badge)
            card.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 8, 0))
            self.stat_cards[key] = card

    def _build_progress(self, parent) -> None:
        progress_panel = ctk.CTkFrame(
            parent,
            fg_color=COLORS["surface"],
            corner_radius=18,
            border_width=1,
            border_color=COLORS["border"],
        )
        progress_panel.grid(row=2, column=0, sticky="ew", pady=(0, 16))
        top = ctk.CTkFrame(progress_panel, fg_color="transparent")
        top.pack(fill="x", padx=18, pady=(16, 8))
        ctk.CTkLabel(
            top,
            text="Overall Progress",
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color=COLORS["text"],
        ).pack(side="left")
        self.elapsed_label = ctk.CTkLabel(
            top,
            text="00:00:00",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=COLORS["accent"],
        )
        self.elapsed_label.pack(side="right")
        self.overall_progress = ctk.CTkProgressBar(progress_panel, height=14, corner_radius=8)
        self.overall_progress.pack(fill="x", padx=18, pady=(0, 8))
        self.overall_progress.set(0)
        self.progress_meta = ctk.CTkLabel(
            progress_panel,
            text="0 of 0 quotes complete",
            text_color=COLORS["muted"],
            font=ctk.CTkFont(size=12),
        )
        self.progress_meta.pack(anchor="w", padx=18, pady=(0, 4))
        self.summary_meta = ctk.CTkLabel(
            progress_panel,
            text="Processed: 0 · Declined: 0 · Skipped: 0 · Errors: 0",
            text_color=COLORS["text"],
            font=ctk.CTkFont(size=13, weight="bold"),
        )
        self.summary_meta.pack(anchor="w", padx=18, pady=(0, 16))

    def _build_tabs(self, parent) -> None:
        self.tabs = ctk.CTkTabview(
            parent,
            fg_color=COLORS["surface"],
            segmented_button_fg_color=COLORS["surface_alt"],
            segmented_button_selected_color=COLORS["accent"],
            corner_radius=18,
        )
        self.tabs.grid(row=3, column=0, sticky="nsew")
        self.tabs.add("Workers")
        self.tabs.add("Live Feed")
        self.tabs.add("Results")

        self.workers_frame = ctk.CTkScrollableFrame(
            self.tabs.tab("Workers"),
            fg_color="transparent",
        )
        self.workers_frame.pack(fill="both", expand=True, padx=8, pady=8)
        for col in range(2):
            self.workers_frame.grid_columnconfigure(col, weight=1)

        self.feed_box = ctk.CTkTextbox(
            self.tabs.tab("Live Feed"),
            font=ctk.CTkFont(family="Consolas", size=13),
            fg_color=COLORS["surface_alt"],
            text_color=COLORS["text"],
            wrap="word",
        )
        self.feed_box.pack(fill="both", expand=True, padx=8, pady=8)

        self.results_box = ctk.CTkTextbox(
            self.tabs.tab("Results"),
            font=ctk.CTkFont(family="Consolas", size=13),
            fg_color=COLORS["surface_alt"],
            text_color=COLORS["text"],
            wrap="none",
        )
        self.results_box.pack(fill="both", expand=True, padx=8, pady=8)

    def _browse_csv(self) -> None:
        path = filedialog.askopenfilename(
            title="Select Auth Cron CSV",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if path:
            self.csv_path.set(path)
            self._update_file_meta()

    def _generate_template(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Save CSV template",
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv")],
            initialdir=str(BASE_DIR),
            initialfile="auth_cron_template.csv",
        )
        if not path:
            return
        try:
            saved = generate_template_csv(Path(path))
            self.csv_path.set(str(saved))
            self._update_file_meta()
            messagebox.showinfo(
                "Template Created",
                f"Template saved to:\n{saved}\n\n"
                "Columns: Quote ID, Policy No, Amount\n"
                "Replace the sample row with your authorization batch.",
            )
        except Exception as exc:
            messagebox.showerror("Template Error", str(exc))

    def _on_worker_slider(self, value: float) -> None:
        count = int(round(value))
        self.worker_count.set(count)
        label = "worker" if count == 1 else "workers"
        self.worker_value_label.configure(text=f"{count} {label}")
        self._update_file_meta()

    def _update_file_meta(self) -> None:
        try:
            rows = read_authorizations(Path(self.csv_path.get()))
            workers = self.worker_count.get()
            chunks = split_into_chunks(rows, workers)
            sizes = ", ".join(str(len(chunk)) for chunk in chunks)
            self.file_meta_label.configure(
                text=f"{len(rows)} quotes ready · split across {len(chunks)} workers ({sizes})"
            )
        except Exception as exc:
            self.file_meta_label.configure(text=str(exc))

    def _refresh_twilio_status(self) -> None:
        try:
            settings = load_twilio_settings(DEFAULT_CONFIG)
            notify_phones = settings.get("notify_phones", [])
            if all(settings[k] for k in ("account_sid", "auth_token", "from_number")) and notify_phones:
                count = len(notify_phones)
                label = f"{count} recipient" if count == 1 else f"{count} recipients"
                self.twilio_badge.configure(text=f"Twilio ready · {label}", text_color=COLORS["success"])
            elif settings["account_sid"] and settings["auth_token"] and settings["from_number"]:
                self.twilio_badge.configure(
                    text="Twilio ready · set notify_phones in config",
                    text_color=COLORS["warning"],
                )
            else:
                self.twilio_badge.configure(text="Twilio not configured", text_color=COLORS["error"])
        except Exception:
            self.twilio_badge.configure(text="Twilio not configured", text_color=COLORS["error"])

    def _refresh_email_status(self) -> None:
        try:
            settings = load_email_settings(DEFAULT_CONFIG)
            if is_email_configured(settings):
                count = len(settings["to_emails"])
                label = f"{count} recipient" if count == 1 else f"{count} recipients"
                self.email_badge.configure(text=f"Email ready · {label}", text_color=COLORS["success"])
            elif settings.get("enabled"):
                self.email_badge.configure(
                    text="Email enabled · finish SMTP setup in config",
                    text_color=COLORS["warning"],
                )
            else:
                self.email_badge.configure(text="Email disabled", text_color=COLORS["muted"])
        except Exception:
            self.email_badge.configure(text="Email not configured", text_color=COLORS["muted"])

    def _append_feed(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.feed_box.insert("end", f"[{stamp}] {message}\n")
        self.feed_box.see("end")

    def _refresh_results_table(self) -> None:
        self.results_box.delete("1.0", "end")
        header = (
            f"{'Worker':<8}{'Quote':<12}{'Policy':<16}{'Amount':<10}"
            f"{'Status':<12}{'Message'}\n"
        )
        self.results_box.insert("end", header)
        self.results_box.insert("end", "-" * 110 + "\n")
        for row in self.all_results:
            msg = (row.get("message", "") or "").replace("\n", " ")[:70]
            line = (
                f"{row.get('worker_id', '-'):<8}"
                f"{row.get('quote_id', ''):<12}"
                f"{str(row.get('policy_no', ''))[:15]:<16}"
                f"{row.get('amount', ''):<10}"
                f"{STATUS_LABELS.get(row.get('status', 'error'), row.get('status', '')):<12}"
                f"{msg}\n"
            )
            self.results_box.insert("end", line)

    def _update_stats(self) -> None:
        stats = summarize_results(self.all_results)
        for key, _, _, _ in STAT_CARDS:
            if key == "total":
                self.stat_cards[key].set_value(stats.get("total", 0))
            else:
                self.stat_cards[key].set_value(stats.get(key, 0))

        processed = len(self.all_results)
        self.overall_progress.set(processed / self.total_jobs if self.total_jobs else 0)
        self.progress_meta.configure(text=f"{processed} of {self.total_jobs} quotes complete")
        self.summary_meta.configure(
            text=(
                f"Processed: {stats.get('processed', 0)} · "
                f"Declined: {stats.get('declined', 0)} · "
                f"Skipped: {stats.get('skipped', 0)} · "
                f"Errors: {stats.get('error', 0) + stats.get('auth_error', 0)}"
            )
        )

    def _parse_step_delay(self) -> float:
        raw = self.step_delay.get().strip()
        if not raw:
            return 0.0
        try:
            value = float(raw)
        except ValueError as exc:
            raise ValueError("Step delay must be a number (e.g. 0, 1, 2.5).") from exc
        if value < 0:
            raise ValueError("Step delay cannot be negative.")
        return value

    def _start_run(self) -> None:
        if self.is_running:
            return
        try:
            step_delay_seconds = self._parse_step_delay()
        except ValueError as exc:
            messagebox.showerror("Step Delay", str(exc))
            return
        try:
            rows = read_authorizations(Path(self.csv_path.get()))
        except Exception as exc:
            messagebox.showerror("CSV Error", str(exc))
            return

        try:
            load_config_check = DEFAULT_CONFIG
            from auth_core import load_config

            load_config(load_config_check)
        except Exception as exc:
            messagebox.showerror(
                "Config Error",
                f"{exc}\n\nFill [login] username/password in Config.txt "
                "(copy from Auth Cron\\dist\\config.txt).",
            )
            return

        worker_total = min(self.worker_count.get(), len(rows))
        chunks = split_into_chunks(rows, worker_total)
        runs_dir = BASE_DIR / "runs" / datetime.now().strftime("%Y%m%d_%H%M%S")
        runs_dir.mkdir(parents=True, exist_ok=True)

        self.is_running = True
        self.all_results = []
        self.worker_totals = {}
        self.worker_processed = {}
        self.worker_cards = {}
        self.workers_finished = 0
        self.total_jobs = len(rows)
        self.run_started_at = time.time()
        self.stop_event = Event()
        self.event_queue = Queue()
        self.processes = []

        for child in self.workers_frame.winfo_children():
            child.destroy()

        self.feed_box.delete("1.0", "end")
        self.results_box.delete("1.0", "end")
        self.overall_progress.set(0)
        self.run_state_badge.configure(text="● Running", text_color=COLORS["success"])
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self._append_feed(
            f"Starting run with {len(chunks)} workers and {len(rows)} quotes · "
            f"{self.payment_type.get()} / {self.method_source.get()}."
            + (f" Step delay: {step_delay_seconds}s." if step_delay_seconds else "")
        )

        for index, chunk in enumerate(chunks, start=1):
            self.worker_totals[index] = len(chunk)
            self.worker_processed[index] = 0
            card = WorkerCard(self.workers_frame, index, len(chunk))
            row, col = divmod(index - 1, 2)
            card.grid(row=row, column=col, sticky="nsew", padx=8, pady=8)
            self.worker_cards[index] = card

            process = Process(
                target=auth_worker,
                args=(
                    index,
                    chunk,
                    str(DEFAULT_CONFIG),
                    self.headless.get(),
                    str(runs_dir),
                    self.event_queue,
                    self.stop_event,
                    step_delay_seconds,
                    self.payment_type.get(),
                    self.method_source.get(),
                ),
                daemon=True,
            )
            process.start()
            self.processes.append(process)

        self._update_stats()
        self._poll_events()
        self._tick_elapsed()

    def _stop_run(self) -> None:
        if self.stop_event is not None:
            self.stop_event.set()
        self._append_feed("Stop requested. Workers will finish the current quote and exit.")
        self.run_state_badge.configure(text="● Stopping", text_color=COLORS["warning"])
        self.stop_button.configure(state="disabled")

    def _poll_events(self) -> None:
        if not self.is_running or self.event_queue is None:
            return

        while True:
            try:
                event = self.event_queue.get_nowait()
            except Exception:
                break
            self._handle_event(event)

        alive = any(process.is_alive() for process in self.processes)
        if alive:
            self.after(300, self._poll_events)
        else:
            self._finish_run()

    def _handle_event(self, event: dict) -> None:
        event_type = event.get("type")
        worker_id = event.get("worker_id")

        if event_type == "worker_started":
            total = event.get("total", 0)
            self.worker_totals[worker_id] = total
            if worker_id in self.worker_cards:
                self.worker_cards[worker_id].update_state(0, total, "Running")
            self._append_feed(f"Worker {worker_id} started ({total} quotes).")

        elif event_type == "result":
            result = event["result"]
            self.all_results.append(result)
            processed = event.get("index", 0)
            total = event.get("total", 0)
            self.worker_processed[worker_id] = processed
            if worker_id in self.worker_cards:
                self.worker_cards[worker_id].update_state(
                    processed,
                    total,
                    STATUS_LABELS.get(result.get("status", "error"), "Error"),
                    result.get("quote_id", ""),
                )
            status_label = STATUS_LABELS.get(result.get("status", "error"), "Error")
            self._append_feed(
                f"Worker {worker_id} · Quote {result.get('quote_id')} · "
                f"{result.get('policy_no')} · ${result.get('amount')} · {status_label}"
            )
            self._update_stats()
            self._refresh_results_table()
            self._write_combined_results()

        elif event_type in {"worker_done", "worker_stopped", "worker_error"}:
            self.workers_finished += 1
            status = {
                "worker_done": "Complete",
                "worker_stopped": "Stopped",
                "worker_error": "Failed",
            }[event_type]
            processed = event.get("processed", self.worker_processed.get(worker_id, 0))
            total = self.worker_totals.get(worker_id, 1)
            if worker_id in self.worker_cards:
                self.worker_cards[worker_id].update_state(processed, total, status)
            if event_type == "worker_error":
                self._append_feed(f"Worker {worker_id} error: {event.get('error')}")
            else:
                self._append_feed(f"Worker {worker_id} {status.lower()} ({processed}/{total}).")

    def _write_combined_results(self) -> None:
        write_results(self.all_results, DEFAULT_RESULTS)

    def _finish_run(self) -> None:
        self.is_running = False
        elapsed = time.time() - (self.run_started_at or time.time())
        self.run_state_badge.configure(text="● Complete", text_color=COLORS["info"])
        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        self._write_combined_results()
        self._update_stats()
        self._append_feed(f"Run complete in {self._format_elapsed(elapsed)}.")

        if self.send_sms.get():
            threading.Thread(target=self._send_sms_thread, args=(elapsed,), daemon=True).start()
        if self.send_email.get():
            threading.Thread(target=self._send_email_thread, args=(elapsed,), daemon=True).start()

    def _send_email_thread(self, elapsed: float) -> None:
        try:
            recipient = send_results_email(
                DEFAULT_RESULTS,
                self.all_results,
                elapsed,
                len(self.worker_cards) or 1,
                DEFAULT_CONFIG,
            )
            self.after(
                0,
                lambda r=recipient: self._append_feed(f"Results CSV emailed to {r} (and other recipients)."),
            )
        except Exception as exc:
            self.after(0, lambda msg=str(exc): self._append_feed(f"Email failed: {msg}"))

    def _send_sms_thread(self, elapsed: float) -> None:
        try:
            sids = send_completion_sms(
                self.all_results,
                elapsed,
                len(self.worker_cards) or 1,
                DEFAULT_CONFIG,
            )
            count = len(sids)
            self.after(
                0,
                lambda c=count: self._append_feed(f"Twilio summary sent to {c} number(s)."),
            )
        except Exception as exc:
            self.after(0, lambda msg=str(exc): self._append_feed(f"Twilio SMS failed: {msg}"))

    def _tick_elapsed(self) -> None:
        if self.is_running and self.run_started_at is not None:
            elapsed = time.time() - self.run_started_at
            self.elapsed_label.configure(text=self._format_elapsed(elapsed))
            self.after(1000, self._tick_elapsed)

    @staticmethod
    def _format_elapsed(seconds: float) -> str:
        total = int(seconds)
        hours, rem = divmod(total, 3600)
        minutes, secs = divmod(rem, 60)
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"

    def _on_close(self) -> None:
        if self.is_running:
            if not messagebox.askyesno("Exit", "An Auth Cron run is active. Stop workers and exit?"):
                return
            if self.stop_event is not None:
                self.stop_event.set()
            for process in self.processes:
                process.join(timeout=2)
                if process.is_alive():
                    process.terminate()
        self.destroy()


def main() -> None:
    app = AuthCronApp()
    app.mainloop()


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    main()
