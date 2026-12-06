#!/usr/bin/env python3
"""
PC2 Cron Chain - control panel v2 (tkinter, stdlib only). Redesign 2026-10-12 (Owner).

Simplified 2026-10-12 (Owner: "messy, not intuitive"):
Header: Practice/LIVE pill + one big plain sentence + one progress bar (% and time left).
Buttons: two big ones (Refresh Workbook, Start Chain); small Pause/Skip/Stop only while running; More menu.
Steps: five rows (Refresh workbook, PrivateCompany2 Cron bot, Auth Inhouse Cron bot, Auth Cron bot, LIST_ID_A Delinquent Dialer);
refresh shows only its current part. Finish card = simple table of list counts. Dark colorful live log below.
Controls only ever create flag files in state/ (checked by chain.py BETWEEN steps) or start chain.py.
2026-10-15: an ON-DEMAND dialer button (Delinquent Dialer -> dialer list LIST_ID_A). Separate from Start Chain,
never scheduled. Each: 'Refresh sheets first?' card -> export + checks -> a confirmation card with the counts -> upload STUB that
only logs WOULD UPLOAD (the real PrivateCompany7 upload is not built). The panel only writes state/dialer_confirm.json for that card.
The panel never touches Excel or Chrome and never closes the workbook.
"""
from __future__ import annotations

import getpass
import json
import re
import os
import shutil
import socket
import subprocess
import sys
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import messagebox

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "config.json"
STATUS = ROOT / "chain_status.json"
DEMO = "--status" in sys.argv  # preview mode: read a demo status file, all buttons disabled
if DEMO:
    STATUS = Path(sys.argv[sys.argv.index("--status") + 1]).resolve()
DIALER_STATUS = ROOT / "dialer_status.json"
STATE = ROOT / "state"
EXPORTS = ROOT / "exports"
PAUSE_FLAG = STATE / "pause.flag"
SKIP_FLAG = STATE / "skip.flag"
STOP_FLAG = STATE / "stop.flag"
OVERRIDE_ONCE = STATE / "override_once.json"
CONFIRM_REQ = STATE / "dialer_confirm_request.json"
CONFIRM_RESP = STATE / "dialer_confirm.json"
RUNNING_FILE = STATE / "chain.running"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
REFRESH_LOGS = ROOT.parent / "PC2 Sheet Refresh Bot" / "logs"

REFRESH_SUBS = [
    ("downloads", "Download all sources"),
    ("bob", "BOB: paste from PrivateCompany6"),
    ("bob_tag", "BOB: AX = PrivateCompany2"),
    ("privatecompany3", "PrivateCompany3BOB: paste export"),
    ("privatecompany3_tag", "PrivateCompany3BOB: BT = PrivateCompany3"),
    ("inception", "Inception Sales"),
    ("pc2trans", "PC2 Trans"),
    ("privatecompany8", "PrivateCompany8 Trans"),
    ("schedule", "PC2 Schedule"),
    ("sync", "Sync formulas + tag check"),
    ("final_save", "Recalc + Save (stays open)"),
]
SHEET_NAMES = {"bob": "BOB", "privatecompany3": "PrivateCompany3BOB", "inception": "Inception Sales", "pc2trans": "PC2 Trans",
               "privatecompany8": "PrivateCompany8 Trans", "schedule": "PC2 Schedule"}

BG, CARD, FG, MUTED, LINE = "#0f1117", "#181b24", "#eef0f5", "#8b90a0", "#262a36"
# the only 3 accent colors: blue = working/primary, green = done, red = failed/LIVE (amber kept for practice only)
BLUE, GREEN, RED, AMBER = "#3b82f6", "#22c55e", "#ef4444", "#f5a524"
SLATE = "#334155"  # secondary buttons (the on-demand dialers)
VIOLET = "#7c3aed"  # the Weekend Chain button (weekend.py, a separate profile)
UI, UIB = "Segoe UI", "Segoe UI Semibold"
TOP_STEPS = [  # (key, label) - the five rows Owner sees
    ("refresh", "Refresh workbook"),
    ("privatecompany2", "PrivateCompany2 Cron bot"),
    ("auth_inhouse", "Auth Inhouse Cron bot"),
    ("auth_cron", "Auth Cron bot"),
    ("dialer", "On-demand dialer"),
]


def group_of(step_id: str) -> str:
    s = step_id.lower()
    if s.endswith("_refresh") or s.startswith("refresh"):
        return "refresh"
    if "dialer" in s or "delinquent" in s:
        return "dialer"
    if "inhouse" in s:
        return "auth_inhouse"
    if "privatecompany2" in s:
        return "privatecompany2"
    if "auth" in s:
        return "auth_cron"
    return "refresh"

MARK = {  # status -> (symbol, color, word)
    "pending": ("\u25cb", "#6b7280", "waiting"),
    "running": ("\u25b6", "#3b82f6", "now"),
    "pass": ("\u2714", "#22c55e", "done"),
    "fail": ("\u2716", "#ef4444", "failed"),
    "skipped": ("\u2013", "#6b7280", "skipped"),
    "dry": ("\u2714", "#22c55e", "done (practice)"),
    "simulated": ("\u2714", "#22c55e", "done (practice)"),
    "test": ("\u2714", "#22c55e", "done (test)"),
}


