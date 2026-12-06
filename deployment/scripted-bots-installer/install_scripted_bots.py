"""Install or update the Scripted Bots (PC2 Cron Chain + daily reports) on THIS computer.

Lives on the Shared Drive inside the shared 'New UI for Bot Test' folder, next to the
published tools. Run it with 'INSTALL OR UPDATE SCRIPTED BOTS.bat'. The
'Scripted Bots Auto-Update' task runs it with --auto.

What it does on this PC:
  1. Unpacks the tools (published as _packages\\<tool>.zip) into C:\\Users\\<name>\\Scripted Bots
     (out of sight: not on the Desktop, not in OneDrive). They stay side by side because they
     find each other that way. This PC's own logs / exports / state / Results are never touched,
     and 'seed' files (ledgers, day markers, data workbooks) are only copied when this PC has none.
     SETTINGS STAY THIS PC'S: a settings file (.json/.txt/.ini/.cfg) changed on this PC (e.g. the
     panel's dialer e-mail recipients or Live switches) is kept on update; for JSON, Owner's other
     new or changed keys are merged in around it (3-way merge against _installed_base).
     The first update after 2026-11-24 sets the chain's Live switches to TEST once (not with
     --take-over); after that this PC's own choice sticks.
     Tools / tasks that are now Owner's-PC-only (S.D.I.R, R.D.I.R, CC Card Sweep) are removed
     if this installer put them here earlier.
  2. Points Owner's paths at this PC:
       - Owner's Command Center hub        -> the shared Command Center this installer runs from
                                              (<shared New UI for Bot Test>\\dist\\Command Center)
       - Owner's Desktop (where the tools
         live on his PC)                    -> C:\\Users\\<name>\\Scripted Bots
       - C:\\Users\\<user>              -> this PC's profile
       - Owner's Python                     -> this PC's Python
  3. Puts ONE button on the Desktop: 'PC2 Cron Chain' (the panel: dialers, Call Audit, PrivateCompany7
     Report, Productivity, Sales Log, Refresh). If the panel cannot open it says why.
  4. Registers the scheduled tasks SWITCHED OFF. An update never switches a task on, and keeps
     a task on if you switched it on here.
  5. Registers 'Scripted Bots Auto-Update' (logon + 3:30 AM), the only task created ON. It only
     copies files, and skips while any of these tools is running.

It refuses to run on the hub PC (HUB-PC) and refuses to overwrite a tool folder it did
not install itself. An earlier install on the Desktop is MOVED into Scripted Bots.

Options:
  --auto            quiet update for the Auto-Update task (no pip, no re-register of itself)
  --take-over       ALSO re-copy the seed files (ledgers, day markers) from the latest publish.
                    Use it only right after Owner publishes, with the other PC's tasks OFF.
  testing only:
  --root DIR        install into DIR instead of C:\\Users\\<name>\\Scripted Bots
  --shortcut-dir DIR  put the Desktop button in DIR
  --profile DIR     treat DIR as this PC's profile for the path rewrite
  --shared-root DIR treat DIR as the shared 'New UI for Bot Test' folder for the path rewrite
  --no-register     do not touch Task Scheduler; write the task XML to <root>\\_tasks_preview
  --no-deps         skip the pip install step
"""
from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
MANIFEST = "PUBLISH.json"
MARKER = "_scripted_bots_install.json"
HUB_PCS = {"HUB-PC"}
AUTO_TASK = "Scripted Bots Auto-Update"
PANEL_BUTTON = "PC2 Cron Chain"
REWRITE_EXT = {".py", ".pyw", ".json", ".ini", ".bat", ".cmd", ".ps1", ".vbs", ".txt", ".md", ".cfg"}
SETTINGS_EXT = {".json", ".txt", ".ini", ".cfg"}           # kept / merged when this PC changed them


def is_settings(rel: str) -> bool:
    """A file a person or the panel may change on this PC (not code, not test fixtures, not docs)."""
    p = Path(rel)
    if p.suffix.lower() not in SETTINGS_EXT or p.name.lower().startswith(("readme", "how to", "what_")):
        return False
    return not any(part.lower().startswith("test") for part in p.parts[:-1])
BASE_DIR = "_installed_base"                                # exactly what was last installed (for the merge)
MIN_FORMAT = 2                                              # 2 = tools packed as _packages\<tool>.zip
CHAIN_TOOL = "PC2 Cron Chain"
TASK_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"
ET.register_namespace("", TASK_NS)
LOG_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ScriptedBots"
OWNER_DESKTOP = ["C:", "Users", "<user>", "OneDrive - PrivateCompany", "Desktop"]
# 2026-11-30 (Owner: one shared Test PC2, "on C"): the ONE workbook lives on Owner's PC in C:\PC2 Workbook, shared as
# \\HUB-PC\PC2Workbook. Every other PC opens that file over the office network - no local copy any more.
OWNER_WORKBOOK_DIR = ["C:", "PC2 Workbook"]
# By IP, not by name: the office has no name server (DNS = 8.8.8.8), so "HUB-PC" is found by a slow broadcast
# (Ops Lead 11/30: "taking forever"). HUB-PC = Owner's PC, same as pc2_link server_addr_fallback (DHCP, stable since 11/11).
SHARED_WORKBOOK_DIR = r"\\HUB-PC\PC2Workbook"


class Logger:
    def __init__(self, quiet: bool):
        self.quiet = quiet
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self.path = LOG_DIR / "install_log.txt"

    def __call__(self, msg: str, always: bool = False) -> None:
        line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass
        if not self.quiet or always:
            print(msg, flush=True)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def real_desktop() -> Path:
    buf = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf) == 0 and buf.value:
        return Path(buf.value)
    return Path(os.environ["USERPROFILE"]) / "Desktop"


