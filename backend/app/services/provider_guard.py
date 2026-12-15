"""外部登记站点的单进程节流与熔断。

节流保证相邻调用至少间隔指定秒数；连续可重试失败达到阈值后打开熔断，
冷却期内快速失败，避免整个地址批次连续撞验证码。
"""
from threading import Lock
import time


class CircuitOpen(RuntimeError):
    pass


class ThrottleCircuit:
    def __init__(self, *, min_interval=0, failure_threshold=3, cooldown=120,
                 clock=time.monotonic, sleeper=time.sleep):
        self.min_interval = max(0.0, float(min_interval))
        self.failure_threshold = max(1, int(failure_threshold))
        self.cooldown = max(1.0, float(cooldown))
        self.clock, self.sleeper = clock, sleeper
        self.lock = Lock()
        self.last_start = 0.0
        self.failures = 0
        self.open_until = 0.0
        self.last_reason = ""

    def before(self):
        now = self.clock()
        with self.lock:
            if self.open_until > now:
                raise CircuitOpen(
                    f"OpenCorporates 连续失败，冷却 {round(self.open_until - now)} 秒")
            if self.open_until and self.open_until <= now:
                self.open_until, self.failures = 0.0, 0
            target = max(now, self.last_start + self.min_interval)
            self.last_start = target
        if target > now:
            self.sleeper(target - now)

    def success(self):
        with self.lock:
            self.failures = 0
            self.open_until = 0.0
            self.last_reason = ""

    def failure(self, reason=""):
        now = self.clock()
        with self.lock:
            self.failures += 1
            self.last_reason = str(reason or type(reason).__name__)[:200]
            if self.failures >= self.failure_threshold:
                self.open_until = now + self.cooldown

    def snapshot(self):
        now = self.clock()
        with self.lock:
            return {
                "open": self.open_until > now,
                "cooldown_seconds": round(max(0, self.open_until - now), 1),
                "failures": self.failures,
                "last_reason": self.last_reason,
            }
