"""2026-12-02: why does this PC's 'Scripted Bots Auto-Update' task 'start' but its installer never writes a log line?
Prints the task's real state, last run time and last result code. If an old copy is stuck Running (new starts are then
ignored), it ends ONLY that task and runs it once more. Changes nothing else. Run by: CHECK AUTO-UPDATE.bat (as Ops Lead)."""
import os
import sys
import time
from pathlib import Path

TASK = "Scripted Bots Auto-Update"
STATES = {0: "Unknown", 1: "Disabled", 2: "Queued", 3: "Ready", 4: "Running"}


def show(t) -> None:
    print(f"  state: {STATES.get(t.State, t.State)}   enabled: {t.Enabled}")
    print(f"  last run: {t.LastRunTime}   last result: 0x{t.LastTaskResult & 0xFFFFFFFF:08X}")
    a = t.Definition.Actions.Item(1)
    print(f"  runs: {a.Path} {a.Arguments}")
    print(f"  start in: {a.WorkingDirectory}")


def main() -> int:
    import win32com.client
    svc = win32com.client.Dispatch("Schedule.Service")
    svc.Connect()
    t = svc.GetFolder("\\").GetTask(TASK)
    print(f"'{TASK}' now:")
    show(t)
    if t.State == 4:
        print("It is stuck Running - ending ONLY this task, then running it once more.")
        t.Stop(0)
        time.sleep(3)
        t.Run(None)
    else:
        print("Running it once now...")
        t.Run(None)
    time.sleep(25)
    t = svc.GetFolder("\\").GetTask(TASK)
    print("25 seconds later:")
    show(t)
    log = Path(os.environ["LOCALAPPDATA"]) / "ScriptedBots" / "install_log.txt"
    try:
        print(f"install log last written: {time.ctime(log.stat().st_mtime)}")
    except OSError:
        print("install log not found")
    return 0


if __name__ == "__main__":
    sys.exit(main())
