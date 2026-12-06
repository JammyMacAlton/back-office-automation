"""Modern dark UI layout for PrivateCompany2 Combined Conversion 8.10 standalone GUI."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from bot_version import format_gui_deploy_label, format_gui_subtitle


THEME = {
    "bg": "#080c14",
    "surface": "#111827",
    "surface_alt": "#1a2236",
    "border": "#243049",
    "text": "#f8fafc",
    "muted": "#94a3b8",
    "accent": "#38bdf8",
    "accent_dim": "#0ea5e9",
    "success": "#10b981",
    "success_dim": "#059669",
    "warn": "#f59e0b",
    "error": "#f87171",
    "log_bg": "#0d1117",
    "log_fg": "#e6edf3",
    "header": "#0f172a",
}


def apply_ttk_theme(root: tk.Tk) -> ttk.Style:
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure(
        "Dark.Horizontal.TProgressbar",
        troughcolor=THEME["surface_alt"],
        background=THEME["accent"],
        bordercolor=THEME["border"],
        lightcolor=THEME["accent"],
        darkcolor=THEME["accent_dim"],
        thickness=10,
    )
    return style


def _card(parent, *, padx: int = 16, pady: int = 14):
    frame = tk.Frame(
        parent,
        bg=THEME["surface"],
        highlightbackground=THEME["border"],
        highlightthickness=1,
    )
    frame.pack(fill="x", pady=(0, 12))
    inner = tk.Frame(frame, bg=THEME["surface"])
    inner.pack(fill="both", expand=True, padx=padx, pady=pady)
    return inner


def _section_title(parent, text: str) -> None:
    tk.Label(
        parent,
        text=text,
        font=("Segoe UI", 11, "bold"),
        bg=THEME["surface"],
        fg=THEME["text"],
    ).pack(anchor="w", pady=(0, 10))


def _stat_tile(parent, title: str, var, accent: str):
    tile = tk.Frame(parent, bg=THEME["surface_alt"], highlightbackground=THEME["border"], highlightthickness=1)
    tk.Label(
        tile,
        text=title.upper(),
        font=("Segoe UI", 8, "bold"),
        bg=THEME["surface_alt"],
        fg=THEME["muted"],
    ).pack(anchor="w", padx=12, pady=(10, 0))
    tk.Label(
        tile,
        textvariable=var,
        font=("Segoe UI", 16, "bold"),
        bg=THEME["surface_alt"],
        fg=accent,
    ).pack(anchor="w", padx=12, pady=(2, 10))
    return tile


def _flat_btn(parent, text: str, command, *, primary: bool = False, small: bool = False):
    if primary:
        bg, fg, hover = THEME["accent"], THEME["bg"], THEME["accent_dim"]
    else:
        bg, fg, hover = THEME["surface_alt"], THEME["text"], THEME["border"]
    return tk.Button(
        parent,
        text=text,
        command=command,
        font=("Segoe UI", 9 if small else 10, "bold" if primary else "normal"),
        bg=bg,
        fg=fg,
        activebackground=hover,
        activeforeground=fg,
        relief="flat",
        bd=0,
        padx=14 if not small else 10,
        pady=8 if not small else 5,
        cursor="hand2",
        highlightthickness=0,
    )


def build_modern_ui(app) -> None:
    root = app.root
    root.title(f"PrivateCompany2 Combined Conversion — {format_gui_subtitle()}")
    root.geometry("980x860")
    root.minsize(880, 720)
    root.configure(bg=THEME["bg"])
    app.colors = THEME
    app._active_workers = 0
    app._system_poll_id = None
    apply_ttk_theme(root)

    header = tk.Frame(root, bg=THEME["header"], height=72)
    header.pack(fill="x")
    header.pack_propagate(False)
    head_inner = tk.Frame(header, bg=THEME["header"])
    head_inner.pack(fill="both", expand=True, padx=24, pady=14)
    tk.Label(
        head_inner,
        text="PrivateCompany2 Combined Conversion",
        font=("Segoe UI", 20, "bold"),
        bg=THEME["header"],
        fg=THEME["text"],
    ).pack(side="left")
    tk.Label(
        head_inner,
        text=format_gui_subtitle(),
        font=("Segoe UI", 11),
        bg=THEME["header"],
        fg=THEME["muted"],
    ).pack(side="left", padx=(16, 0), pady=(6, 0))

    main = tk.Frame(root, bg=THEME["bg"])
    main.pack(fill="both", expand=True, padx=20, pady=16)

    telem = _card(main, padx=14, pady=12)
    tk.Label(
        telem,
        text="System telemetry (live)",
        font=("Segoe UI", 10, "bold"),
        bg=THEME["surface"],
        fg=THEME["muted"],
    ).pack(anchor="w", pady=(0, 8))
    tiles = tk.Frame(telem, bg=THEME["surface"])
    tiles.pack(fill="x")
    for col in range(4):
        tiles.grid_columnconfigure(col, weight=1, uniform="t")
    app.stat_ram = tk.StringVar(value="—")
    app.stat_cpu = tk.StringVar(value="—")
    app.stat_chrome = tk.StringVar(value="—")
    app.stat_workers = tk.StringVar(value="—")
    _stat_tile(tiles, "RAM", app.stat_ram, THEME["accent"]).grid(row=0, column=0, sticky="nsew", padx=(0, 6))
    _stat_tile(tiles, "CPU", app.stat_cpu, THEME["success"]).grid(row=0, column=1, sticky="nsew", padx=6)
    _stat_tile(tiles, "Chrome", app.stat_chrome, THEME["warn"]).grid(row=0, column=2, sticky="nsew", padx=6)
    _stat_tile(tiles, "Workers", app.stat_workers, THEME["text"]).grid(row=0, column=3, sticky="nsew", padx=(6, 0))
    app.ram_var = tk.StringVar(value="")
    tk.Label(
        telem,
        textvariable=app.ram_var,
        font=("Segoe UI", 9),
        bg=THEME["surface"],
        fg=THEME["muted"],
        wraplength=900,
        justify="left",
    ).pack(anchor="w", pady=(10, 0))

    input_card = _card(main)
    _section_title(input_card, "Input CSV")
    row = tk.Frame(input_card, bg=THEME["surface"])
    row.pack(fill="x")
    row.grid_columnconfigure(0, weight=1)
    tk.Entry(
        row,
        textvariable=app.csv_path,
        font=("Consolas", 10),
        bg=THEME["surface_alt"],
        fg=THEME["text"],
        insertbackground=THEME["accent"],
        relief="flat",
        highlightthickness=1,
        highlightbackground=THEME["border"],
        highlightcolor=THEME["accent"],
    ).grid(row=0, column=0, sticky="ew", padx=(0, 8))
    btns = tk.Frame(row, bg=THEME["surface"])
    btns.grid(row=0, column=1, sticky="e")
    app._template_menu = tk.Menu(root, tearoff=0, bg=THEME["surface_alt"], fg=THEME["text"])
    for label, kind in (
        ("Auto policy template", "auto"),
        ("Home policy template", "home"),
        ("Mixed Auto + Home template", "mixed"),
    ):
        app._template_menu.add_command(label=label, command=lambda k=kind: app.use_sample_template(k))
    app._template_btn = _flat_btn(btns, "Use template ▾", app._show_template_menu, small=True)
    app._template_btn.pack(side="left", padx=(0, 6))
    _flat_btn(btns, "Browse", app.pick_csv, primary=True, small=True).pack(side="left")
    mode_row = tk.Frame(input_card, bg=THEME["surface"])
    mode_row.pack(fill="x", pady=(12, 0))
    tk.Label(mode_row, text="Detected mode", font=("Segoe UI", 9), bg=THEME["surface"], fg=THEME["muted"]).pack(side="left")
    tk.Label(
        mode_row,
        textvariable=app.mode_var,
        font=("Segoe UI", 10, "bold"),
        bg=THEME["surface_alt"],
        fg=THEME["accent"],
        padx=10,
        pady=4,
    ).pack(side="left", padx=(10, 0))

    opts = _card(main)
    _section_title(opts, "Run settings")
    for text, var in (
        ("Headless Chrome (recommended)", app.headless),
        ("Low-resource Chrome preset", app.low_resource),
    ):
        tk.Checkbutton(
            opts,
            text=text,
            variable=var,
            font=("Segoe UI", 10),
            bg=THEME["surface"],
            fg=THEME["text"],
            activebackground=THEME["surface"],
            activeforeground=THEME["text"],
            selectcolor=THEME["surface_alt"],
            highlightthickness=0,
        ).pack(anchor="w", pady=2)
    worker_row = tk.Frame(opts, bg=THEME["surface"])
    worker_row.pack(fill="x", pady=(10, 0))
    tk.Label(worker_row, text="Worker mode", font=("Segoe UI", 10, "bold"), bg=THEME["surface"], fg=THEME["text"]).pack(side="left")
    for label, value in (("RAM Efficiency", "ram_efficiency"), ("Manual", "manual")):
        tk.Radiobutton(
            worker_row,
            text=label,
            variable=app.worker_mode,
            value=value,
            font=("Segoe UI", 10),
            bg=THEME["surface"],
            fg=THEME["text"],
            activebackground=THEME["surface"],
            selectcolor=THEME["surface_alt"],
            highlightthickness=0,
        ).pack(side="left", padx=(12, 4))
    tk.Label(
        opts,
        text="Workers share one job queue — each Chrome instance pulls the next CSV row until done.",
        font=("Segoe UI", 9),
        bg=THEME["surface"],
        fg=THEME["muted"],
        wraplength=880,
        justify="left",
    ).pack(anchor="w", pady=(8, 0))
    spin_row = tk.Frame(opts, bg=THEME["surface"])
    spin_row.pack(fill="x", pady=(10, 0))
    tk.Label(spin_row, text="Max workers", font=("Segoe UI", 10), bg=THEME["surface"], fg=THEME["text"]).pack(side="left")
    rec = app._recommended_workers
    app.workers_spin = tk.Spinbox(
        spin_row,
        from_=1,
        to=max(1, rec),
        textvariable=app.workers,
        width=5,
        font=("Segoe UI", 10),
        bg=THEME["surface_alt"],
        fg=THEME["text"],
        relief="flat",
        highlightthickness=1,
        highlightbackground=THEME["border"],
    )
    app.workers_spin.pack(side="left", padx=(10, 8))
    tk.Label(
        spin_row,
        text=f"recommended ceiling {rec} on this PC",
        font=("Segoe UI", 9),
        bg=THEME["surface"],
        fg=THEME["muted"],
    ).pack(side="left")
    delay_row = tk.Frame(opts, bg=THEME["surface"])
    delay_row.pack(fill="x", pady=(8, 0))
    tk.Label(delay_row, text="Max step delay (s)", font=("Segoe UI", 10), bg=THEME["surface"], fg=THEME["text"]).pack(side="left")
    tk.Spinbox(
        delay_row,
        from_=0.5,
        to=5.0,
        increment=0.1,
        textvariable=app.max_step_delay,
        width=6,
        font=("Segoe UI", 10),
        bg=THEME["surface_alt"],
        fg=THEME["text"],
        relief="flat",
    ).pack(side="left", padx=(10, 0))

    actions = tk.Frame(main, bg=THEME["bg"])
    actions.pack(fill="x", pady=(0, 8))
    app.btn_run = _flat_btn(actions, "▶  Start processing", app.run_clicked, primary=True)
    app.btn_run.configure(bg=THEME["success"], activebackground=THEME["success_dim"], padx=28, pady=12)
    app.btn_run.pack(side="left")
    app.btn_pause = _flat_btn(actions, "Pause / Resume", app.toggle_pause)
    app.btn_pause.pack(side="left", padx=(10, 0))

    status = tk.Frame(main, bg=THEME["bg"])
    status.pack(fill="x")
    tk.Label(status, textvariable=app.counter_var, font=("Segoe UI", 10, "bold"), bg=THEME["bg"], fg=THEME["text"]).pack(anchor="w")
    tk.Label(status, textvariable=app.eta_var, font=("Segoe UI", 9), bg=THEME["bg"], fg=THEME["muted"]).pack(anchor="w", pady=(2, 6))
    app.progress = ttk.Progressbar(status, orient="horizontal", mode="determinate", style="Dark.Horizontal.TProgressbar")
    app.progress.pack(fill="x")

    log_outer = tk.Frame(main, bg=THEME["bg"])
    log_outer.pack(fill="both", expand=True, pady=(12, 0))
    tk.Label(log_outer, text="Activity log", font=("Segoe UI", 10, "bold"), bg=THEME["bg"], fg=THEME["text"]).pack(anchor="w", pady=(0, 6))
    log_container = tk.Frame(log_outer, bg=THEME["log_bg"], highlightbackground=THEME["border"], highlightthickness=1)
    log_container.pack(fill="both", expand=True)
    scrollbar = tk.Scrollbar(log_container)
    scrollbar.pack(side="right", fill="y")
    app.log_text = tk.Text(
        log_container,
        font=("Consolas", 10),
        bg=THEME["log_bg"],
        fg=THEME["log_fg"],
        relief="flat",
        bd=0,
        padx=12,
        pady=10,
        wrap="word",
        yscrollcommand=scrollbar.set,
        insertbackground=THEME["accent"],
        highlightthickness=0,
    )
    app.log_text.pack(side="left", fill="both", expand=True)
    scrollbar.config(command=app.log_text.yview)
    app.log_text.tag_config("success", foreground=THEME["success"])
    app.log_text.tag_config("error", foreground=THEME["error"])
    app.log_text.tag_config("warning", foreground=THEME["warn"])
    app.log_text.tag_config("info", foreground=THEME["accent"])
    deploy_label = format_gui_deploy_label()
    if deploy_label:
        tk.Label(
            root,
            text=deploy_label,
            font=("Segoe UI", 9),
            bg=THEME["bg"],
            fg=THEME["muted"],
        ).pack(side="bottom", anchor="e", padx=20, pady=(0, 8))