def make_writable(path: Path) -> None:
    try:
        if path.exists():
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass


# ----------------------------------------------------------------------------- path rewrite
class Ctx:
    def __init__(self, root: Path, shared_root: Path, profile: str):
        self.root = str(root)                                        # C:\Users\<name>\Scripted Bots
        self.sr = str(shared_root)                                   # shared New UI for Bot Test
        self.sd = str(shared_root / "dist" / "Command Center")       # shared Command Center
        self.profile = profile.replace("/", "\\")


def _fmt(path: str, sep: str) -> str:
    return path.replace("\\", sep) if sep != "\\" else path


def rewrite_text(text: str, c: Ctx) -> str:
    """Point Owner's paths at this PC. Order matters (most specific first)."""
    for sep in ("\\\\", "\\", "/"):
        s = re.escape(sep)
        jd = s.join(re.escape(p) for p in OWNER_DESKTOP)
        nu = f"{s}New UI for Bot Test"
        wd = s.join(re.escape(p) for p in OWNER_WORKBOOK_DIR)
        rules = [
            # Owner's shared workbook folder -> the network share on his PC (never a local path)
            (r"(?<![\w\\/])" + wd + r"(?=" + s + r"|[\"'\r\n]|$)", lambda m, sp=sep: _fmt(SHARED_WORKBOOK_DIR, sp)),
            (jd + f"{s}Data Shared Drive" + nu, lambda m, sp=sep: _fmt(c.sr, sp)),
            (jd + nu + f"{s}dist{s}Command Center", lambda m, sp=sep: _fmt(c.sd, sp)),
            (jd + nu + f"{s}bots", lambda m, sp=sep: _fmt(c.sd, sp) + sp + "bots"),
            (jd + nu + f"{s}privatecompany7config\\.txt", lambda m, sp=sep: _fmt(c.sd, sp) + sp + "privatecompany7config.txt"),
        ]
        if sep == "\\":
            # raw strings split over two lines
            rules += [
                (jd + nu + r'"(\s*)r"\\bots', lambda m: c.sd + '"' + m.group(1) + 'r"\\bots'),
                (jd + r'"(\s*)r"\\New UI for Bot Test\\bots', lambda m: c.sd + '"' + m.group(1) + 'r"\\bots'),
            ]
        rules += [
            # the bare hub root (S.D.I.R adds dist\Command Center itself) -> the shared root
            (jd + nu + r"(?=[\"'\r\n]|$)", lambda m, sp=sep: _fmt(c.sr, sp)),
            # Owner's Desktop (where the tools live on his PC) -> this PC's Scripted Bots folder
            (jd, lambda m, sp=sep: _fmt(c.root, sp)),
        ]
        for pat, rep in rules:
            text = re.sub(pat, rep, text, flags=re.I | re.M)
    # paths built in code: Path.home() / "OneDrive - PrivateCompany" / "Desktop"
    text = re.sub(r'(?:Path\.home\(\)|HOME|Path\(os\.environ\.get\(\s*"USERPROFILE"\s*,\s*str\(Path\.home\(\)\)\s*\)\))'
                  r'\s*/\s*"OneDrive - PrivateCompany"\s*/\s*"Desktop"',
                  lambda m: f'Path(r"{c.root}")', text)
    # <desktop> / "New UI for Bot Test" / "bots" | "privatecompany7config.txt"  -> the shared Command Center
    text = re.sub(r'(?:Path\(r"[^"\r\n]*"\)|[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*(?:\(\))?)'
                  r'\s*/\s*"New UI for Bot Test"\s*/\s*"(bots|privatecompany7config\.txt)"',
                  lambda m: f'Path(r"{c.sd}") / "{m.group(1)}"', text)
    # anything else of Owner's profile -> this PC's profile
    text = re.sub(r"C:\\\\Users\\\\<user>", lambda m: c.profile.replace("\\", "\\\\"), text, flags=re.I)
    text = re.sub(r"C:\\Users\\<user>", lambda m: c.profile, text, flags=re.I)
    text = re.sub(r"C:/Users/<user>", lambda m: c.profile.replace("\\", "/"), text, flags=re.I)
    return text


_PY_PATH = re.compile(
    r"[A-Za-z]:(?P<s>\\\\|\\)Users(?P=s)[^\\\"'\r\n]+?(?P=s)AppData(?P=s)Local(?P=s)Programs(?P=s)Python"
    r"(?P=s)(?:Python3\d+|Launcher)(?P=s)(?P<exe>pythonw|python|pyw|py)\.exe", re.I)


def find_python(windowed: bool) -> tuple[str, str] | None:
    """(command, arg prefix): the py launcher if present, else the newest Python 3."""
    la = Path(os.environ.get("LOCALAPPDATA", ""))
    exe = "pyw.exe" if windowed else "py.exe"
    for cnd in (la / "Programs" / "Python" / "Launcher" / exe, Path(r"C:\Windows") / exe):
        if cnd.is_file():
            return str(cnd), "-3 "
    want = "pythonw.exe" if windowed else "python.exe"
    for base in (la / "Programs" / "Python", Path(r"C:\Program Files")):
        if base.is_dir():
            for d in sorted(base.glob("Python3*"), key=lambda p: int(re.sub(r"\D", "", p.name) or 0),
                            reverse=True):
                if (d / want).is_file():
                    return str(d / want), ""
    return None


