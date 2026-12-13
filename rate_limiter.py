"""Access control (private whitelist vs public mode) and per-user rate limiting."""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque


class AccessController:
    """Controls which Telegram users are permitted to interact with the bot."""

    def __init__(self, allowed_user_ids: frozenset[int] | set[int] | None = None) -> None:
        self.allowed_user_ids = frozenset(allowed_user_ids or ())

    @property
    def is_public_mode(self) -> bool:
        """True when whitelist is empty (public deployment)."""
        return len(self.allowed_user_ids) == 0

    def is_allowed(self, user_id: int) -> bool:
        """Return True if user_id may use the bot."""
        if self.is_public_mode:
            return user_id > 0
        return user_id in self.allowed_user_ids


class SlidingWindowRateLimiter:
    """Thread-safe per-user sliding-window request limiter."""

    def __init__(self, max_requests: int, window_sec: int) -> None:
        if max_requests <= 0 or window_sec <= 0:
            raise ValueError("max_requests and window_sec must be positive")
        self.max_requests = max_requests
        self.window_sec = window_sec
        self._buckets: dict[int, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check_and_consume(
        self,
        user_id: int,
        *,
        now: float | None = None,
    ) -> tuple[bool, int]:
        """Consume one request slot if within limit; return (allowed, retry_after_sec)."""
        ts = time.monotonic() if now is None else float(now)
        cutoff = ts - self.window_sec
        with self._lock:
            bucket = self._buckets[user_id]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                retry_after = max(1, int(self.window_sec - (ts - bucket[0])) + 1)
                return False, retry_after
            bucket.append(ts)
            return True, 0
