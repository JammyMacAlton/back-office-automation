"""2026-12-02 (Owner, "step 3"): point THIS PC's 'Scripted Bots Auto-Update' task at the network copy of the Scripted Bots
publish on Owner's PC, because OneDrive stopped bringing new publishes to this PC.

Changes ONLY the task's action arguments (which installer + --shared-root) and its 'Start in' folder.
Program (this PC's Python), triggers (logon + 3:30 AM), user and settings stay exactly as they are.
A backup of the task (XML) is saved first in %USERPROFILE%\\Scripted Bots\\_task_backups\\.
Then the task is run once so Owner's PC can see it work (its install log).
Run by: POINT AUTO-UPDATE AT NETWORK.bat (signed in as Ops Lead)."""
import os
import sys
from datetime import datetime
from pathlib import Path

TASK = "Scripted Bots Auto-Update"
NET_DIR = r"\\HUB-PC\PC2Workbook\_publish\Scripted Bots"
TASK_LOGON_INTERACTIVE_TOKEN = 3
TASK_CREATE_OR_UPDATE = 6


def main() -> int:
    try:
        import win32com.client
    except ImportError:
        print("pywin32 is not installed for this Python - nothing was changed.")
        return 1
    home = Path(os.environ["USERPROFILE"])
    shared_root = home / "PrivateCompany" / "Owner Owner - New UI for Bot Test"
    installer = Path(NET_DIR) / "install_scripted_bots.py"
    if not installer.is_file():
        print(f"Cannot see {installer} - is the office network / Owner's PC up? Nothing was changed.")
        return 1
    if not (shared_root / "dist" / "Command Center" / "bots").is_dir():
        print(f"Cannot find this PC's Command Center at {shared_root} - nothing was changed.")
        return 1
    svc = win32com.client.Dispatch("Schedule.Service")
    svc.Connect()
    folder = svc.GetFolder("\\")
    try:
        task = folder.GetTask(TASK)
    except Exception:  # noqa: BLE001
        print(f"The task '{TASK}' is not on this PC - run INSTALL FROM OWNERS PC (network).bat without --auto first. "
              "Nothing was changed.")
        return 1
    bdir = home / "Scripted Bots" / "_task_backups"
    bdir.mkdir(parents=True, exist_ok=True)
    backup = bdir / f"Scripted Bots Auto-Update before network {datetime.now():%Y%m%d_%H%M%S}.xml"
    backup.write_text(task.Xml, encoding="utf-16")
    print(f"Backup of the task saved: {backup}")
    d = task.Definition
    act = d.Actions.Item(1)
    old_args, old_wd = act.Arguments, act.WorkingDirectory
    q = old_args.find('"')
    prefix = old_args[:q] if q > 0 else ""          # e.g. "-3 " for the py launcher; empty for pythonw.exe
    new_args = f'{prefix}"{installer}" --auto --shared-root "{shared_root}"'
    print(f"Program   (unchanged): {act.Path}")
    print(f"Arguments before:      {old_args}")
    print(f"Arguments after:       {new_args}")
    print(f"Start in  before:      {old_wd}")
    print(f"Start in  after:       {home}")
    act.Arguments = new_args
    act.WorkingDirectory = str(home)
    folder.RegisterTaskDefinition(TASK, d, TASK_CREATE_OR_UPDATE, d.Principal.UserId, None,
                                  TASK_LOGON_INTERACTIVE_TOKEN, None)
    check = folder.GetTask(TASK).Definition.Actions.Item(1)
    if check.Arguments != new_args:
        print("The task did not take the change - nothing else was done. Backup above.")
        return 1
    print("Task updated. Running it once now (a normal quiet update from the network copy)...")
    folder.GetTask(TASK).Run(None)
    print("Started. Owner's PC can see its result in a minute (PC2 Link: last install).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