def this_pc_python(exe: str) -> str | None:
    """This PC's python.exe / pythonw.exe (a real interpreter first, the launcher last)."""
    windowed = exe.lower() in ("pythonw", "pyw")
    want = "pythonw.exe" if windowed else "python.exe"
    la = Path(os.environ.get("LOCALAPPDATA", ""))
    for base in (la / "Programs" / "Python", Path(r"C:\Program Files")):
        if base.is_dir():
            for d in sorted(base.glob("Python3*"), key=lambda p: int(re.sub(r"\D", "", p.name) or 0),
                            reverse=True):
                if (d / want).is_file():
                    return str(d / want)
    found = find_python(windowed)
    return found[0] if found else None


def fix_python_paths(text: str) -> str:
    def sub(m: re.Match) -> str:
        sep = m.group("s")
        if Path(m.group(0).replace("\\\\", "\\")).is_file():
            return m.group(0)
        repl = this_pc_python(m.group("exe"))
        if not repl:
            return m.group(0)
        return repl.replace("\\", "\\\\") if sep == "\\\\" else repl
    return _PY_PATH.sub(sub, text)


def _encoding(raw: bytes) -> str | None:
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return "utf-16"
    for e in ("utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8", "cp1252"):
        try:
            raw.decode(e)
            return e
        except UnicodeDecodeError:
            continue
    return None


def rewrite_bytes(raw: bytes, name: str, c: Ctx) -> bytes:
    """The file as it should be on THIS PC (Owner's paths pointed here). Unchanged if not a text type."""
    if Path(name).suffix.lower() not in REWRITE_EXT or name.lower() == "desktop.ini":
        return raw
    enc = _encoding(raw)
    if enc is None:
        return raw
    text = raw.decode(enc)
    new = fix_python_paths(rewrite_text(text, c))
    return raw if new == text else new.encode(enc)


# ----------------------------------------------------------------------------- this PC's settings
_MISSING = object()


def merge3(base, local, new):
    """3-way merge of parsed JSON. Keys this PC changed keep this PC's value; keys only Owner changed
    take Owner's; where both changed a key, this PC wins (lists count as one value)."""
    if isinstance(base, dict) and isinstance(local, dict) and isinstance(new, dict):
        out = {}
        keys = list(new) + [k for k in local if k not in new]
        for k in keys:
            b, l, n = base.get(k, _MISSING), local.get(k, _MISSING), new.get(k, _MISSING)
            if l == b:
                v = n
            elif n == b:
                v = l
            elif all(isinstance(x, dict) for x in (b, l, n)):
                v = merge3(b, l, n)
            else:
                v = l
            if v is not _MISSING:
                out[k] = v
        return out
    if local == base:
        return new
    return local


def _follow_one(local, new, parts: list[str], path: str, changed: list[str]) -> None:
    if not parts or not isinstance(local, dict) or not isinstance(new, dict):
        return
    head, rest = parts[0], parts[1:]
    keys = [k for k in new if not str(k).startswith("_")] if head == "*" else [head]
    for k in keys:
        if k not in new:
            continue
        here = f"{path}.{k}" if path else str(k)
        if rest:
            _follow_one(local.get(k), new[k], rest, here, changed)
        elif local.get(k, _MISSING) != new[k]:
            local[k] = new[k]
            changed.append(here)


def follow_publisher(local: dict, new: dict, paths: list[str]) -> list[str]:
    """2026-12-02 Owner ("things need to align with the settings I have in place as far as emails go"): these keys
    always take Owner's published value, even when this PC changed them (dotted paths; '*' = every key at that level).
    A key Owner's copy does not have is left alone. Changes `local` in place; returns the paths that changed."""
    changed: list[str] = []
    for p in paths:
        _follow_one(local, new, [x for x in str(p).split(".") if x], "", changed)
    return changed


def merge_json_bytes(base: bytes, local: bytes, new: bytes) -> bytes | None:
    try:
        encs = [_encoding(x) or "utf-8" for x in (base, local, new)]
        b, l, n = (json.loads(x.decode(e)) for x, e in zip((base, local, new), encs))
    except (ValueError, UnicodeDecodeError):
        return None
    merged = merge3(b, l, n)
    if merged == l:
        return local
    return (json.dumps(merged, indent=2, ensure_ascii=False) + "\n").encode(encs[1] if encs[1] != "cp1252" else "utf-8")


def write_atomic(dp: Path, data: bytes) -> None:
    dp.parent.mkdir(parents=True, exist_ok=True)
    tmp = dp.with_name(dp.name + ".installing")
    make_writable(tmp)
    tmp.write_bytes(data)
    make_writable(dp)
    os.replace(tmp, dp)


def rm_tree(path: Path) -> None:
    def onerr(func, p, _exc):
        make_writable(Path(p))
        func(p)
    subprocess.run(["attrib", "-r", "-s", "-h", str(path)], capture_output=True)
    shutil.rmtree(path, onerror=onerr)


_LEFT = re.compile(r'<user>|"OneDrive - PrivateCompany"\s*/\s*"Desktop"|/\s*"New UI for Bot Test"')


def leftover_lines(path: Path) -> list[str]:
    out = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for i, line in enumerate(text.splitlines(), 1):
        if _LEFT.search(line):
            out.append(f"{path.name}:{i}: {line.strip()[:160]}")
    return out