def bot_progress(path: str | None, total_hint: int | None = None) -> str:
    """Live loan progress written by bot_job_runner.py (read-only)."""
    if not path:
        return ""
    d = read_json(Path(path))
    if not d:
        return "Bot starting - no loans finished yet"
    done, total = int(d.get("done") or 0), int(d.get("total") or total_hint or 0)
    pct = (done * 100 // total) if total else 0
    bar = "\u2588" * (pct // 10) + "\u2591" * (10 - pct // 10)
    lines = [f"{bar}  {done:,} / {total:,} loans ({pct}%)" if total else f"{done:,} loans done"]
    cnt = {k: v for k, v in (d.get("counters") or {}).items()
           if k not in ("Total", "Attempted", "Remaining") and isinstance(v, (int, float)) and v}
    sts = cnt or d.get("statuses") or {}
    if sts:
        lines.append("  ".join(f"{k} {v:,}" for k, v in sorted(sts.items(), key=lambda kv: -kv[1])[:4])[:90])
    if d.get("last_loan"):
        lines.append(f"Last: {d['last_loan']} ({d.get('last_status', '')})"[:90])
    upd = d.get("updated")
    if upd:
        try:
            age = (datetime.now() - datetime.fromisoformat(upd)).total_seconds()
            if age > 300:
                lines.append(f"No new loan for {int(age // 60)} min")
        except ValueError:
            pass
    return "\n".join(lines)


def refresh_progress(since_iso: str | None) -> tuple[str, list[str]]:
    """Live progress of the PC2 Sheet Refresh run (read-only tail of its newest run_*.log)."""
    try:
        logs = sorted(REFRESH_LOGS.glob("run_*.log"), key=lambda q: q.stat().st_mtime)
        if not logs:
            return "", []
        lp = logs[-1]
        if since_iso:
            try:
                if lp.stat().st_mtime < datetime.fromisoformat(since_iso).timestamp() - 5:
                    return "", []
            except ValueError:
                pass
        with open(lp, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 60000))
            lines = fh.read().decode("utf-8", errors="replace").splitlines()
        stage = next((ln.split("===")[1].strip() for ln in reversed(lines) if ln.count("===") >= 2), "")
        return stage, lines[-60:]
    except OSError:
        return "", []


def dialer_lock(dialer_id: str) -> dict | None:
    """Today's once-a-day upload lock (state/dialer_uploaded_<id>_YYYYMMDD.json), written by chain.py only after a
    confirmed-successful LIVE upload. Practice runs never write it. None = not locked."""
    f = STATE / f"dialer_uploaded_{dialer_id}_{datetime.now():%Y%m%d}.json"
    if not f.exists():
        return None
    return read_json(f) or {"uploaded_at": None}


def is_owner() -> bool:
    host = (os.environ.get("COMPUTERNAME") or socket.gethostname() or "").upper()
    user = os.environ.get("USERNAME") or getpass.getuser() or ""
    return host == "HUB-PC" and user.lower() == "<user>"


def read_json(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def hhmm(iso: str | None) -> str:
    if not iso:
        return "--:--"
    try:
        return datetime.fromisoformat(iso).strftime("%I:%M %p").lstrip("0")
    except ValueError:
        return iso


def elapsed(iso: str | None) -> str:
    try:
        s = int((datetime.now() - datetime.fromisoformat(str(iso))).total_seconds())
    except Exception:  # noqa: BLE001
        return ""
    h, r = divmod(max(0, s), 3600)
    m, s = divmod(r, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m {s:02d}s"


def aggregate(steps: list[dict]) -> dict:
    """Combine a card's sub-steps into one state + text."""
    if not steps:
        return {"state": "waiting"}
    sts = [s.get("status") for s in steps]
    if "fail" in sts:
        state = "fail"
    elif "running" in sts:
        state = "running"
    elif "test" in sts:
        state = "test"
    elif any(x in ("dry", "simulated") for x in sts):
        state = "dry"
    elif all(x == "skipped" for x in sts):
        state = "skipped"
    elif all(x in ("pass", "skipped") for x in sts):
        state = "pass"
    else:
        state = "running" if any(x in ("pass",) for x in sts) else "waiting"
    started = next((s.get("started") for s in steps if s.get("started")), None)
    finished = steps[-1].get("finished") if state in ("pass", "fail", "dry", "test", "skipped") else None
    rows = next((s.get("rows") for s in steps if s.get("rows") is not None), None)
    rejected = next((s.get("rejected") for s in steps if s.get("rejected") is not None), None)
    counts = next((s.get("result", {}).get("counters") for s in steps if isinstance(s.get("result"), dict)), None)
    detail = next((s.get("detail") for s in reversed(steps) if s.get("status") == "fail" and s.get("detail")), "") \
        or next((s.get("detail") for s in reversed(steps) if s.get("detail")), "")
    return {"state": state, "started": started, "finished": finished, "rows": rows, "rejected": rejected,
            "counts": counts, "detail": detail}


def dur(st: dict) -> str:
    a, b = st.get("started"), st.get("finished")
    if not a:
        return ""
    try:
        e = (datetime.fromisoformat(b) if b else datetime.now()) - datetime.fromisoformat(a)
    except ValueError:
        return ""
    s = int(e.total_seconds())
    m, s = divmod(max(0, s), 60)
    h, m = divmod(m, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m{s:02d}s"


def fmt_secs(s) -> str:
    if s is None:
        return "--"
    s = int(s)
    h, r = divmod(s, 3600)
    m, _ = divmod(r, 60)
    return f"~{h}h {m:02d}m" if h else f"~{max(1, m)} min"


def default_plan(cfg: dict) -> list[dict]:
    """Same plan chain.py builds, so the list is visible before anything starts."""
    plan = []
    extras = (cfg.get("main_chain") or {}).get("steps") or {}   # 2026-10-19: main chain names / labels (Auth Inhouse vs Auth Cron)
    for step in cfg.get("chain") or []:
        name = (cfg.get("bots") or {}).get(step.get("bot"), {}).get("name", step.get("bot"))
        x = extras.get(step.get("id")) or {}
        if x.get("name") and x["name"] != name:
            name = f"{x['name']} ({name} bot)"
        practice = "" if x.get("real_start", True) else "  [practice - switch off]"
        label = x.get("label") or step.get("label")
        if step.get("refresh_before", True):
            plan.append({"id": f"{step['id']}_refresh", "label": f"Refresh workbook before {label}"})
        if step.get("ita_update_before_export"):
            plan.append({"id": f"{step['id']}_ita", "label": "Inception Trans Auth update"})
        plan += [{"id": f"{step['id']}_export", "label": f"Export '{step.get('sheet')}' + row checks"},
                 {"id": f"{step['id']}_locate", "label": f"Find {name}"},
                 {"id": f"{step['id']}_start", "label": f"Start {name}{practice}"},
                 {"id": f"{step['id']}_wait", "label": f"{name} working"}]
    return plan


class Panel(tk.Tk):
    PAD = 20  # one spacing unit everywhere

    def __init__(self):
        super().__init__()
        self.title("PC2 Cron Chain" + ("  -  DEMO PREVIEW (fake data, buttons off)" if DEMO else ""))
        self.configure(bg=BG)
        self.geometry("1180x860")
        self.minsize(980, 700)
        self.owner = is_owner()
        self.skip_refresh = tk.BooleanVar(value=False)
        self._sig = None
        self._asking = False       # a confirmation card is on screen
        self._answered = None      # run_id of the last confirmation answered
        P = self.PAD
        self.columnconfigure(0, weight=1)

        # ---- 1. header: mode pill + one big sentence + one progress bar
        head = tk.Frame(self, bg=CARD)
        head.grid(row=0, column=0, sticky="ew", padx=P, pady=(P, 0))
        head.columnconfigure(1, weight=1)
        self.mode_btn = tk.Button(head, text="", command=self.toggle_live, font=(UIB, 11), relief="flat",
                                  padx=14, pady=4, cursor="hand2", bd=0)
        self.mode_btn.grid(row=0, column=0, sticky="w", padx=P, pady=(P, 0))
        self.timebox = tk.Label(head, text="", bg=CARD, fg=MUTED, font=(UI, 11))
        self.timebox.grid(row=0, column=1, sticky="e", padx=P, pady=(P, 0))
        self.now = tk.Label(head, text="Idle", bg=CARD, fg=FG, font=(UIB, 20), anchor="w", justify="left",
                            wraplength=1000)
        self.now.grid(row=1, column=0, columnspan=2, sticky="ew", padx=P, pady=(12, 10))
        self.bar = tk.Canvas(head, height=12, bg=LINE, highlightthickness=0)
        self.bar.grid(row=2, column=0, columnspan=2, sticky="ew", padx=P, pady=(0, P))

        # ---- 2. buttons: two big primary, small run controls on the right (only while running)
        btns = tk.Frame(self, bg=BG)
        btns.grid(row=1, column=0, sticky="ew", padx=P, pady=(P, 0))
        self.b_refresh = self._btn(btns, "\u27f3   Refresh Workbook", self.refresh_workbook, BLUE, big=True)
        self.b_start = self._btn(btns, "\u25b6   Start Chain", self.start_chain, BLUE, big=True)
        self.b_refresh.pack(side="left", padx=(0, 12))
        self.b_start.pack(side="left")
        more = tk.Menubutton(btns, text="More \u25be", bg=BG, fg=MUTED, activebackground=CARD,
                             activeforeground=FG, font=(UI, 11), relief="flat", padx=10, pady=6)
        menu = tk.Menu(more, tearoff=0, bg=CARD, fg=FG, activebackground=BLUE, font=(UI, 10))
        menu.add_command(label="Allow a second run today (Owner only)", command=self.arm_override)
        menu.add_checkbutton(label="Test: skip refreshes (use workbook as-is)", variable=self.skip_refresh)
        menu.add_separator()
        menu.add_command(label="Open today's log", command=self.open_log)
        menu.add_command(label="Open exports folder", command=lambda: self._open(EXPORTS))
        more.configure(menu=menu)
        more.pack(side="right")
        self.runctl = tk.Frame(btns, bg=BG)
        self.b_stop = self._btn(self.runctl, "Stop", self.stop_chain, "#3a3f4b")
        self.b_skip = self._btn(self.runctl, "Skip", self.skip_step, "#3a3f4b")
        self.b_pause = self._btn(self.runctl, "Pause", self.toggle_pause, "#3a3f4b")
        for b in (self.b_stop, self.b_skip, self.b_pause):
            b.pack(side="right", padx=(8, 0))

        # ---- 2b. on-demand dialers (never part of Start Chain, never scheduled)
        dl = tk.Frame(self, bg=BG)
        dl.grid(row=2, column=0, sticky="ew", padx=P, pady=(12, 0))
        self.b_LIST_ID_A = self._btn(dl, "\u260e   LIST_ID_A Delinquent Dialer", lambda: self.start_dialer("delinquent_LIST_ID_A"), SLATE, mid=True)
        self.dialer_btns = {"delinquent_LIST_ID_A": (self.b_LIST_ID_A, "\u260e   LIST_ID_A Delinquent Dialer")}
        self.b_LIST_ID_A.pack(side="left", padx=(0, 16))
        tk.Label(dl, text="On demand only \u00b7 not part of Start Chain \u00b7 PrivateCompany7 upload is OFF",
                 bg=BG, fg=MUTED, font=(UI, 10)).pack(side="left")
        # Weekend profile (Sat+Sun): its own button, its own switches (config profiles.weekend), far right so it is never mistaken for a dialer
        self.b_wk = self._btn(dl, "\u2600   Weekend Chain", self.start_weekend, VIOLET, mid=True)
        # 2026-10-23 review fix #6: the weekend run is retired (the daily chain runs 7 days) - the button is no longer shown
        if not ((read_json(CONFIG).get("profiles") or {}).get("weekend") or {}).get("retired"):
            self.b_wk.pack(side="right")

        # ---- 3. steps (five rows) / finish table
        mid = tk.Frame(self, bg=CARD)
        mid.grid(row=3, column=0, sticky="ew", padx=P, pady=(P, 0))
        mid.columnconfigure(1, weight=1)
        self.mid = mid
        tk.Label(mid, text="Steps", bg=CARD, fg=MUTED, font=(UIB, 11)).grid(row=0, column=0, columnspan=3, sticky="w",
                                                                            padx=P, pady=(14, 6))
        self.rows = {}
        for i, (key, label) in enumerate(TOP_STEPS, start=1):
            sym = tk.Label(mid, text="\u25cb", bg=CARD, fg="#6b7280", font=(UIB, 14), width=2)
            name = tk.Label(mid, text=label, bg=CARD, fg=FG, font=(UI, 13), anchor="w")
            word = tk.Label(mid, text="waiting", bg=CARD, fg=MUTED, font=(UI, 12), anchor="e")
            sub = tk.Label(mid, text="", bg=CARD, fg=MUTED, font=(UI, 11), anchor="w")
            r = i * 2
            sym.grid(row=r - 1, column=0, padx=(P, 6), pady=(4, 0))
            name.grid(row=r - 1, column=1, sticky="w", pady=(4, 0))
            word.grid(row=r - 1, column=2, sticky="e", padx=P, pady=(4, 0))
            sub.grid(row=r, column=1, columnspan=2, sticky="w")
            sub.grid_remove()
            self.rows[key] = (sym, name, word, sub)
        tk.Frame(mid, bg=CARD, height=12).grid(row=99, column=0)
        self.finish = tk.Frame(self, bg=CARD)

        # ---- 4. live log (kept dark + colorful, smaller)
        self.rowconfigure(6, weight=1)
        tk.Label(self, text="Live log", bg=BG, fg=MUTED, font=(UI, 10)).grid(row=5, column=0, sticky="w", padx=P,
                                                                            pady=(P, 4))
        lf = tk.Frame(self, bg=CARD)
        lf.grid(row=6, column=0, sticky="nsew", padx=P, pady=(0, P))
        self.logbox = tk.Text(lf, bg="#0b0d12", fg="#c9d1d9", insertbackground=FG, font=("Consolas", 10),
                              relief="flat", wrap="none", height=8, padx=10, pady=8)
        sb = tk.Scrollbar(lf, command=self.logbox.yview)
        self.logbox.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.logbox.pack(fill="both", expand=True)
        for tag, color in (("FAIL", "#ff6b6b"), ("OK", "#4ade80"), ("DRY", "#f5a524"), ("WARN", "#fbbf24"),
                           ("STEP", "#60a5fa"), ("SUB", "#c084fc")):
            self.logbox.tag_configure(tag, foreground=color)
        self._last_log = ("", 0, "")
        self.tick()

    # ---------------------------------------------------------------- small helpers
    def _btn(self, parent, text, cmd, color, big=False, mid=False):
        return tk.Button(parent, text=text, command=cmd, bg=color, fg="white", activebackground=color,
                         activeforeground="white", font=(UIB, 15) if big else ((UIB, 12) if mid else (UI, 10)),
                         relief="flat", bd=0,
                         padx=28 if big else (18 if mid else 12), pady=12 if big else (8 if mid else 4), cursor="hand2",
                         disabledforeground="#6b7280", width=18 if big else (24 if mid else 7))

    def _open(self, p: Path):
        p.mkdir(parents=True, exist_ok=True) if not p.suffix else None
        os.startfile(str(p))  # type: ignore[attr-defined]

    def _demo(self) -> bool:
        if DEMO:
            messagebox.showinfo("Demo preview", "This is a demo preview - buttons do nothing here.")
        return DEMO

    def _running(self) -> bool:
        return RUNNING_FILE.exists()

    def _live(self) -> bool:
        return bool(read_json(CONFIG).get("real_start"))

    def _py(self) -> list[str]:
        return read_json(CONFIG).get("command_center", {}).get("python_cmd", ["py", "-3"])

    def _flag(self, p: Path, on: bool) -> None:
        STATE.mkdir(exist_ok=True)
        if on:
            p.write_text(json.dumps({"at": datetime.now().isoformat(timespec="seconds"),
                                     "user": os.environ.get("USERNAME")}), encoding="utf-8")
        elif p.exists():
            p.unlink()

    def _launch(self, extra: list[str], question: str) -> None:
        if self._demo():
            return
        if self._running():
            messagebox.showinfo("PC2 Cron Chain", "Something is already running. Wait for it to finish, or press Stop.")
            return
        if not messagebox.askokcancel("PC2 Cron Chain", question):
            return
        for f in (SKIP_FLAG, STOP_FLAG):
            self._flag(f, False)
        subprocess.Popen([*self._py(), str(ROOT / "chain.py"), *extra], cwd=str(ROOT), creationflags=NO_WINDOW)

    # ---------------------------------------------------------------- on-demand dialers
    def _dialog(self, title, heading, lines, buttons, check_text=None):
        """Dark modal card in the panel's own style. buttons = [(label, value, color)], first = rightmost (primary).
        Returns (value or None if closed, checkbox ticked)."""
        top = tk.Toplevel(self)
        top.title(title)
        top.configure(bg=BG)
        top.transient(self)
        top.resizable(False, False)
        P = self.PAD
        card = tk.Frame(top, bg=CARD)
        card.pack(padx=P, pady=P)
        tk.Label(card, text=heading, bg=CARD, fg=FG, font=(UIB, 16), anchor="w", justify="left",
                 wraplength=540).pack(anchor="w", padx=P, pady=(P, 8))
        for ln, col in lines:
            tk.Label(card, text=ln, bg=CARD, fg=col, font=(UI, 12), anchor="w", justify="left",
                     wraplength=540).pack(anchor="w", padx=P, pady=2)
        chk = tk.BooleanVar(value=False)
        if check_text:
            tk.Checkbutton(card, text=check_text, variable=chk, bg=CARD, fg=FG, selectcolor=BG, activebackground=CARD,
                           activeforeground=FG, font=(UIB, 12), cursor="hand2").pack(anchor="w", padx=P, pady=(14, 0))
        out = {"v": None}
        row = tk.Frame(card, bg=CARD)
        row.pack(fill="x", padx=P, pady=P)
        for label, value, color in buttons:
            tk.Button(row, text=label, command=lambda v=value: (out.__setitem__("v", v), top.destroy()), bg=color,
                      fg="white", activebackground=color, activeforeground="white", font=(UIB, 12), relief="flat",
                      bd=0, padx=22, pady=8, cursor="hand2").pack(side="right", padx=(8, 0))
        top.protocol("WM_DELETE_WINDOW", top.destroy)
        top.update_idletasks()
        x = self.winfo_rootx() + max(0, (self.winfo_width() - top.winfo_width()) // 2)
        y = self.winfo_rooty() + max(0, (self.winfo_height() - top.winfo_height()) // 3)
        top.geometry(f"+{x}+{y}")
        top.grab_set()
        self.wait_window(top)
        return out["v"], bool(chk.get())

    def _book_age(self) -> str:
        try:
            p = Path(read_json(CONFIG).get("workbook_local_path") or "")
            ts = datetime.fromtimestamp(p.stat().st_mtime)
            mins = int((datetime.now() - ts).total_seconds() // 60)
            ago = f"{mins // 60} h {mins % 60} min ago" if mins >= 60 else f"{mins} min ago"
            return f"Workbook last saved {ts.strftime('%I:%M %p').lstrip('0')}  ({ago})"
        except Exception:  # noqa: BLE001
            return "Workbook last-saved time unknown"

    def start_dialer(self, dialer_id: str):
        if self._demo():
            return
        if self._running():
            messagebox.showinfo("PC2 Cron Chain", "Something is already running. Wait for it to finish, or press Stop.")
            return
        d = (read_json(CONFIG).get("dialers") or {}).get(dialer_id)
        if not d:
            messagebox.showerror("PC2 Cron Chain", f"'{dialer_id}' is missing from config.json (dialers).")
            return
        lock = dialer_lock(dialer_id)
        if lock is not None:
            messagebox.showinfo("PC2 Cron Chain", f"{d['label']} was already uploaded today at {hhmm(lock.get('uploaded_at'))}.\n"
                                "The upload adds to the PrivateCompany7 list, so it is allowed once per day. It unlocks tomorrow.")
            return
        v, refresh = self._dialog(
            d["label"], f"Start {d['label']}?",
            [(f"Goes to PrivateCompany7 list {d.get('privatecompany7_list_id')} ({d.get('privatecompany7_list_name')}). PRACTICE: the upload step only logs "
              f"'WOULD UPLOAD' \u2013 nothing is uploaded.", MUTED),
             ("It exports the sheet, shows the counts, rejects and NF rows, then asks for your OK.", MUTED),
             (self._book_age(), AMBER)],
            [("Start", "go", BLUE), ("Cancel", None, "#3a3f4b")],
            check_text="Refresh sheets first  (real refresh + Save, about 18 min)")
        if v != "go":
            return
        for f in (SKIP_FLAG, STOP_FLAG):
            self._flag(f, False)
        extra = ["--dialer-id", dialer_id] + (["--refresh"] if refresh else [])
        subprocess.Popen([*self._py(), str(ROOT / "chain.py"), *extra], cwd=str(ROOT), creationflags=NO_WINDOW)

    def start_weekend(self):
        """Weekend profile (Sat+Sun): refresh -> PrivateCompany2 Collection Cron -> refresh -> Auth Cron. Own switches in config.json
        profiles.weekend. Practice = real refreshes, bots only simulated. Live asks twice."""
        if self._demo():
            return
        if self._running():
            messagebox.showinfo("PC2 Cron Chain", "Something is already running. Wait for it to finish, or press Stop.")
            return
        prof = (read_json(CONFIG).get("profiles") or {}).get("weekend")
        if not prof or not prof.get("chain"):
            messagebox.showerror("PC2 Cron Chain", "profiles.weekend is missing from config.json.")
            return
        if prof.get("retired"):   # 2026-10-23 review fix #6
            messagebox.showinfo("PC2 Cron Chain", f"The weekend run is retired: {prof['retired']}")
            return
        live = bool(prof.get("real_start"))
        lines = [("Refresh \u2192 PrivateCompany2 Collection Cron ('privatecompany2 Cron') \u2192 refresh \u2192 Auth Cron Bot ('Auth Cron').", MUTED),
                 ("No Auth Inhouse Cron, no ITA step, no dialer, no PrivateCompany7 upload.", MUTED)]
        if live:
            lines.append(("LIVE: both bots will be REALLY started, one after the other. A failure stops everything and emails Owner.", RED))
        else:
            lines.append(("PRACTICE: the two sheet refreshes are real (about 18 min each); the bots are only simulated "
                          "(WOULD START lines). Nothing is sent to anyone.", AMBER))
        lines.append((self._book_age(), AMBER))
        v, _ = self._dialog("Weekend chain", "Start the WEEKEND chain?", lines,
                            [("Start LIVE" if live else "Start (practice)", "go", RED if live else BLUE), ("Cancel", None, "#3a3f4b")])
        if v != "go":
            return
        if live:
            v2, _ = self._dialog("Weekend chain - LIVE", "Really start both bots for real?",
                                 [("This is the live weekend run. PrivateCompany2 Collection Cron starts after the first refresh, "
                                   "Auth Cron after the second.", RED)],
                                 [("Yes, start for real", "go", RED), ("Cancel", None, "#3a3f4b")])
            if v2 != "go":
                return
        for f in (SKIP_FLAG, STOP_FLAG):
            self._flag(f, False)
        extra = ([] if live else ["--dry-run"]) + (["--skip-refresh"] if (self.skip_refresh.get() and not live) else [])
        subprocess.Popen([*self._py(), str(ROOT / "weekend.py"), *extra], cwd=str(ROOT), creationflags=NO_WINDOW)

    def _check_confirm(self):
        """chain.py asks for your OK (counts on the card). The panel only writes state/dialer_confirm.json."""
        if self._asking or DEMO or not self._running():
            return
        req = read_json(CONFIRM_REQ)
        rid = req.get("run_id")
        if not rid or rid == self._answered or read_json(CONFIRM_RESP).get("run_id") == rid:
            return
        self._asking = True
        try:
            d = (read_json(CONFIG).get("dialers") or {}).get(req.get("dialer_id"), {})
            mode = d.get("upload_mode") or "add"
            rej, nf = int(req.get("rejected") or 0), int(req.get("nf") or 0)
            lines = [(f"{req.get('label')}  \u00b7  PRACTICE: nothing is uploaded, the next step only logs WOULD UPLOAD.", MUTED),
                     (f"Rows ready:  {int(req.get('rows') or 0):,}", FG),
                     (f"Rejected:  {rej:,}   (NF {nf}, bad phone {int(req.get('bad_phone') or 0)}, "
                      f"duplicate phone {int(req.get('dup_removed') or 0)})", AMBER if rej else GREEN)]
            if req.get("nf_ids"):
                lines.append(("NF left out:  " + ", ".join(str(x) for x in req["nf_ids"][:8])
                              + (" \u2026" if nf > 8 else ""), AMBER))
            if req.get("dup_removed"):
                lines.append((f"Duplicate phone numbers removed:  {int(req['dup_removed']):,}  (first row kept; see the _REJECTED file)", MUTED))
            lines.append((f"Upload mode:  {str(mode).upper()}" + ("  \u2013 adds to the list, once per day per dialer" if mode == "add" else ""),
                          MUTED))
            v, _ = self._dialog("Your OK", f"Upload {int(req.get('rows') or 0):,} rows to PrivateCompany7 list "
                                f"{req.get('list_id')} ({req.get('list_name')})?", lines,
                                [("Confirm (practice)", "ok", BLUE), ("Cancel", None, "#3a3f4b")])
            STATE.mkdir(exist_ok=True)
            CONFIRM_RESP.write_text(json.dumps({"run_id": rid, "decision": "confirm" if v == "ok" else "cancel",
                                                "at": datetime.now().isoformat(timespec="seconds"),
                                                "user": os.environ.get("USERNAME")}), encoding="utf-8")
            self._answered = rid
        finally:
            self._asking = False

    # ---------------------------------------------------------------- actions
    def refresh_workbook(self):
        self._launch(["--refresh-workbook"],
                     "Refresh Workbook now?\n\nRefreshes ONLY the six refresh sheets (BOB + AX=PrivateCompany2, PrivateCompany3BOB + BT=PrivateCompany3, "
                     "Inception Sales, PC2 Trans, PrivateCompany8 Trans, PC2 Schedule), syncs formulas, recalcs and Saves once "
                     "through Excel.\nNo cron or dialer bots run. The workbook stays open.\n\nStay out of Excel until it finishes.")

    def start_chain(self):
        live = self._live()
        skip = self.skip_refresh.get()
        q = ("Start the chain in " + ("LIVE mode?\n\nBots switched on in config WILL be started for real."
                                      if live else "PRACTICE mode?\n\nNo bot is started - only 'would start' lines.")
             + ("\nRefreshes are SKIPPED (test)." if skip else "\nThe workbook refreshes run for real (downloads, pastes, Save)."))
        self._launch(([] if live else ["--dry-run"]) + (["--skip-refresh"] if skip else []), q)

    def run_dialer(self):
        self._launch(["--dry-run", "--dialer"], "Run the Delinquent Dialer step (practice - the bot is never started)?\n"
                                                "A real workbook refresh runs first.")

    def toggle_pause(self):
        if not self._demo():
            self._flag(PAUSE_FLAG, not PAUSE_FLAG.exists())

    def skip_step(self):
        if self._demo():
            return
        if not self._running():
            messagebox.showinfo("Skip step", "Nothing is running.")
            return
        if messagebox.askokcancel("Skip step", "Skip the rest of the current chain step?\n"
                                               "It takes effect at the next safe point (between steps)."):
            self._flag(SKIP_FLAG, True)

    def stop_chain(self):
        if self._demo():
            return
        if not self._running():
            messagebox.showinfo("Stop", "Nothing is running.")
            return
        if messagebox.askokcancel("Stop", "Stop safely after the current step?\n\nA running refresh or bot finishes "
                                          "its own work first. Nothing is closed - the workbook stays open."):
            self._flag(STOP_FLAG, True)
            self._flag(PAUSE_FLAG, False)

    def toggle_live(self):
        if self._demo():
            return
        if self._running():
            messagebox.showinfo("Practice / LIVE", "Change the mode when nothing is running.")
            return
        cfg = read_json(CONFIG)
        if not cfg:
            messagebox.showerror("Practice / LIVE", "Cannot read config.json")
            return
        going_live = not bool(cfg.get("real_start"))
        if going_live:
            on = [b.get("name", k) for k, b in (cfg.get("bots") or {}).items() if b.get("real_start")]
            if not messagebox.askyesno("Go LIVE?", "Switch to LIVE?\n\nThe next Start will really start these bots "
                                       "(their own switch is on):\n  " + ("\n  ".join(on) or "(none - every bot is still off)")
                                       + "\n\nRefresh Workbook is not affected.", icon="warning"):
                return
        shutil.copy2(CONFIG, STATE / f"config_before_mode_{datetime.now():%Y%m%d_%H%M%S}.json") if STATE.exists() else None
        cfg["real_start"] = going_live
        CONFIG.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")

    def arm_override(self):
        if self._demo() or not self.owner:
            if not self.owner and not DEMO:
                messagebox.showinfo("Allow a second run today", "Only Owner on HUB-PC can do this.")
            return
        if OVERRIDE_ONCE.exists():
            if messagebox.askyesno("Allow a second run today", "Already allowed. Cancel it?"):
                OVERRIDE_ONCE.unlink()
            return
        if messagebox.askokcancel("Allow a second run today",
                                  "Let the chain run ONE more time today?\nIt resets automatically after one use."):
            STATE.mkdir(exist_ok=True)
            OVERRIDE_ONCE.write_text(json.dumps({"date": datetime.now().strftime("%Y-%m-%d"),
                                                 "armed_at": datetime.now().isoformat(timespec="seconds"),
                                                 "user": os.environ.get("USERNAME"), "host": os.environ.get("COMPUTERNAME")}),
                                     encoding="utf-8")

    def open_log(self):
        p = self._latest_status().get("log")
        self._open(Path(p) if p and Path(p).exists() else ROOT / "logs")

    # ---------------------------------------------------------------- view
    def _latest_status(self) -> dict:
        a, b = read_json(STATUS), read_json(DIALER_STATUS)
        return max((a, b), key=lambda d: str(d.get("started") or ""))

    def tick(self):
        try:
            self._view()
        except Exception as exc:  # noqa: BLE001
            self.timebox.configure(text=f"panel error: {exc}")
        self.after(2000, self.tick)

    def _plain_now(self, st, steps, running, paused) -> str:
        if not st:
            return "Ready. Press Refresh Workbook or Start Chain."
        if not running:
            res = str(st.get("result") or "")
            kind = {"refresh_workbook": "Refresh Workbook", "weekend": "Weekend chain",
                    "dialer": st.get("dialer_label") or "Delinquent Dialer"}.get(st.get("kind"), "The chain")
            if res.startswith("PASS"):
                return (f"{kind} finished OK at {hhmm(st.get('finished'))}."
                        + (" Practice \u2013 nothing was uploaded." if st.get("kind") == "dialer" else ""))
            return f"{kind} stopped: {res.title() or 'not finished'}." if res else "Ready."
        cur = steps.get(st.get("current_step") or "", {})
        if cur.get("id", "").endswith("_confirm"):
            return "Waiting for your OK \u2013 answer the card on screen."
        g = group_of(cur.get("id", ""))
        if g == "refresh":
            sub = next((lb for sid, lb in REFRESH_SUBS if (cur.get("subs") or {}).get(sid) == "running"), "")
            txt = "Refreshing the workbook" + (f" \u2013 {sub}" if sub else "")
        else:
            txt = f"Running {(st.get('dialer_label') if g == 'dialer' and st.get('dialer_label') else dict(TOP_STEPS).get(g, 'the next step'))}"
        if st.get("kind") == "weekend":
            txt = "Weekend chain \u2013 " + txt[:1].lower() + txt[1:]
        if paused:
            txt = "Paused \u2013 press Resume to continue.  (" + txt + ")"
        return txt + "."

    def _view(self):
        cfg = read_json(CONFIG)
        live = bool(cfg.get("real_start"))
        _st0 = self._latest_status()
        wk = _st0.get("kind") == "weekend" and (DEMO or self._running()) and _st0.get("result") == "RUNNING"
        if wk:  # a weekend chain is running: the pill shows ITS mode, not the weekday switch
            live = not bool((_st0.get("flags") or {}).get("dry_run", True))
        self.mode_btn.configure(text=("WEEKEND " if wk else "") + ("LIVE \u2013 bots start" if live else "PRACTICE \u2013 no bots start"),
                                bg=RED if live else AMBER, fg="white" if live else "#111",
                                activebackground=RED if live else AMBER)
        st = self._latest_status()
        running = (DEMO or self._running()) and st.get("result") == "RUNNING"
        paused = PAUSE_FLAG.exists()
        steps = {s["id"]: s for s in st.get("steps") or []}
        plan = st.get("plan") or (default_plan(cfg) if st.get("kind") != "refresh_workbook" else [])
        if not st:
            plan = default_plan(cfg)

        # buttons: primaries off while running, run controls only while running
        for b in (self.b_refresh, self.b_start):
            b.configure(state="disabled" if running else "normal", bg="#2a2f3c" if running else BLUE)
        for did, (b, base) in self.dialer_btns.items():
            lock = dialer_lock(did)
            if lock is not None:   # uploaded today: the PrivateCompany7 upload ADDS to the list, so once per day
                b.configure(state="disabled", bg="#2a2f3c", width=38,
                            text=f"{base.split('   ', 1)[1]}  \u00b7  Uploaded today {hhmm(lock.get('uploaded_at'))}")
            else:
                b.configure(state="disabled" if running else "normal", bg="#2a2f3c" if running else SLATE, width=24,
                            text=base)
        self.b_wk.configure(state="disabled" if running else "normal", bg="#2a2f3c" if running else VIOLET)
        self.rows["dialer"][1].configure(text=(st.get("dialer_label") if st.get("kind") == "dialer" and st.get("dialer_label")
                                               else "On-demand dialer"))
        if running and not self.runctl.winfo_ismapped():
            self.runctl.pack(side="right", padx=(0, 16))
        elif not running and self.runctl.winfo_ismapped():
            self.runctl.pack_forget()
        self.b_pause.configure(text="Resume" if paused else "Pause", bg=AMBER if paused else "#3a3f4b",
                               fg="#111" if paused else "white")
        self.b_stop.configure(text="Stopping\u2026" if STOP_FLAG.exists() else "Stop")

        # header sentence + time + bar
        self.now.configure(text=self._plain_now(st, steps, running, paused), fg=AMBER if paused and running else FG)
        prog = float(st.get("progress") or 0)
        cur = steps.get(st.get("current_step") or "", {})
        eta = st.get("eta_seconds")
        if cur.get("subs") is not None and (st.get("total") or 0) <= 1:
            prog = sum(1 for v in (cur.get("subs") or {}).values() if v == "pass") / len(REFRESH_SUBS)
        if cur.get("progress"):
            d = read_json(Path(cur["progress"]))
            done, total = int(d.get("done") or 0), int(d.get("total") or cur.get("total") or 0)
            try:
                mins = (datetime.now() - datetime.fromisoformat(cur["started"])).total_seconds() / 60
            except Exception:  # noqa: BLE001
                mins = 0
            if done and total and mins > 0:
                eta = (total - done) / (done / mins) * 60
        self.timebox.configure(text=(f"{int(prog * 100)}%   \u00b7   {fmt_secs(eta).lstrip('~')} left" if running else
                                     (f"started {hhmm(st.get('started'))}" if st.get("started") else "")))
        self.bar.delete("all")
        w = max(10, self.bar.winfo_width())
        self.bar.create_rectangle(0, 0, int(w * min(1.0, prog)), 12, fill=BLUE if running else GREEN, width=0)

        sig = json.dumps([plan, st.get("steps"), st.get("current_step"), running], default=str)
        if sig != self._sig:
            self._sig = sig
            self._draw_steps(plan, steps, st.get("current_step"), running)

        # finish card replaces nothing - sits between steps and log
        if st and not running and st.get("finished"):
            self._draw_finish(st)
            if not self.finish.winfo_ismapped():
                self.finish.grid(row=4, column=0, sticky="ew", padx=self.PAD, pady=(self.PAD, 0))
        elif self.finish.winfo_ismapped():
            self.finish.grid_remove()
        self._feed(st)
        self._check_confirm()

    def _draw_steps(self, plan, steps, cur_id, running):
        groups: dict[str, list[dict]] = {k: [] for k, _ in TOP_STEPS}
        for p in plan:
            groups.setdefault(group_of(p["id"]), []).append(steps.get(p["id"]) or {"id": p["id"], "status": "pending"})
        cur = steps.get(cur_id or "", {})
        cur_g = group_of(cur_id) if cur_id and cur.get("status") == "running" else None
        for key, (sym, name, word, sub) in self.rows.items():
            items = groups.get(key) or []
            if not items:
                state, text = "skipped", "not in this run"
            else:
                sts = [s.get("status", "pending") for s in items]
                if "fail" in sts:
                    state = "fail"
                elif key == cur_g:
                    state = "running"
                elif all(x in ("pass", "dry", "simulated", "test", "skipped") for x in sts):
                    state = "skipped" if all(x == "skipped" for x in sts) else "pass"
                else:
                    state = "pending"
                text = MARK[state][2]
                if key == "refresh" and len(items) > 1:
                    k = sum(1 for x in sts if x not in ("pending", "running"))
                    text += f"  \u00b7  {k} of {len(items)}"
            s_, col, _w = MARK[state]
            sym.configure(text=s_, fg=col)
            name.configure(fg=FG if state in ("running", "pending") else (RED if state == "fail" else MUTED),
                           font=(UIB, 13) if state == "running" else (UI, 13))
            word.configure(text=text, fg=col if state in ("running", "fail") else MUTED)
            # only the current refresh sub-step, or why it failed
            line = ""
            if key == "refresh" and state == "running":
                subs = cur.get("subs") or {}
                n = next((i for i, (sid, _l) in enumerate(REFRESH_SUBS, 1) if subs.get(sid) == "running"), 0)
                if n:
                    line = f"part {n} of {len(REFRESH_SUBS)}:  {REFRESH_SUBS[n - 1][1]}"
            if state == "fail":
                line = "why: " + str(next((s.get("detail") for s in items if s.get("status") == "fail"), ""))[:110]
            if line:
                sub.configure(text=line, fg=RED if state == "fail" else BLUE)
                sub.grid()
            else:
                sub.grid_remove()

    def _draw_finish(self, st: dict):
        for w in self.finish.winfo_children():
            w.destroy()
        sm = st.get("summary") or {}
        ok = str(st.get("result")).startswith("PASS")
        kind = {"refresh_workbook": "Refresh Workbook", "weekend": "Weekend chain",
                "dialer": st.get("dialer_label") or "Delinquent Dialer"}.get(st.get("kind"), "Chain")
        P = self.PAD
        tk.Label(self.finish, text=f"{kind} {'finished' if ok else str(st.get('result')).lower()}  \u00b7  "
                                   f"{hhmm(st.get('started'))} \u2013 {hhmm(st.get('finished'))}",
                 bg=CARD, fg=GREEN if ok else RED, font=(UIB, 13)).grid(row=0, column=0, columnspan=3, sticky="w",
                                                                         padx=P, pady=(14, 8))
        lists = sm.get("lists") or []
        show_nf = any(L.get("nf") is not None for L in lists)
        if lists:
            for c, h in enumerate(("List", "Rows", "Rejected") + (("NF",) if show_nf else ())):
                tk.Label(self.finish, text=h, bg=CARD, fg=MUTED, font=(UIB, 11),
                         anchor="w" if c == 0 else "e", width=28 if c == 0 else 10).grid(row=1, column=c, padx=(P if c == 0 else 0, P), sticky="ew")
            for i, L in enumerate(lists, start=2):
                vals = (str(L.get("list"))[:40], f"{L.get('rows') or 0:,}", f"{L.get('rejected') or 0:,}") + (
                    (f"{L.get('nf') or 0:,}",) if show_nf else ())
                for c, v in enumerate(vals):
                    tk.Label(self.finish, text=v, bg=CARD, fg=FG, font=(UI, 12), anchor="w" if c == 0 else "e",
                             width=28 if c == 0 else 10).grid(row=i, column=c, padx=(P if c == 0 else 0, P), sticky="ew")
        else:
            tk.Label(self.finish, text="Workbook saved and left open." if ok else (st.get("error") or ""),
                     bg=CARD, fg=FG, font=(UI, 12)).grid(row=1, column=0, sticky="w", padx=P)
        tk.Frame(self.finish, bg=CARD, height=12).grid(row=99, column=0)

    def _feed(self, st: dict):
        live_lines = []
        cur = (st.get("steps") or [{}])[-1] if st.get("steps") else {}
        if cur.get("status") == "running" and cur.get("id", "").endswith("_refresh"):
            _stage, live_lines = refresh_progress(cur.get("started"))
        lp = st.get("log")
        if not (lp and Path(lp).exists()):
            return
        mt = Path(lp).stat().st_mtime
        sig = (lp, mt, live_lines[-1] if live_lines else "")
        if sig == self._last_log:
            return
        self._last_log = sig
        with open(lp, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 20000))
            txt = fh.read().decode("utf-8", errors="replace")
        self.logbox.configure(state="normal")
        self.logbox.delete("1.0", "end")
        prev = None
        for ln in txt.splitlines()[-300:]:
            tag = next((t for t in ("FAIL", "OK", "DRY", "WARN", "STEP") if f"  {t}" in ln[:30]), None)
            short = re.sub(r"^\[?\d{4}-\d\d-\d\d[ T](\d\d:\d\d):\d\d(?:[.,]\d+)?\]?\s*", r"\1  ", ln)
            if short == prev:  # drop repeated lines
                continue
            prev = short
            self.logbox.insert("end", short + "\n", tag or ())
        if live_lines:
            self.logbox.insert("end", "\n----- live workbook refresh -----\n", "STEP")
            for ln in live_lines[-25:]:
                tag = "FAIL" if (" ERROR " in ln or "FAIL" in ln) else ("OK" if ("DONE" in ln or "OK" in ln) else
                                                                     ("SUB" if "===" in ln else ()))
                self.logbox.insert("end", "  " + ln[:220] + "\n", tag)
        self.logbox.configure(state="disabled")
        self.logbox.see("end")


if __name__ == "__main__":
    Panel().mainloop()
