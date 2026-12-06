"""A pool of API keys that spreads concurrent model calls across them.

NVIDIA NIM rate-limits and queues per key, so a brief whose workers run in
parallel on one key waits on that key. With several keys configured, each call
takes the key with the fewest calls in flight; a key that answered 429 sits out
a short cooldown while the others carry the load.

Keys are never logged, only their position in the pool.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Iterator

# Seconds a key sits out after a 429.
RATE_LIMIT_COOLDOWN_S = 20.0


class KeyPool:
    def __init__(self, keys: list[str]) -> None:
        unique: list[str] = []
        for key in keys:
            key = (key or "").strip()
            if key and key not in unique:
                unique.append(key)
        self.keys = unique
        self._in_flight = [0] * len(unique)
        self._cooling_until = [0.0] * len(unique)
        self._next = 0
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self.keys)

    def _pick(self, exclude: set[int]) -> int:
        """The least busy key not cooling down, round-robin among equals."""
        now = time.monotonic()
        size = len(self.keys)
        order = [(self._next + step) % size for step in range(size)]
        candidates = [i for i in order if i not in exclude and self._cooling_until[i] <= now]
        if not candidates:
            # Everything is cooling down or excluded: take the one free soonest.
            allowed = [i for i in order if i not in exclude] or order
            candidates = [min(allowed, key=lambda i: self._cooling_until[i])]
        index = min(candidates, key=lambda i: self._in_flight[i])
        self._next = (index + 1) % size
        return index

    @contextmanager
    def lease(self, exclude: set[int] | None = None) -> Iterator[tuple[int, str]]:
        """Hold a key for one call. Yields (pool index, key)."""
        with self._lock:
            index = self._pick(exclude or set())
            self._in_flight[index] += 1
        try:
            yield index, self.keys[index]
        finally:
            with self._lock:
                self._in_flight[index] -= 1

    def cool_down(self, index: int, seconds: float = RATE_LIMIT_COOLDOWN_S) -> None:
        with self._lock:
            self._cooling_until[index] = time.monotonic() + seconds


_pools: dict[tuple[str, ...], KeyPool] = {}
_pools_lock = threading.Lock()


def shared_pool(keys: list[str]) -> KeyPool:
    """One pool object per distinct key list, so in-flight counts are shared
    by every model built over the same keys."""
    pool = KeyPool(keys)
    signature = tuple(pool.keys)
    with _pools_lock:
        return _pools.setdefault(signature, pool)