def set_folder_icon(folder: Path) -> None:
    """OneDrive never syncs desktop.ini, so build it here from the published folder.ico."""
    ico, ini = folder / "folder.ico", folder / "desktop.ini"
    if not ico.is_file() or ini.exists():
        return
    try:
        ini.write_text("[.ShellClassInfo]\r\nIconResource=folder.ico,0\r\n", encoding="utf-16")
        subprocess.run(["attrib", "+h", "+s", str(ini)], capture_output=True)
        subprocess.run(["attrib", "+h", str(ico)], capture_output=True)
        subprocess.run(["attrib", "+r", str(folder)], capture_output=True)
    except OSError:
        pass


# ----------------------------------------------------------------------------- Task Scheduler
def ps(cmd: str, env_extra: dict | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
    env = dict(os.environ, **(env_extra or {}))
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                           "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + cmd],
                          capture_output=True, env=env, timeout=timeout)


def task_state(name: str) -> str | None:
    r = ps("$t = Get-ScheduledTask -TaskName $env:SB_TASK -ErrorAction SilentlyContinue | "
           "Where-Object { $_.TaskPath -eq '\\' }; if ($t) { [string]$t.State } else { 'MISSING' }",
           {"SB_TASK": name})
    s = r.stdout.decode("utf-8", errors="replace").strip()
    return None if s in ("", "MISSING") else s


def current_sid() -> str:
    r = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True)
    return r.stdout.strip().split(",")[-1].strip('"')


def transform_task(xml: str, c: Ctx, sid: str, enabled: bool) -> str:
    xml = rewrite_text(xml, c)
    xml = re.sub(r'encoding="UTF-16"', 'encoding="UTF-8"', xml, count=1)
    root = ET.fromstring(xml.encode("utf-8"))
    ns = {"t": TASK_NS}
    for uid in root.findall(".//t:Principals/t:Principal/t:UserId", ns):
        uid.text = sid
    # 2026-11-25: a logon trigger names the account it fires for. Owner's export says "AzureAD\<user>", which does
    # not exist on another PC, so Task Scheduler refused the PC2 Link task on Ops Lead's PC. Point it at THIS PC's user (SID).
    for uid in root.findall(".//t:Triggers/t:LogonTrigger/t:UserId", ns):
        uid.text = sid
    settings = root.find("t:Settings", ns)
    if settings is None:
        settings = ET.SubElement(root, f"{{{TASK_NS}}}Settings")
    en = settings.find("t:Enabled", ns)
    if en is None:
        en = ET.SubElement(settings, f"{{{TASK_NS}}}Enabled")
    en.text = "true" if enabled else "false"
    for ex in root.findall(".//t:Actions/t:Exec", ns):
        cmd = ex.find("t:Command", ns)
        if cmd is None or not cmd.text:
            continue
        cp = cmd.text.strip().strip('"')
        low = cp.lower()
        if re.search(r"\\(pythonw?|pyw?)\.exe$", low) and not Path(cp).is_file():
            found = find_python(windowed=low.endswith("w.exe"))
            if found:
                cmd.text, prefix = found
                args = ex.find("t:Arguments", ns)
                if prefix:
                    if args is None:
                        args = ET.SubElement(ex, f"{{{TASK_NS}}}Arguments")
                        args.text = ""
                    a = (args.text or "").lstrip()
                    if not a.startswith("-3"):
                        args.text = prefix + a
    return ET.tostring(root, encoding="unicode")


def unregister_task(name: str) -> tuple[bool, str]:
    r = ps("Unregister-ScheduledTask -TaskName $env:SB_TASK -TaskPath '\\' -Confirm:$false",
           {"SB_TASK": name})
    return r.returncode == 0, r.stderr.decode("utf-8", errors="replace").strip()


def _remove_task(name: str, a, log) -> None:
    """Remove a task THIS installer registered (callers only pass names from its own marker)."""
    if a.no_register:
        log(f"  task '{name}': would be removed (--no-register)")
        return
    state = task_state(name)
    if state is None:
        return
    if state == "Running":
        log(f"  task '{name}': running now - not removed this time", always=True)
        return
    ok, err = unregister_task(name)
    log(f"  task '{name}': removed (runs on Owner's PC only)" if ok else
        f"  task '{name}': could NOT be removed - {err[:300]}", always=not ok)


def task_key(xml: str) -> str:
    """Hash of the task as it would be registered HERE, ignoring the on/off switch."""
    return hashlib.sha256(re.sub(r"<Enabled>\w+</Enabled>", "", xml).encode("utf-8")).hexdigest()


def register_task(name: str, xml: str) -> tuple[bool, str]:
    tmp = LOG_DIR / f"_register_{re.sub(r'[^A-Za-z0-9]+', '_', name)}.xml"
    tmp.write_text(xml, encoding="utf-8")
    r = ps("Register-ScheduledTask -TaskName $env:SB_TASK -TaskPath '\\' "
           "-Xml (Get-Content -Raw -Encoding UTF8 $env:SB_XML) -Force | Out-Null",
           {"SB_TASK": name, "SB_XML": str(tmp)})
    try:
        tmp.unlink()
    except OSError:
        pass
    return r.returncode == 0, r.stderr.decode("utf-8", errors="replace").strip()


