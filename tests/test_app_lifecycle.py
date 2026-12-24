import ctypes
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
    def test_tray_shutdown_releases_owned_children_and_lock(self):
        self.check_exit("exit")

    def test_restart_waiter_outlives_old_job_and_reacquires_lock(self):
        self.check_exit("restart")

    def test_abrupt_process_exit_releases_job_and_instance(self):
        self.check_exit("crash")

    def check_exit(self, action):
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
            (location / "web/dist/live").mkdir(parents=True)
            (location / "web/dist/live/index.html").write_text("test only")
            script = """
import os, sys, time, subprocess
from pathlib import Path
from unittest.mock import patch
root, folder, action = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
sys.path[:0] = [str(root), str(root / 'src')]
from app import web_console as app
app.ROOT = app.DATA_DIR = folder
app._EVENT = 'Local\\\\SentinelTest' + folder.name
app._message = lambda text: print(text, file=sys.stderr, flush=True)
real_spawn = subprocess.Popen
def spawn(command, **kwargs):
    if '--restart-after' in command:
        setup = ("import sys; from pathlib import Path; sys.path[:0]=" + repr(sys.path[:2])
                 + "; from app import web_console as app; app.ROOT=app.DATA_DIR=Path(" + repr(str(folder))
                 + "); app._EVENT=" + repr(app._EVENT) + "; ")
        replacement = (setup + "import os; instance=app.Instance(); assert instance.acquire(); instance.close(); "
                       + "(app.ROOT/'ready.tmp').write_text(str(os.getppid())+' '+str(os.getpid())); "
                       + "(app.ROOT/'ready.tmp').replace(app.ROOT/'ready')")
        waiter = setup + "raise SystemExit(app.restart_after_process(" + command[-1] + "," + repr([sys.executable,'-c',replacement]) + "))"
        command = [sys.executable, '-c', waiter]
    return real_spawn(command, **kwargs)

class IsolatedHost:
    def __init__(self, instance):
        self.instance = instance

    def run(self):
        # Both levels must remain in the original Windows Job.
        subprocess.Popen([sys.executable, '-c',
            "import os,sys,subprocess,time; from pathlib import Path; "
            "child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']); "
            "Path('pids.tmp').write_text(str(os.getpid())+' '+str(child.pid)); "
            "Path('pids.tmp').replace('pids'); time.sleep(30)"], cwd=folder)
        deadline = time.monotonic() + 15
        while not (folder/'go').exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        if action == 'restart':
            app.start_restart_waiter()
        if action == 'crash':
            os._exit(7)
        return 0

with patch.object(app, 'WebConsole', IsolatedHost), patch.object(app.subprocess, 'Popen', side_effect=spawn):
    raise SystemExit(app.main())
"""
            child = subprocess.Popen(
                [sys.executable, "-B", "-X", "utf8", "-c", script, str(root), folder, action],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
            handles = []
            try:
                deadline = time.monotonic() + 12
                while not (location / "pids").exists() and child.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.02)
                if not (location / "pids").exists():
                    child.kill()
                    _, errors = child.communicate(timeout=5)
                    self.fail("Isolated host startup failed: " + errors.decode("utf-8", errors="replace"))
                for pid in (location / "pids").read_text().split():
                    handle = kernel.OpenProcess(0x100000, False, int(pid))
                    self.assertTrue(handle, "expected a running child before shutdown")
                    handles.append(handle)
                self.assertEqual(len(handles), 2)
                (location / "go").touch()
                _, errors = child.communicate(timeout=8)
                self.assertEqual(child.returncode, 7 if action == "crash" else 0, errors.decode("utf-8", "replace"))
                for handle in handles:
                    self.assertEqual(kernel.WaitForSingleObject(handle, 3000), 0, "owned process remained after exit")
                if action == "restart":
                    deadline = time.monotonic() + 10
                    while not (location / "ready").exists() and time.monotonic() < deadline:
                        time.sleep(0.05)
                    self.assertTrue((location / "ready").exists(), "replacement failed to acquire original lock")
                    # Both helpers inherit the temporary working directory. A marker alone does
                    # not mean Windows has released that directory for TemporaryDirectory cleanup.
                    for pid in (location / "ready").read_text().split():
                        handle = kernel.OpenProcess(0x100000, False, int(pid))
                        if not handle:
                            self.assertEqual(ctypes.get_last_error(), 87, "cannot inspect restart helper")
                            continue
                        handles.append(handle)
                        self.assertEqual(kernel.WaitForSingleObject(handle, 5000), 0, "restart helper remained")
                self.assertFalse((location / "qt_console.lock").exists(), "instance lock was not released")
            finally:
                if child.poll() is None:
                    child.kill()
                    child.communicate()
                for handle in handles:
                    kernel.CloseHandle(handle)
