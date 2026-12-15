"""并行 Worker 池的事务认领、独立 OCR 实例与恢复回归。"""
from pathlib import Path
from backend.tests.tempdir import temporary_directory
from threading import Lock
from time import sleep, time
from unittest import TestCase

from PIL import Image

from backend.app.storage.local_case_store import Store


class ProbeOCR:
    """共享并发计数的合成 OCR；每个 Worker 使用独立实例。"""

    def __init__(self, meter, delay=0.25):
        self.meter = meter
        self.delay = delay

    def __call__(self, _image):
        with self.meter.lock:
            self.meter.active += 1
            self.meter.peak = max(self.meter.peak, self.meter.active)
            self.meter.calls += 1
        sleep(self.delay)
        with self.meter.lock:
            self.meter.active -= 1
        return [], 1


class Meter:
    def __init__(self):
        self.lock = Lock()
        self.active = self.peak = self.calls = 0


class WorkerPoolTest(TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.meter = Meter()
        self.image = self.root / "sample.png"
        Image.new("RGB", (320, 200), "white").save(self.image)

    def build(self, workers=2):
        store = Store(self.root / "store", ProbeOCR(self.meter), ocr_factory=lambda: ProbeOCR(self.meter))
        store.add_account("owner", "synthetic-pass")
        self.user, _ = store.login("owner", "synthetic-pass")
        numbers = []
        for index in range(6):
            numbers.append(store.store_upload(
                self.user, [(f"sample-{index}.png", self.image.read_bytes())], kind="client")["case"]["case_no"])
        store.start_worker(workers)
        self.addCleanup(self.stop, store)
        return store, numbers

    @staticmethod
    def stop(store):
        store.stop.set()
        store.wake.set()
        for thread in store.threads:
            thread.join(timeout=5)

    def wait_done(self, store, numbers, timeout=20):
        deadline = time() + timeout
        while time() < deadline:
            statuses = [store.jobs(number, self.user)["items"][0]["status"] for number in numbers]
            if all(status in ("succeeded", "failed") for status in statuses):
                return statuses
            sleep(0.05)
        self.fail("worker pool did not finish")

    def test_two_workers_claim_each_case_once_and_overlap(self):
        store, numbers = self.build(workers=2)
        self.assertEqual((store.workers, len(store.threads)), (2, 2))
        statuses = self.wait_done(store, numbers)
        self.assertEqual(statuses, ["succeeded"] * len(numbers))
        # 每案一份原件只被识别一次，且两个 Worker 实际重叠执行。
        self.assertEqual(self.meter.calls, len(numbers))
        self.assertEqual(self.meter.peak, 2)
        for number in numbers:
            detail = store.detail(number, self.user)
            self.assertEqual(detail["case"]["doc_count"], 1)
            self.assertEqual(len(store.jobs(number, self.user)["items"]), 1)

    def test_single_worker_keeps_sequential_processing(self):
        store, numbers = self.build(workers=1)
        self.assertEqual(self.wait_done(store, numbers), ["succeeded"] * len(numbers))
        self.assertEqual(self.meter.peak, 1)

    def test_interrupted_job_is_requeued_and_case_original_kept(self):
        store, numbers = self.build(workers=1)
        self.wait_done(store, numbers)
        # 模拟进程在任务执行中退出：任务停在 running，原档案和原件仍在。
        with store.db(write=True) as db:
            db.execute("UPDATE jobs SET status='running', stage='read' WHERE case_no=?", (numbers[0],))
        reopened = Store(store.root, ProbeOCR(self.meter), ocr_factory=lambda: ProbeOCR(self.meter))
        user, _ = reopened.login("owner", "synthetic-pass")
        reopened.start_worker(1)
        self.addCleanup(self.stop, reopened)
        statuses = self.wait_done(reopened, [numbers[0]])
        self.assertEqual(statuses, ["succeeded"])
        self.assertEqual(reopened.detail(numbers[0], user)["case"]["doc_count"], 1)

    def test_cancel_and_retry_keep_archived_case(self):
        def broken(_image):
            raise RuntimeError("synthetic OCR failure")

        store = Store(self.root / "store", broken)
        store.add_account("owner", "synthetic-pass")
        user, _ = store.login("owner", "synthetic-pass")
        number = store.store_upload(user, [("one.png", self.image.read_bytes())], kind="client")["case"]["case_no"]
        cancelled = store.jobs(number, user)["items"][0]
        store.change_job(cancelled["id"], user, "cancel")
        self.assertEqual(store.detail(number, user)["case"]["doc_count"], 1)
        store.reprocess(number, user, False)
        store.recognize(store.claim())
        failed = store.jobs(number, user)["items"][0]
        self.assertEqual(failed["status"], "failed")
        store.change_job(failed["id"], user, "retry")
        retried = store.jobs(number, user)["items"][0]
        self.assertEqual((retried["id"], retried["status"]), (failed["id"], "queued"))
        self.assertEqual(store.detail(number, user)["case"]["doc_count"], 1)
        self.assertEqual(store.jobs(number, user)["items"][0]["status"], "queued")