def register_auto_update(log) -> None:
    py = find_python(windowed=True)
    if not py:
        log("  Auto-Update task NOT registered: no Python found", always=True)
        return
    cmd, prefix = py
    arg = f'{prefix}"{HERE / "install_scripted_bots.py"}" --auto'
    r = ps("$a = New-ScheduledTaskAction -Execute $env:SB_CMD -Argument $env:SB_ARG -WorkingDirectory $env:SB_WD; "
           "$t1 = New-ScheduledTaskTrigger -AtLogOn -User \"$env:USERDOMAIN\\$env:USERNAME\"; "
           "$t2 = New-ScheduledTaskTrigger -Daily -At '3:30 AM'; "
           "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew "
           "-ExecutionTimeLimit (New-TimeSpan -Hours 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries; "
           "Register-ScheduledTask -TaskName $env:SB_TASK -TaskPath '\\' -Action $a -Trigger $t1,$t2 "
           "-Settings $s -Description 'Copies the latest published Scripted Bots from the Shared Drive. "
           "Copies files only; never switches a bot task on.' -Force | Out-Null",
           {"SB_CMD": cmd, "SB_ARG": arg, "SB_WD": str(HERE), "SB_TASK": AUTO_TASK})
    if r.returncode == 0:
        log(f"  '{AUTO_TASK}' task registered (at logon + daily 3:30 AM)")
    else:
        log(f"  '{AUTO_TASK}' task NOT registered: {r.stderr.decode(errors='replace').strip()[:300]}",
            always=True)


# ----------------------------------------------------------------------------- Desktop button
LAUNCHER = r'''"""Opens the PC2 Cron Chain panel. Written by install_scripted_bots.py - do not edit.
If the panel cannot open, says why instead of failing silently."""
import os, runpy, sys, traceback
from pathlib import Path
V5 = Path(r"{v5}")
try:
    os.chdir(V5)
    sys.path.insert(0, str(V5))
    sys.argv = [str(V5 / "panel.py")]
    runpy.run_path(str(V5 / "panel.py"), run_name="__main__")
except SystemExit:
    raise
except BaseException:
    err = traceback.format_exc()
    log = Path(os.environ.get("LOCALAPPDATA", ".")) / "ScriptedBots" / "panel_error.txt"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(err, encoding="utf-8")
    except OSError:
        pass
    try:
        import tkinter
        from tkinter import messagebox
        tkinter.Tk().withdraw()
        messagebox.showerror("PC2 Cron Chain could not open",
                             err.strip().splitlines()[-1][:400] + "\n\nFull details: " + str(log))
    except Exception:
        pass
'''


def make_panel_button(root: Path, shortcut_dir: Path, log) -> None:
    v5 = root / "PC2 Cron Chain" / "panel_redesign_v5"
    if not (v5 / "panel.py").is_file():
        log("  Desktop button NOT made: panel_redesign_v5\\panel.py is missing", always=True)
        return
    ldir = root / "_launchers"
    ldir.mkdir(exist_ok=True)
    launcher = ldir / "open_pc2_cron_chain.pyw"
    launcher.write_text(LAUNCHER.replace("{v5}", str(v5)), encoding="utf-8")
    exe = this_pc_python("pythonw")
    if not exe:
        log("  Desktop button NOT made: no Python found", always=True)
        return
    args = (("-3 " if exe.lower().endswith("pyw.exe") else "") + f'"{launcher}"')
    icon = v5 / "pc2_cron_chain_v5.ico"
    lnk = shortcut_dir / f"{PANEL_BUTTON}.lnk"
    r = ps("$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:SB_LNK); "
           "$s.TargetPath = $env:SB_T; $s.Arguments = $env:SB_A; $s.WorkingDirectory = $env:SB_W; "
           "if (Test-Path $env:SB_I) { $s.IconLocation = $env:SB_I + ',0' }; "
           "$s.Description = 'PC2 Cron Chain panel: dialers, Call Audit, PrivateCompany7 Report, Productivity, Sales Log'; "
           "$s.Save()",
           {"SB_LNK": str(lnk), "SB_T": exe, "SB_A": args, "SB_W": str(v5), "SB_I": str(icon)})
    if r.returncode == 0:
        log(f"  Desktop button: {lnk}")
    else:
        log(f"  Desktop button NOT made: {r.stderr.decode(errors='replace').strip()[:300]}", always=True)


# ----------------------------------------------------------------------------- busy check
def busy_reason(task_names: list[str], tool_dirs: list[Path]) -> str:
    for tn in task_names:
        if task_state(tn) == "Running":
            return f"task '{tn}' is running"
    r = ps("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine } | "
           "ForEach-Object { $_.CommandLine }", timeout=60)
    lines = r.stdout.decode("utf-8", errors="replace").lower().splitlines()
    for d in tool_dirs:
        key = str(d).lower()
        for ln in lines:
            # the PC2 Link agent always runs and an open panel window only reads: neither blocks an update.
            # 2026-11-30: nor does a readiness-check window left open (cmd /k ... capability_check.py) - it only reads,
            # and Ops Lead's install was refused for it ("Cron chain in progress" while nothing ran).
            if key in ln and not any(x in ln for x in ("install_scripted_bots", "pc2_link", "panel.py", "capability_check.py")):
                return f"a process is running from {d.name}"
    return ""


