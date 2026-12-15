"""本地存储上限回归。"""
from unittest import TestCase
from unittest.mock import patch
from pathlib import Path

from backend.app import storage_guard
from backend.app.storage.local_case_store import ApiError
from backend.tests.tempdir import temporary_directory


class StorageGuardTest(TestCase):
    def tearDown(self):
        storage_guard._cache.clear()

    def test_limit_blocks_when_projected_usage_exceeds_cap(self):
        with temporary_directory() as directory:
            root = Path(directory)
            (root / "a.bin").write_bytes(b"x" * 60)
            with patch.dict(storage_guard.os.environ, {"BOND_STORAGE_LIMIT_BYTES": "100"}, clear=False):
                storage_guard.ensure_capacity(root, 30)
                with self.assertRaises(ApiError) as raised:
                    storage_guard.ensure_capacity(root, 41)
            self.assertEqual(raised.exception.status, 507)
            self.assertIn("上限", raised.exception.detail)

    def test_zero_or_missing_limit_is_unlimited(self):
        with temporary_directory() as directory:
            root = Path(directory)
            with patch.dict(storage_guard.os.environ, {"BOND_STORAGE_LIMIT_BYTES": "0"}, clear=False):
                storage_guard.ensure_capacity(root, 10 ** 12)
