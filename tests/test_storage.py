import tempfile
import os
import ctypes
import threading
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from rpa_monitor import storage


class StorageTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows file sharing")
    def test_real_read_handle_held_beyond_old_retry_budget_is_retried(self):
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                      ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "state.json"
            target.write_text("original")
            handle = kernel.CreateFileW(str(target), 0x80000000, 3, None, 3, 0x80, None)
            self.assertNotEqual(handle, ctypes.c_void_p(-1).value)
            release = threading.Timer(0.8, lambda: kernel.CloseHandle(handle))
            release.start()
            try:
                storage._atomic_write_text(target, "latest")
            finally:
                release.join()
            self.assertEqual(target.read_text(), "latest")
            self.assertEqual(list(Path(folder).glob("*.tmp")), [])

    def test_permanent_write_failure_preserves_original_and_cleans_temporary_file(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "state.json"
            target.write_text("original")
            with patch.object(storage.os, "replace", side_effect=PermissionError(13, "test")), patch.object(storage, "WRITE_RETRY_SECONDS", 0.02):
                with self.assertRaises(PermissionError):
                    storage._atomic_write_text(target, "latest")
            self.assertEqual(target.read_text(), "original")
            self.assertEqual(list(Path(folder).glob("*.tmp")), [])

    def test_diagnostics_store_codes_and_locations_without_error_message(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(storage, "DATA_DIR", Path(folder)):
            try:
                raise PermissionError(13, "test-sensitive-message")
            except PermissionError as error:
                reference = storage.record_diagnostic("test:save", error)
            raw = Path(folder, "operation_errors.ndjson").read_text()
            saved = json.loads(raw)
            self.assertEqual(saved["id"], reference)
            self.assertEqual(saved["errorType"], "PermissionError")
            self.assertEqual(saved["errno"], 13)
            self.assertTrue(saved["frames"])
            self.assertNotIn("test-sensitive-message", raw)

    def test_atomic_write_retries_a_short_windows_file_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "state.json"
            real_replace = storage.os.replace
            calls = 0

            def briefly_locked(source, destination):
                nonlocal calls
                calls += 1
                if calls < 3:
                    raise PermissionError(32, "file is in use")
                real_replace(source, destination)

            with patch.object(storage.os, "replace", side_effect=briefly_locked), patch.object(storage.time, "sleep"):
                storage._atomic_write_text(target, '{"ok": true}')

            self.assertEqual(calls, 3)
            self.assertEqual(target.read_text(encoding="utf-8"), '{"ok": true}')
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
