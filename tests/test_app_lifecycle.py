import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from rpa_monitor import config


class RecoverySettingsTests(unittest.TestCase):
    def test_default_validation_and_settings_round_trip(self):
        self.assertEqual(config.recovery_batch_size(None), 50)
        self.assertEqual(config.recovery_batch_size("bad"), 50)
        self.assertEqual(config.recovery_batch_size(True), 50)
        self.assertEqual(config.recovery_batch_size(0), 1)
        self.assertEqual(config.recovery_batch_size(2000), 1000)
        with tempfile.TemporaryDirectory() as folder, patch.object(config, "SETTINGS_FILE", Path(folder) / "settings.json"), patch.object(config, "ensure_layout"):
            self.assertEqual(config.load_settings()["recovery_batch_size"], 50)
            config.save_settings({"recovery_batch_size": 125})
            self.assertEqual(config.load_settings()["recovery_batch_size"], 125)


@unittest.skipUnless(os.name == "nt", "Windows application process tree")
class ApplicationExitTests(unittest.TestCase):
    def test_sidebar_normal_exit_ends_tree_and_allows_restart(self):
        self.check_exit("sidebar", False)

    def test_tray_exit_with_stuck_queue_ends_tree_and_allows_restart(self):
        self.check_exit("tray", True)

    def test_restart_waiter_survives_job_shutdown_and_acquires_released_lock(self):
        self.check_exit("restart", False)

    def test_restart_waiter_survives_forced_shutdown_of_stuck_queue(self):
        self.check_exit("restart", True)

    def check_exit(self, action, stuck):
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        with tempfile.TemporaryDirectory() as folder:
            location = Path(folder)
            root = Path(__file__).resolve().parents[1]
            (location / ".env").write_text("")
            (location / "sleeper.py").write_text("import time; time.sleep(60)")
            (location / "worker.py").write_text("import os,time; from pathlib import Path; Path(" + repr(str(location / "worker.pid")) + ").write_text(str(os.getpid())); time.sleep(60)")
            def ps_quote(value): return "'" + str(value).replace("'", "''") + "'"
            ps = (
                "$child = Start-Process -FilePath " + ps_quote(sys.executable)
                + " -ArgumentList " + ps_quote('"' + str(location / "sleeper.py") + '"')
                + " -WindowStyle Hidden -PassThru\n"
                + "Set-Content -LiteralPath " + ps_quote(location / "grand.pid") + " -Value $child.Id\n"
                + "Start-Sleep -Seconds 60\n"
            )
            (location / "helper.ps1").write_text(ps, encoding="utf-8-sig")
            script = """
import os,sys,json,time,subprocess
from pathlib import Path
from unittest.mock import patch
os.environ['QT_QPA_PLATFORM']='offscreen'
sys.path[:0]=[sys.argv[1],str(Path(sys.argv[1])/'src')]
from PySide6.QtCore import QTimer
from app import qt_console as qt
folder=Path(sys.argv[2])
base=qt.MainWindow
real_run=base.run_cli
real_spawn=subprocess.Popen
def spawn(command,**kwargs):
    if '--restart-after' in command:
        replacement = "from PySide6.QtCore import QLockFile; from pathlib import Path; p=Path("+repr(str(folder))+ "); lock=QLockFile(str(p/'qt_console.lock')); assert lock.tryLock(1000); lock.unlock(); (p/'restarted.txt').write_text('ready')"
        waiter = "import sys; sys.path.insert(0,"+repr(sys.argv[1])+"); from app.qt_console import restart_after_process; raise SystemExit(restart_after_process("+command[-1]+","+repr([sys.executable,'-c',replacement])+"))"
        command=[sys.executable,'-c',waiter]
    if "rpa_monitor.cli" in command:
        command=[sys.executable,str(folder/"worker.py")]
    return real_spawn(command,**kwargs)
class Window(base):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.scheduler.stop()
        real_run(self,["status"],lambda _:None,"isolated worker")
        self.ps=subprocess.Popen(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(folder/'helper.ps1')],creationflags=subprocess.CREATE_NO_WINDOW)
        self.ready=QTimer(self)
        self.ready.timeout.connect(self.check_ready)
        self.ready.start(25)
    def check_ready(self):
        marker=folder/'grand.pid'
        if not marker.exists() or not (folder/"worker.pid").exists(): return
        # A marker can exist while its writer still holds it open or before
        # the PID has been flushed. Keep polling until BOTH reads succeed.
        try:
            grand=int(marker.read_text(encoding='utf-8-sig').strip())
            worker=int((folder/"worker.pid").read_text().strip())
        except (ValueError, OSError):
            return
        self.ready.stop()
        tmp=folder/'pids.tmp'
        tmp.write_text(json.dumps([os.getpid(),self.ps.pid,grand,worker]))
        tmp.replace(folder/'pids.json')
        if sys.argv[4]=='True': self.handling_updates.enqueue('stuck','resolved')
        QTimer.singleShot(300,self.trigger_exit)
    def trigger_exit(self):
        if sys.argv[3]=='restart': self.restart_button.click()
        elif sys.argv[3]=='sidebar': self.exit_button.click()
        else: self.tray.contextMenu().actions()[-1].trigger()
        if sys.argv[4]=='True': self.exit_deadline=time.monotonic()+0.2
with patch.object(qt,'ROOT',folder),patch.object(qt,'DATA_DIR',folder),patch.object(qt,'MainWindow',Window),patch.object(base,'run_cli'),patch.object(qt.subprocess,'Popen',side_effect=spawn):
    qt.main()
"""
            for attempt in range(2):
                for filename in ("pids.json", "grand.pid", "worker.pid", "restarted.txt"):
                    (location / filename).unlink(missing_ok=True)
                child = subprocess.Popen([sys.executable, "-X", "utf8", "-c", script, str(root), folder, action, str(stuck)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
                handles = []
                try:
                    deadline = time.monotonic() + 8
                    while not (location / "pids.json").exists() and child.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.02)
                    if not (location / "pids.json").exists():
                        child.kill()
                        _, diagnostic = child.communicate(timeout=5)
                        self.fail("GUI startup or descendant creation failed: " + diagnostic.decode("utf-8", errors="replace"))
                    pids = json.loads((location / "pids.json").read_text())
                    for pid in pids:
                        handle = kernel.OpenProcess(0x100000, False, pid)
                        self.assertTrue(handle, f"process {pid} should be alive before exit")
                        handles.append(handle)
                    stdout, stderr = child.communicate(timeout=8)
                    self.assertEqual(child.returncode, 0, stderr.decode("utf-8", errors="replace"))
                    for handle in handles:
                        self.assertEqual(kernel.WaitForSingleObject(handle, 3000), 0, "owned process remained after exit")
                    if action == "restart":
                        deadline = time.monotonic() + 8
                        while not (location / "restarted.txt").exists() and time.monotonic() < deadline: time.sleep(0.05)
                        self.assertTrue((location / "restarted.txt").exists(), "replacement must survive old job shutdown and acquire the instance lock")
                    self.assertFalse((location / "qt_console.lock").exists(), "the instance lock must be released")
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.communicate()
                    for handle in handles: kernel.CloseHandle(handle)
