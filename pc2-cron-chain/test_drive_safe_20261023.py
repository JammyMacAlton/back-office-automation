"""Tests for the 2026-10-23 fixes (after the H: drive hang): procsafe (bounded, windowless children, own-tree cleanup), the Excel
pre-flight look with fallbacks + retries, and the 4:45 AM morning health check.  py -3 test_drive_safe_20261023.py
No Excel, no Chrome, no network, no email, no SMS. The only real child processes are this Python sleeping (to prove a timed-out
child and its grandchild are ended); every other process call is faked. Every chain.py path is redirected to a temp folder."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import chain  # noqa: E402
import morning_health_check as MH  # noqa: E402
import procsafe as PS  # noqa: E402
import weekend  # noqa: E402


class TempDirs(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="drivesafe_"))
        self.p = [mock.patch.object(chain, "STATE_DIR", self.tmp / "state"), mock.patch.object(chain, "LOG_DIR", self.tmp / "logs"),
                  mock.patch.object(chain, "RUNNING_FILE", self.tmp / "state" / "chain.running"),
                  # never a real email/text from these tests, even if a test forgets to pass alert_fn
                  mock.patch.object(MH, "alert", side_effect=AssertionError("real health alert attempted in a test")),
                  mock.patch.object(weekend, "notify", side_effect=AssertionError("real email attempted in a test")),
                  mock.patch("sms_notify.SmsNotifier.send", side_effect=AssertionError("real text attempted in a test"))]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()


# ----------------------------------------------------------------------------- procsafe
class ProcSafe(unittest.TestCase):
    def test_run_requires_a_timeout(self):
        with self.assertRaises(ValueError):
            PS.run([sys.executable, "-c", "pass"], timeout=0)

    def test_run_returns_output_like_subprocess_run(self):
        cp = PS.run([sys.executable, "-c", "print('hi')"], timeout=60)
        self.assertEqual(cp.returncode, 0)
        self.assertEqual(cp.stdout.strip(), "hi")

    def test_run_always_adds_no_window(self):
        seen = {}

        class FakePopen:
            def __init__(self, cmd, **kw):
                seen.update(kw)
                self.pid, self.returncode = 1, 0

            def communicate(self, inp=None, timeout=None):
                return "", ""

        with mock.patch.object(PS.subprocess, "Popen", FakePopen):
            PS.run(["x"], timeout=5)
        self.assertTrue(seen["creationflags"] & PS.NO_WINDOW or os.name != "nt")
        self.assertIs(seen["stdin"], subprocess.DEVNULL)

    def test_timeout_ends_the_child_and_its_grandchild(self):
        code = ("import subprocess,sys,time;"
                "g=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']);"
                "print(g.pid,flush=True);time.sleep(60)")
        t0 = time.time()
        with self.assertRaises(subprocess.TimeoutExpired) as cm:
            PS.run([sys.executable, "-c", code], timeout=3)
        self.assertLess(time.time() - t0, 20)
        if os.name == "nt":
            gpid = int((cm.exception.output or "0").split()[0] or 0)
            time.sleep(1.0)
            self.assertFalse(any(p == gpid for p, _, _ in PS.process_list()), "grandchild survived the timeout")

    def test_kill_tree_only_own_tree_and_never_protected(self):
        me = os.getpid()
        procs = [(me, 1, "python.exe"), (100, me, "powershell.exe"), (101, 100, "conhost.exe"), (102, 100, "EXCEL.EXE"),
                 (103, 101, "chrome.exe"), (200, 1, "chrome.exe"), (201, 1, "powershell.exe")]
        ended = []
        got = PS.kill_tree(100, procs, terminate=lambda p: ended.append(p) or True, started=lambda p: 1000.0)
        self.assertEqual(sorted(got), [100, 101, 103])          # child, its conhost, the bot's own headless chrome below it
        self.assertNotIn(102, ended)                            # Excel is never ended
        self.assertNotIn(200, ended)                            # someone else's Chrome
        self.assertNotIn(201, ended)
        self.assertEqual(ended[-1], 100)                        # children first, then the parent
        self.assertEqual(PS.kill_tree(me, procs, terminate=lambda p: ended.append(p) or True), [])   # never itself

    def test_kill_tree_skips_recycled_pid(self):
        procs = [(100, 1, "powershell.exe"), (300, 100, "cmd.exe")]
        times = {100: 2000.0, 300: 500.0}                       # 300 started long BEFORE 100: an old process, pid 100 reused
        got = PS.kill_tree(100, procs, terminate=lambda p: True, started=times.get)
        self.assertEqual(got, [100])

    def test_probe_path_missing_and_hung_drive(self):
        ok, why = PS.probe_path(str(Path(tempfile.gettempdir()) / "no_such_drive_xyz"), timeout=5)
        self.assertFalse(ok)
        self.assertIn("not there", why)
        with mock.patch.object(PS.os.path, "isdir", side_effect=lambda p: time.sleep(5)):
            t0 = time.time()
            ok, why = PS.probe_path("H:\\", timeout=0.5)
        self.assertFalse(ok)
        self.assertIn("did not answer", why)
        self.assertLess(time.time() - t0, 3)

    def test_probe_path_ok_reads_file(self):
        d = Path(tempfile.mkdtemp())
        (d / "README.txt").write_text("x", encoding="utf-8")
        ok, why = PS.probe_path(str(d), timeout=5, read_file=str(d / "README.txt"))
        self.assertTrue(ok, why)

    def test_chain_ps_run_goes_through_procsafe(self):
        with mock.patch.object(PS, "run", return_value=subprocess.CompletedProcess([], 0, "x", "")) as r:
            chain.ps_run(["-Command", "1"], timeout=7)
        self.assertEqual(r.call_args.kwargs["timeout"], 7)
        self.assertEqual(r.call_args.args[0][0], "powershell")

    def test_no_bare_subprocess_run_left_in_checks(self):
        for f in ("chain.py", "procwatch.py", "weekend.py", "morning_health_check.py"):
            src = (ROOT / f).read_text(encoding="utf-8")
            self.assertNotIn("subprocess.run(", src, f)


# ----------------------------------------------------------------------------- Excel look
class NoNameBasedKills(unittest.TestCase):
    """Owner 10/23: "close only the process IDs it started itself, never anything by name". Static checks over the code."""
    FILES = ("procsafe.py", "morning_health_check.py", "chain.py", "weekend.py", "procwatch.py", "weekend_watchdog.py")

    def code(self, f):
        import ast
        src = (ROOT / f).read_text(encoding="utf-8")
        tree = ast.parse(src)
        doc = set()
        for node in ast.walk(tree):   # drop docstrings so a sentence ABOUT the rule cannot hide or fake a hit
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef)) and ast.get_docstring(node):
                doc.add(ast.get_docstring(node, clean=False))
        for d in doc:
            src = src.replace(d, "")
        return "\n".join(ln for ln in src.splitlines() if not ln.strip().startswith("#"))

    def test_no_kill_by_image_name_anywhere(self):
        import re
        for f in self.FILES:
            c = self.code(f).lower()
            self.assertIsNone(re.search(r"taskkill[^\n]*/im\b", c), f"{f}: taskkill /IM")
            self.assertNotIn("stop-process -name", c, f)
            self.assertNotIn("psutil", c, f)
            self.assertIsNone(re.search(r"(kill|terminate)\w*\([^)]*(name|exe|image|cmd)", c), f"{f}: kill selected by name/command line")

    def test_kill_tree_takes_a_pid_not_a_name(self):
        import inspect
        params = list(inspect.signature(PS.kill_tree).parameters)
        self.assertEqual(params[0], "pid")
        self.assertNotIn("name", params)
        self.assertEqual(PS.kill_tree("chrome.exe", [], terminate=lambda p: True), [])   # a name is refused

    def test_health_check_ends_nothing(self):
        c = self.code("morning_health_check.py")
        for bad in ("kill_tree", "_terminate", "TerminateProcess", "taskkill", "Stop-Process", ".kill(", "own_children"):
            self.assertNotIn(bad, c, bad)

    def test_chain_and_watchdog_end_nothing_directly(self):
        for f in ("chain.py", "weekend.py", "procwatch.py", "weekend_watchdog.py"):
            c = self.code(f)
            for bad in ("kill_tree", "TerminateProcess", "taskkill", "Stop-Process", "own_children"):
                self.assertNotIn(bad, c, f"{f}: {bad}")

    def test_only_kill_site_is_procsafe_run_on_its_own_child(self):
        c = self.code("procsafe.py")
        self.assertEqual(c.count("kill_tree(p.pid"), 2)   # timeout + interrupted: the pid this very Popen returned


class ExcelLook(unittest.TestCase):
    CSV = ('"EXCEL.EXE","4242","Console","1","500,000 K","Not Responding","PC\\\\owner","0:10:00",'
           '"Test PC2 COl Cron and Dialer for BOT.xlsx - Excel"\r\n')

    def test_fallback_order_native_then_tasklist_then_powershell(self):
        with mock.patch.object(weekend, "_excel_native", side_effect=RuntimeError("no")), \
             mock.patch.object(weekend, "_excel_tasklist", return_value={"running": True, "all_responding": True, "titles": ["a"]}), \
             mock.patch.object(weekend, "_excel_powershell", side_effect=AssertionError("must not be reached")):
            ex = weekend.excel_state()
        self.assertEqual(ex["method"], "tasklist")
        self.assertTrue(ex["running"])

    def test_all_methods_fail_gives_unknown(self):
        with mock.patch.object(weekend, "_excel_native", side_effect=RuntimeError("a")), \
             mock.patch.object(weekend, "_excel_tasklist", side_effect=subprocess.TimeoutExpired("t", 20)), \
             mock.patch.object(weekend, "_excel_powershell", side_effect=subprocess.TimeoutExpired("p", 40)):
            ex = weekend.excel_state()
        self.assertIsNone(ex["running"])
        self.assertIn("native", ex["error"])
        self.assertIn("powershell", ex["error"])

    def test_tasklist_parse_not_responding_and_title(self):
        with mock.patch.object(PS, "run", return_value=subprocess.CompletedProcess([], 0, self.CSV, "")):
            ex = weekend._excel_tasklist()
        self.assertTrue(ex["running"])
        self.assertFalse(ex["all_responding"])
        self.assertIn("Test PC2 COl Cron and Dialer for BOT.xlsx - Excel", ex["titles"])

    def test_tasklist_no_excel(self):
        out = "INFO: No tasks are running which match the specified criteria.\r\n"
        with mock.patch.object(PS, "run", return_value=subprocess.CompletedProcess([], 0, out, "")):
            self.assertFalse(weekend._excel_tasklist()["running"])

    def run_retry(self, answers, waits=(20, 40, 60)):
        slept = []
        log = mock.Mock()
        with mock.patch.object(weekend, "excel_state", side_effect=answers), mock.patch.object(weekend, "_excel_sleep", slept.append):
            ex = weekend.excel_state_retry(log, waits=waits)
        return ex, slept, log

    def test_retry_until_it_answers(self):
        unk = {"running": None, "all_responding": None, "titles": [], "error": "TimeoutExpired"}
        good = {"running": True, "all_responding": True, "titles": ["Test PC2 COl Cron and Dialer for BOT.xlsx - Excel"], "method": "native"}
        ex, slept, log = self.run_retry([unk, unk, good])
        self.assertEqual(ex["attempts"], 3)
        self.assertTrue(ex["running"])
        self.assertEqual(slept, [20, 40])
        self.assertTrue(any("look 1 of 4" in str(c) for c in log.warn.call_args_list))

    def test_retry_gives_up_after_four_looks(self):
        unk = {"running": None, "all_responding": None, "titles": [], "error": "x"}
        ex, slept, _ = self.run_retry([unk] * 4)
        self.assertIsNone(ex["running"])
        self.assertEqual(ex["attempts"], 4)
        self.assertEqual(slept, [20, 40, 60])
        self.assertLessEqual(sum(slept), 300)

    def test_not_running_is_not_retried(self):
        ex, slept, _ = self.run_retry([{"running": False, "all_responding": True, "titles": []}])
        self.assertEqual((ex["attempts"], slept), (1, []))

    def test_not_responding_is_retried_then_kept(self):
        hung = {"running": True, "all_responding": False, "titles": ["x"]}
        ex, slept, _ = self.run_retry([hung, hung], waits=(5,))
        self.assertFalse(ex["all_responding"])
        self.assertEqual(ex["attempts"], 2)


# ----------------------------------------------------------------------------- morning health check
CFG = dict(MH.DEFAULTS)


def P(pid, ppid, name, cmd):
    return {"pid": pid, "ppid": ppid, "name": name, "cmd": cmd}


class Health(TempDirs):
    NOW = 1_800_000_000.0

    def ages(self, mins: dict):
        return lambda pid: (self.NOW - mins[pid] * 60) if pid in mins else None

    def test_console_processes_are_reported_never_closed(self):
        procs = [(11, 1, "powershell.exe"), (12, 1, "powershell.exe"), (13, 1, "conhost.exe"), (14, 1, "cmd.exe"),
                 (15, 1, "chrome.exe"), (16, 1, "EXCEL.EXE")]
        ages = {11: 40, 12: 5, 13: 90, 14: 2, 15: 500, 16: 500}
        with mock.patch.object(PS, "_terminate", side_effect=AssertionError("the health check must never end a process")), \
             mock.patch.object(PS, "kill_tree", side_effect=AssertionError("the health check must never end a process")):
            r = MH.check_processes(CFG, self.NOW, procs=procs, started=self.ages(ages))
        self.assertEqual(r["counts"]["powershell.exe"], 2)
        self.assertEqual(sorted(o["pid"] for o in r["old"]), [11, 13])     # chrome / Excel are not even counted
        self.assertIn("Report only - nothing was closed", r["detail"])
        many = [(100 + i, 1, "powershell.exe") for i in range(6)]
        r = MH.check_processes(CFG, self.NOW, procs=many, started=lambda p: self.NOW - 3600)
        self.assertEqual(r["status"], "WARN")

    def test_time_spawn(self):
        self.assertEqual(MH.time_spawn(["x"], 5, 20, "cmd", runner=lambda c, timeout: None)["status"], "PASS")

        def hang(c, timeout):
            raise subprocess.TimeoutExpired(c, timeout)
        r = MH.time_spawn(["x"], 5, 20, "cmd", runner=hang)
        self.assertEqual(r["status"], "FAIL")
        self.assertIn("stalling", r["detail"])

    def test_drive_missing_fails(self):
        cfg = dict(CFG, drive_root=str(self.tmp / "H_missing") + os.sep, drive_read_file="", vault_config="")
        r = MH.check_drive(cfg)
        self.assertEqual(r["status"], "FAIL")
        self.assertIn("re-seat", r["detail"])

    def test_drive_ok(self):
        h = self.tmp / "H"
        (h / "Ledger").mkdir(parents=True)
        (h / "Card Vault").mkdir()
        (h / "README.txt").write_text("hi", encoding="utf-8")
        cfg = dict(CFG, drive_root=str(h), drive_read_file=str(h / "README.txt"), drive_folders=[str(h / "Ledger"), str(h / "Card Vault")],
                   vault_config="")
        self.assertEqual(MH.check_drive(cfg)["status"], "PASS")

    def fake_checks(self, statuses):
        return lambda cfg, now, dry, running: [{"name": f"c{i}", "status": s, "detail": "d"} for i, s in enumerate(statuses)]

    def test_run_fail_alerts_once_and_writes_status(self):
        sent = []
        args = mock.Mock(dry_run=False)
        rc = MH.run(args, checks_fn=self.fake_checks(["PASS", "FAIL"]), alert_fn=lambda d, log: sent.append(d) or {"email": True, "text": False},
                    now=self.NOW)
        self.assertEqual(rc, 2)
        self.assertEqual(len(sent), 1)
        day = time.strftime("%Y-%m-%d", time.localtime(self.NOW))
        d = json.loads((chain.STATE_DIR / "health" / f"morning_health_{day}.json").read_text(encoding="utf-8"))
        self.assertEqual(d["result"], "FAIL")
        self.assertTrue(d["alert"]["email"])
        self.assertEqual(d["version"], MH.VERSION)
        self.assertIn("pc", d)
        self.assertTrue((chain.STATE_DIR / "health" / "morning_health_latest.json").exists())

    def test_alert_is_sent_once_per_morning_and_recorded(self):
        sent = []
        fn = lambda d, log: sent.append(d) or {"email": True, "text": False}
        MH.run(mock.Mock(dry_run=False), checks_fn=self.fake_checks(["FAIL"]), alert_fn=fn, now=self.NOW)
        day = time.strftime("%Y-%m-%d", time.localtime(self.NOW))
        first = json.loads((chain.STATE_DIR / "health" / f"morning_health_{day}.json").read_text(encoding="utf-8"))["alert"]
        self.assertTrue(first["sent"])
        self.assertTrue(first["sent_at"])
        self.assertEqual(MH.already_alerted(day), first["sent_at"])
        MH.run(mock.Mock(dry_run=False), checks_fn=self.fake_checks(["FAIL"]), alert_fn=fn, now=self.NOW + 60)   # re-run: no 2nd alert
        self.assertEqual(len(sent), 1)
        again = json.loads((chain.STATE_DIR / "health" / f"morning_health_{day}.json").read_text(encoding="utf-8"))["alert"]
        self.assertEqual((again["sent"], again["sent_at"]), (True, first["sent_at"]))
        MH.run(mock.Mock(dry_run=False), checks_fn=self.fake_checks(["PASS"]), alert_fn=fn, now=self.NOW + 120)
        self.assertEqual(json.loads((chain.STATE_DIR / "health" / "morning_health_latest.json").read_text(encoding="utf-8"))["alert"]["sent_at"],
                         first["sent_at"])

    def test_failed_send_is_not_marked_sent(self):
        MH.run(mock.Mock(dry_run=False), checks_fn=self.fake_checks(["FAIL"]), alert_fn=lambda d, log: {"email": False, "text": False},
               now=self.NOW)
        day = time.strftime("%Y-%m-%d", time.localtime(self.NOW))
        self.assertIsNone(MH.already_alerted(day))

    def test_run_pass_and_warn_do_not_alert(self):
        sent = []
        for sts, code in ((["PASS"], 0), (["PASS", "WARN"], 1)):
            rc = MH.run(mock.Mock(dry_run=False), checks_fn=self.fake_checks(sts), alert_fn=lambda d, log: sent.append(d), now=self.NOW)
            self.assertEqual(rc, code)
        self.assertEqual(sent, [])

    def test_dry_run_never_alerts_and_writes_separate_file(self):
        sent = []
        MH.run(mock.Mock(dry_run=True), checks_fn=self.fake_checks(["FAIL"]), alert_fn=lambda d, log: sent.append(d), now=self.NOW)
        self.assertEqual(sent, [])
        self.assertTrue((chain.STATE_DIR / "health" / "morning_health_latest_dryrun.json").exists())
        self.assertFalse((chain.STATE_DIR / "health" / "morning_health_latest.json").exists())

    def test_chain_reads_status(self):
        day = "2026-10-24"
        self.assertEqual(MH.read_status_for_chain(day)[0], "info")
        p, _ = MH.status_paths(day, False)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"result": "FAIL", "when": "Sat 10/24 04:45 AM",
                                 "checks": [{"name": "H: drive", "status": "FAIL", "detail": "H:\\ is not there"}]}), encoding="utf-8")
        lvl, line = MH.read_status_for_chain(day)
        self.assertEqual(lvl, "warn")
        self.assertIn("H: drive FAIL", line)
        p.write_text(json.dumps({"result": "PASS", "when": "x", "checks": []}), encoding="utf-8")
        self.assertEqual(MH.read_status_for_chain(day)[0], "ok")

    def test_health_check_never_starts_a_bot(self):
        src = (ROOT / "morning_health_check.py").read_text(encoding="utf-8")
        code = src.split('"""', 2)[2]
        for bad in ("Popen", "schtasks", "Start-ScheduledTask", "bot_job_runner", "run_chain", "os.system", "taskkill"):
            self.assertNotIn(bad, code, bad)


if __name__ == "__main__":
    unittest.main()