# ----------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--auto", action="store_true")
    ap.add_argument("--take-over", action="store_true")
    ap.add_argument("--root")
    ap.add_argument("--shortcut-dir")
    ap.add_argument("--profile")
    ap.add_argument("--shared-root")
    ap.add_argument("--no-register", action="store_true")
    ap.add_argument("--no-deps", action="store_true")
    ap.add_argument("--legacy-desktop", help="testing: where an earlier Desktop install sits")
    a = ap.parse_args()
    log = Logger(quiet=a.auto)

    userprofile = Path(os.environ["USERPROFILE"])
    testing = bool(a.root)
    root = Path(a.root) if a.root else userprofile / "Scripted Bots"
    desktop = real_desktop()
    shortcut_dir = Path(a.shortcut_dir) if a.shortcut_dir else desktop
    shared_root = Path(a.shared_root) if a.shared_root else HERE.parent
    ctx = Ctx(root, shared_root, a.profile or str(userprofile))

    host = socket.gethostname().upper()
    if host in HUB_PCS and not testing:
        log(f"STOP: this is the hub PC ({host}). The originals live here - nothing was installed.",
            always=True)
        return 2
    if testing:
        owner_desktop = Path("\\".join(OWNER_DESKTOP))
        rr = root.resolve()
        if rr == owner_desktop.resolve() or owner_desktop.resolve() in rr.parents:
            log("STOP: --root points into the real Desktop. Use a scratch folder.", always=True)
            return 2
    if not a.shared_root and not (shared_root / "dist" / "Command Center" / "bots").is_dir():
        log(f"STOP: the shared Command Center is not next to this installer "
            f"({shared_root}\\dist\\Command Center). Run INSTALL OR UPDATE SCRIPTED BOTS.bat from "
            "inside the shared 'New UI for Bot Test' folder, after OneDrive has finished syncing it.",
            always=True)
        return 2

    try:
        man = json.loads((HERE / MANIFEST).read_text(encoding="utf-8"))
    except Exception as e:
        log(f"STOP: cannot read {HERE / MANIFEST}: {e}", always=True)
        return 2
    if int(man.get("format", 1)) < MIN_FORMAT:
        log("Not updated: the publish on the Shared Drive is older than this installer (OneDrive is "
            "probably still syncing it). Nothing was changed. Wait a few minutes, then run this again.",
            always=True)
        return 3
    stamp = man["published_at"]
    tools = man["tools"]
    tool_dirs = [root / t for t in tools]
    all_tasks = [tn for tn, ti in man.get("tasks", {}).items() if not ti.get("on")]   # PC2 Link always runs: never "busy"
    retired = man.get("retired", {})
    retired_tools = [t for t in retired.get("tools", []) if t not in tools]
    retired_tasks = [tn for tn in retired.get("tasks", []) if tn not in man.get("tasks", {})]

    if a.auto or not testing:
        why = busy_reason(all_tasks + retired_tasks,
                          tool_dirs + [root / t for t in retired_tools] + [desktop / t for t in tools])
        if why:
            log(f"Not updated now: {why}. It will try again at the next logon / 3:30 AM.",
                always=not a.auto)
            return 0

    # --- an earlier install on the Desktop: move it into Scripted Bots (keeps that PC's data) ---
    if not testing or a.legacy_desktop:
        legacy_desktops = ({Path(a.legacy_desktop)} if testing else
                           {desktop, userprofile / "OneDrive - PrivateCompany" / "Desktop"})
        for t in tools:
            for ld in legacy_desktops:
                old = ld / t
                if (old / MARKER).is_file() and not (root / t).exists():
                    root.mkdir(parents=True, exist_ok=True)
                    subprocess.run(["attrib", "-r", str(old)], capture_output=True)
                    shutil.move(str(old), str(root / t))
                    log(f"  moved the earlier install {old} -> {root / t}")
        for wname, winfo in man.get("workbooks", {}).items():
            for ld in legacy_desktops:
                old = ld / wname
                if old.is_file() and not (root / wname).exists() and old.stat().st_size == winfo.get("size") \
                        and sha256(old) == winfo.get("sha256"):
                    root.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(old), str(root / wname))
                    log(f"  moved the unused workbook copy {old} -> {root / wname}")

    # --- refuse folders we did not install (protects anyone's own copies) ---
    markers: dict[str, dict] = {}
    for t, td in zip(tools, tool_dirs):
        mk = td / MARKER
        if mk.is_file():
            markers[t] = json.loads(mk.read_text(encoding="utf-8"))
        elif td.exists() and any(td.iterdir()):
            log(f"STOP: {td} already exists and was not installed by this installer. "
                "Nothing was changed. Rename or remove that folder first if it should be replaced.",
                always=True)
            return 2

    has_retired = any((root / t / MARKER).is_file() for t in retired_tools) or \
        any(tn in m.get("tasks", {}) for m in markers.values() for tn in retired_tasks)
    up_to_date = not has_retired and all(
        markers.get(t, {}).get("published_at") == stamp
        and markers.get(t, {}).get("ctx") == [ctx.root, ctx.sr, ctx.profile] for t in tools)
    if a.auto and up_to_date:
        return 0

    # --- the packages must be fully synced before anything changes (OneDrive may still be syncing) ---
    bad = []
    zips: dict[str, zipfile.ZipFile] = {}
    for t in tools:
        pk = man.get("packages", {}).get(t, {})
        zp = HERE / pk.get("file", f"_packages/{t}.zip")
        if not zp.is_file() or zp.stat().st_size != pk.get("size") or sha256(zp) != pk.get("sha256"):
            bad.append(f"_packages/{t}.zip")
            continue
        zips[t] = zipfile.ZipFile(zp)
    if bad:
        log(f"Not updated: {len(bad)} package(s) on the Shared Drive are not fully synced to this "
            "computer yet. Nothing was changed. Wait for OneDrive to finish (its cloud icon stops "
            "spinning), then run this again. Waiting on:", always=True)
        for b in bad:
            log(f"    {b}", always=True)
        return 3

    try:
        return _install(a, log, man, stamp, tools, markers, zips, root, ctx, desktop, shortcut_dir,
                        testing, retired_tools, retired_tasks)
    finally:
        for z in zips.values():
            z.close()


