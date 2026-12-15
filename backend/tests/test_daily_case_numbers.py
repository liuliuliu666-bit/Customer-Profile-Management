"""验证北京时间日序号、迁移、并发和事务失败后的可重用序号。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from backend.app.storage import local_case_store as cases


class DailyCaseNumbers(TestCase):
    def test_beijing_midnight(self):
        self.assertEqual(cases.beijing_day(datetime(2026, 11, 28, 15, 59, 59, tzinfo=timezone.utc)), "20261128")
        self.assertEqual(cases.beijing_day(datetime(2026, 11, 28, 16, 0, tzinfo=timezone.utc)), "20261129")

    def test_sequence_fills_gaps_caps_at_1000_and_rolls_to_next_day(self):
        """序号 001–1000（3 位起）：优先递补空位（含删除释放的编号），满 1000 顺延下一天。"""
        with TemporaryDirectory() as directory:
            store = cases.Store(Path(directory))
            store.add_account("number-test", "synth-local-number")
            user, _ = store.login("number-test", "synth-local-number")
            owner = user["id"]

            def allocate(kind="client"):
                with store.db(write=True) as db:
                    return store.create_number(db, "", kind, "", owner)

            with patch.object(cases, "beijing_day", return_value="20261128"):
                with store.db(write=True) as db:
                    # 历史 2 位编号（01–99）仍视为对应序号 1–99 占位。
                    db.execute("INSERT INTO cases(case_no,owner_id,case_type,note,created_at) VALUES (?,?,?,?,?)",
                               ("2026112809", owner, "client", "", "2026-11-28T00:00:00Z"))
                    store.create_number(db, "K2026112800000001", "client", "", owner)
                # 事务失败回滚后序号可重用；当前只有 09 被占用，最小空位是 001。
                with self.assertRaises(RuntimeError):
                    with store.db(write=True) as db:
                        self.assertEqual(store.create_number(db, "", "client", "", owner), "20261128001")
                        raise RuntimeError("synthetic link failure")
                with ThreadPoolExecutor(max_workers=6) as pool:
                    numbers = list(pool.map(allocate, ["own", "client"] * 501))
                # 1002 个新档：当日空位 001–008、010–1000 共 999 个用尽后，顺延下一天 001–003。
                self.assertEqual(set(numbers),
                                 {f"20261128{seq:03d}" for seq in range(1, 1001)} - {"20261128009"}
                                 | {"20261129001", "20261129002", "20261129003"})
                # 当日 1000 已满：下一个档继续下一天 004。
                self.assertEqual(allocate(), "20261129004")
            # 删除释放编号后，同日新建递补空位而不是延顺；跨天不回补。
            store.delete_batch(user, ["20261128500"])
            with patch.object(cases, "beijing_day", return_value="20261128"):
                self.assertEqual(allocate(), "20261128500")
            with patch.object(cases, "beijing_day", return_value="20261129"):
                self.assertEqual(allocate(), "20261129005")
                with store.db(write=True) as db:
                    self.assertEqual(store.create_number(db, "", "client", "", owner, sequence=51),
                                     "20261129051")
            legacy = store.detail("K2026112800000001", user)
            self.assertEqual(legacy["case"]["case_no"], "K2026112800000001")

    def test_legacy_two_digit_numbers_still_recognized(self):
        """库中已有历史 2 位编号时：递补跳过其占位；sequence 命中同序号也视为占用。"""
        with TemporaryDirectory() as directory:
            store = cases.Store(Path(directory))
            store.add_account("legacy-test", "synth-local-legacy")
            user, _ = store.login("legacy-test", "synth-local-legacy")
            owner = user["id"]
            with patch.object(cases, "beijing_day", return_value="20261128"):
                with store.db(write=True) as db:
                    db.execute("INSERT INTO cases(case_no,owner_id,case_type,note,created_at) VALUES (?,?,?,?,?)",
                               ("2026112803", owner, "client", "", "2026-11-28T00:00:00Z"))
                    # 3 位新档：03 被历史编号占用，最小空位是 001。
                    self.assertEqual(store.create_number(db, "", "client", "", owner), "20261128001")
                    self.assertEqual(store.create_number(db, "", "client", "", owner), "20261128002")
                    # sequence=3 撞历史 2 位编号：回退递补到 004。
                    self.assertEqual(store.create_number(db, "", "client", "", owner, sequence=3),
                                     "20261128004")
                    # 历史 2 位与 3 位编号同序号共存时互相占用（两位 03 占序号 3，三位 003 不会再发出）。
                    db.execute("INSERT INTO cases(case_no,owner_id,case_type,note,created_at) VALUES (?,?,?,?,?)",
                               ("20261128003", owner, "client", "", "2026-11-28T00:00:00Z"))
                    self.assertEqual(store.create_number(db, "", "client", "", owner), "20261128005")

    def test_trash_archive_number_frees_original_and_restores(self):
        """删除后原编号立即释放供递补，恢复时改回原编号。"""
        with TemporaryDirectory() as directory:
            store = cases.Store(Path(directory))
            store.add_account("trash-test", "synth-local-trash", role="admin")
            user, _ = store.login("trash-test", "synth-local-trash")
            with store.db(write=True) as db:
                number = store.create_number(db, "", "client", "", user["id"])
            result = store.delete_batch(user, [number])
            self.assertEqual(result["deleted"], [number])
            # 删除后同日新建：递补拿到刚释放的编号。
            with patch.object(cases, "beijing_day", return_value=cases.beijing_day(
                    datetime.now(timezone.utc))):
                with store.db(write=True) as db:
                    self.assertEqual(store.create_number(db, "", "client", "", user["id"]), number)
            # 回收站档案改挂归档号，原编号保留在 display_no。
            trashed = store.list_cases(user, {"deleted": "1", "limit": "10"})
            self.assertEqual(trashed["items"][0]["display_no"], number)
            # 原编号已被占用：恢复被拒绝。
            with self.assertRaises(cases.ApiError):
                store.restore(user, trashed["items"][0]["case_no"])
            # 释放占用的新档后可以恢复。
            with store.db(write=True) as db:
                db.execute("DELETE FROM cases WHERE case_no=?", (number,))
            restored = store.restore(user, trashed["items"][0]["case_no"])
            self.assertEqual(restored["case"]["case_no"], number)
