"""A corrupt evidence file must never replace a review or cause a hanging scan."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.recover_plan_review import checkpoint, recover


class ReadOnlyRecoveryTests(unittest.TestCase):
    def test_missing_evidence_does_not_create_data(self):
        with TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                recover(Path(folder))
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_rejects_cyclic_page_chain(self):
        end = datetime(2026, 1, 1)
        raw = bytearray(4096 * 4)
        raw[:18] = b"SQLite format 3\x00\x10\x00"
        marker = b'"as_of":"' + end.isoformat().encode() + b'"'
        raw[100:100+len(marker)] = marker
        # Trunk 2 contains pages 3 and 4. Page 4 points back to itself.
        for offset, value in ((32, 2), (36, 3), (4100, 2), (4104, 3),
                              (4108, 4), (8192, 4), (12288, 4)):
            raw[offset:offset+4] = value.to_bytes(4, "big")
        with self.assertRaises(ValueError):
            checkpoint(bytes(raw), end)