def _install(a, log, man, stamp, tools, markers, zips, root, ctx, desktop, shortcut_dir,
             testing, retired_tools, retired_tasks) -> int:
    root.mkdir(parents=True, exist_ok=True)
    base_root = root / BASE_DIR
    sig = [ctx.root, ctx.sr, ctx.profile]

    # --- Owner's-PC-only tools / tasks this installer put here earlier: remove them ---
    for t in retired_tools:
        td = root / t
        if not (td / MARKER).is_file():
            continue
        mk = json.loads((td / MARKER).read_text(encoding="utf-8"))
        for tn in mk.get("tasks", {}):
            _remove_task(tn, a, log)
        rm_tree(td)
        if (base_root / t).exists():
            rm_tree(base_root / t)
        log(f"  removed {t} (runs on Owner's PC only)")
    for t, mk in markers.items():
        changed = False
        for tn in list(mk.get("tasks", {})):
            if tn in retired_tasks:
                _remove_task(tn, a, log)
                del mk["tasks"][tn]
                changed = True
        if changed:
            (root / t / MARKER).write_text(json.dumps(mk, indent=1), encoding="utf-8")

    log(f"Scripted Bots {'update' if markers else 'install'} from publish {stamp}")
    log(f"  tools  -> {root}")
    log(f"  shared Command Center -> {ctx.sd}")

    # --- copy + rewrite; settings this PC changed are kept (JSON: merged) ---
    leftovers: list[str] = []
    n_copy = n_del = 0
    kept: list[str] = []
    for t, info in tools.items():
        mk = markers.get(t, {})
        have = mk.get("files", {}) if mk.get("ctx") == sig else {}
        td, bd, z = root / t, base_root / t, zips[t]
        for rel, meta in info["files"].items():
            dp, bp = td / rel, bd / rel
            settings = not meta["seed"] and is_settings(rel)
            if meta["seed"]:
                if dp.exists() and not a.take_over:
                    continue
            elif have.get(rel) == meta["sha256"] and dp.is_file():
                if settings and not bp.is_file():
                    # first run of this installer version: record what was installed, untouched
                    write_atomic(bp, rewrite_bytes(z.read(rel), dp.name, ctx))
                continue
            data = z.read(rel)
            if hashlib.sha256(data).hexdigest() != meta["sha256"]:
                log(f"STOP: {t}/{rel} in the package does not match the publish record. Run this again "
                    "after OneDrive finishes; files already updated are fine.", always=True)
                return 3
            if meta["seed"]:
                write_atomic(dp, data)
                n_copy += 1
                continue
            new = rewrite_bytes(data, dp.name, ctx)
            out = new
            if settings and dp.is_file():
                local = dp.read_bytes()
                base = bp.read_bytes() if bp.is_file() else new
                if local not in (base, new):
                    merged = merge_json_bytes(base, local, new) if dp.suffix.lower() == ".json" else None
                    if merged is not None and merged != local:
                        out = merged
                        kept.append(f"{t}/{rel} (this PC's changes kept, Owner's other changes merged in)")
                    else:
                        out = local
                        kept.append(f"{t}/{rel} (this PC's copy kept)")
            if out != (dp.read_bytes() if dp.is_file() else None):
                write_atomic(dp, out)
                n_copy += 1
            if settings:
                write_atomic(bp, new)
        # files the publish no longer carries
        for rel in mk.get("files", {}):
            if rel not in info["files"]:
                for p in (td / rel, bd / rel):
                    if p.is_file():
                        make_writable(p)
                        p.unlink()
                        n_del += p.parent != bd
        for rel, meta in info["files"].items():
            if not meta["seed"]:
                p = td / rel
                if p.suffix.lower() in REWRITE_EXT and p.is_file():
                    leftovers += [f"{t}/{x}" for x in leftover_lines(p)]
        td.mkdir(parents=True, exist_ok=True)
        mk_new = dict(mk)
        mk_new.update({
            "published_at": stamp, "installed_at": dt.datetime.now().isoformat(timespec="seconds"),
            "ctx": sig,
            "files": {r: m["sha256"] for r, m in info["files"].items() if not m["seed"]},
            "tasks": mk.get("tasks", {}),
        })
        (td / MARKER).write_text(json.dumps(mk_new, indent=1), encoding="utf-8")
        markers[t] = mk_new
    log(f"  files: {n_copy} written, {n_del} removed")
    for k in kept:
        log(f"  kept: {k}")

    # --- 2026-12-02 Owner: e-mail settings always match Owner's (scripted_bots.json follow_publisher), every update ---
    for t, info in tools.items():
        for rel, paths in (info.get("follow_publisher") or {}).items():
            dp = root / t / rel
            if rel not in info["files"] or not dp.is_file() or dp.suffix.lower() != ".json":
                continue
            try:
                new_b = rewrite_bytes(zips[t].read(rel), dp.name, ctx)
                local_b = dp.read_bytes()
                enc = _encoding(local_b) or "utf-8"
                local, new = json.loads(local_b.decode(enc)), json.loads(new_b.decode(_encoding(new_b) or "utf-8"))
            except (KeyError, ValueError, UnicodeDecodeError, OSError) as exc:
                log(f"  {t}/{rel}: could not line up Owner's e-mail settings ({exc}) - left as it was", always=True)
                continue
            changed = follow_publisher(local, new, paths)
            if changed:
                write_atomic(dp, (json.dumps(local, indent=2, ensure_ascii=False) + "\n").encode(
                    enc if enc != "cp1252" else "utf-8"))
                log(f"  {t}/{rel}: e-mail settings now match Owner's ({', '.join(changed)})", always=True)

    # --- the chain starts in TEST on this PC, once; after that this PC's Live switches stick ---
    cmk = markers.get(CHAIN_TOOL)
    if cmk is not None and not cmk.get("test_mode_set"):
        cfg_path = root / CHAIN_TOOL / "config.json"
        if a.take_over:
            cmk["test_mode_set"] = "skipped (--take-over)"
        elif cfg_path.is_file():
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg["real_start"] = False
            wk = (cfg.get("profiles") or {}).get("weekend")
            if isinstance(wk, dict):
                wk["real_start"] = False
                for b in (wk.get("bots") or {}).values():
                    if isinstance(b, dict):
                        b["real_start"] = False
            write_atomic(cfg_path, (json.dumps(cfg, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
            cmk["test_mode_set"] = dt.datetime.now().isoformat(timespec="seconds")
            log("  PC2 Cron Chain: Weekday and Weekend switched to TEST on this PC (once). "
                "Switch them to LIVE in the panel (Live switches) when this PC takes over; that choice "
                "is kept from then on.", always=True)
        (root / CHAIN_TOOL / MARKER).write_text(json.dumps(cmk, indent=1), encoding="utf-8")

    # --- workbooks: 2026-11-30 one shared Test PC2 on Owner's PC - never seed a local copy; set the old one aside ---
    for wname in man.get("workbooks", {}):
        dp = root / wname
        if SHARED_WORKBOOK_DIR:
            if dp.is_file():
                keep = root / "_old local workbook"
                keep.mkdir(parents=True, exist_ok=True)
                to = keep / f"{dp.stem} - local copy before sharing {dt.datetime.now():%Y%m%d_%H%M}{dp.suffix}"
                try:
                    shutil.move(str(dp), str(to))
                    log(f"  {wname}: this PC now uses the shared one ({SHARED_WORKBOOK_DIR}); old local copy kept in {to}",
                        always=True)
                except OSError as exc:
                    log(f"  {wname}: could not set the old local copy aside ({exc}) - close it in Excel and run the "
                        f"installer again. The tools already use {SHARED_WORKBOOK_DIR}.", always=True)
            if not testing and not (Path(SHARED_WORKBOOK_DIR) / wname).is_file():
                log(f"  {wname}: CANNOT REACH {SHARED_WORKBOOK_DIR}\\{wname}. Open {SHARED_WORKBOOK_DIR} in File Explorer "
                    f"once and sign in as HUB-PC\\PC2Share (tick 'Remember my credentials').", always=True)
            continue
        sp = HERE / "_workbooks" / wname
        if dp.exists():
            continue
        if sp.is_file():
            log(f"  {wname}: copying {sp.stat().st_size / 1e6:.0f} MB ...")
            tmp = dp.with_name(dp.name + ".installing")
            shutil.copy2(sp, tmp)
            os.replace(tmp, dp)

    # --- the one Desktop button ---
    if not a.auto or not (shortcut_dir / f"{PANEL_BUTTON}.lnk").exists():
        make_panel_button(root, shortcut_dir, log)

    # --- scheduled tasks: OFF unless already switched on here ---
    sid = current_sid()
    for tn, tinfo in man.get("tasks", {}).items():
        tool = tinfo["tool"]
        mk_path = root / tool / MARKER
        mk = json.loads(mk_path.read_text(encoding="utf-8"))
        src_xml = (HERE / tinfo["file"]).read_text(encoding="utf-8")
        on_task = bool(tinfo.get("on"))          # PC2 Link: installed ON (it only reports + runs signed presses from the other PC)
        if a.no_register:
            out = root / "_tasks_preview"
            out.mkdir(exist_ok=True)
            (out / f"{tn}.xml").write_text(transform_task(src_xml, ctx, sid, on_task), encoding="utf-8")
            continue
        state = task_state(tn)
        if state == "Running":
            log(f"  task '{tn}': running - left as is")
            continue
        keep_on = (state is not None and state != "Disabled") or (on_task and state is None)
        xml = transform_task(src_xml, ctx, sid, keep_on)
        key = task_key(xml)
        if state is not None and mk["tasks"].get(tn) == key:
            continue
        ok, err = register_task(tn, xml)
        if ok:
            mk["tasks"][tn] = key
            log(f"  task '{tn}': registered {'ON' if on_task and keep_on else '(kept ON)' if keep_on else 'OFF'}")
            if on_task and keep_on:
                ps("Start-ScheduledTask -TaskName $env:SB_TASK -TaskPath '\\'", {"SB_TASK": tn})
        else:
            log(f"  task '{tn}': NOT registered - {err[:300]}", always=True)
        mk_path.write_text(json.dumps(mk, indent=1), encoding="utf-8")

    if not a.auto and not testing:
        register_auto_update(log)

    # --- Python packages ---
    if not a.auto and not a.no_deps:
        pkgs = man.get("python_packages", [])
        if pkgs:
            log("  installing Python packages (pip) ...")
            r = subprocess.run([sys.executable, "-m", "pip", "install", "--user", "--upgrade", *pkgs])
            if r.returncode != 0:
                log("  WARNING: pip install reported a problem - see above", always=True)
            if "playwright" in pkgs:
                subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"])

    if leftovers:
        log(f"  NOTE: {len(leftovers)} line(s) still mention Owner's PC "
            "(often comments or e-mail text - check any that are real paths):", always=True)
        for ln in leftovers[:40]:
            log(f"    {ln}", always=True)
    log(f"Done. Open the '{PANEL_BUTTON}' button on the Desktop. "
        "Scheduled bot tasks on this PC stay OFF until you switch them on in Task Scheduler.",
        always=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
