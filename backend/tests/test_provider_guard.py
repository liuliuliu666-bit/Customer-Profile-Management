"""OpenCorporates 节流和熔断的纯时间测试。"""
from unittest import TestCase

from backend.app.services.provider_guard import CircuitOpen, ThrottleCircuit


class ProviderGuardTest(TestCase):
    def setUp(self):
        self.now = [100.0]
        self.sleeps = []
        self.guard = ThrottleCircuit(
            min_interval=2, failure_threshold=3, cooldown=30,
            clock=lambda: self.now[0], sleeper=self.sleeps.append,
        )

    def test_requests_are_spaced(self):
        self.guard.before()
        self.now[0] += 0.5
        self.guard.before()
        self.assertEqual(self.sleeps, [1.5])

    def test_circuit_opens_and_half_opens_after_cooldown(self):
        for _ in range(3):
            self.guard.failure("captcha")
        with self.assertRaisesRegex(CircuitOpen, "冷却 30 秒"):
            self.guard.before()
        self.now[0] += 30
        self.guard.before()
        self.guard.success()
        self.assertFalse(self.guard.snapshot()["open"])
        self.assertEqual(self.guard.snapshot()["failures"], 0)
