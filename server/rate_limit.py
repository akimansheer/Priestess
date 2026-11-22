import math
from threading import Lock
from time import monotonic


class MessageRateLimit:
    def __init__(self, per_minute: int):
        self.capacity = per_minute
        self.refill_per_second = per_minute / 60
        self.buckets: dict[int, tuple[float, float]] = {}
        self.lock = Lock()
        self.cleanup_at = 0.0

    def take(self, device_id: int) -> int | None:
        with self.lock:
            now = monotonic()
            if now >= self.cleanup_at:
                self.buckets = {
                    device: bucket for device, bucket in self.buckets.items() if now - bucket[1] < 60
                }
                self.cleanup_at = now + 60
            tokens, updated = self.buckets.get(device_id, (self.capacity, now))
            tokens = min(self.capacity, tokens + (now - updated) * self.refill_per_second)
            if tokens < 1:
                self.buckets[device_id] = (tokens, now)
                return max(1, math.ceil((1 - tokens) / self.refill_per_second))
            self.buckets[device_id] = (tokens - 1, now)
            return None
