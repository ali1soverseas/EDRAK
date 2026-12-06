"""Running independent model calls side by side."""

from __future__ import annotations

import contextvars
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable


def map_in_context(func: Callable[[Any], Any], items: list, max_workers: int) -> list:
    """`pool.map` that keeps this thread's context variables in every worker.

    A ThreadPoolExecutor thread starts with an empty context, so the trace IDs
    and the DeepEval parent span were lost and spans landed in "unscoped".
    Each item gets its own copy: one Context cannot be entered by two threads.
    Results come back in the order of `items`.
    """
    if len(items) <= 1 or max_workers <= 1:
        return [func(item) for item in items]
    with ThreadPoolExecutor(max_workers=min(max_workers, len(items))) as pool:
        futures = [
            pool.submit(contextvars.copy_context().run, func, item)
            for item in items
        ]
        return [future.result() for future in futures]


def llm_parallelism(floor: int = 1, ceiling: int | None = None) -> int:
    """How many model calls one stage may keep in flight.

    LLM_PARALLELISM when set, otherwise the number of pooled keys times
    LLM_CALLS_PER_KEY. Clamped to [floor, ceiling].
    """
    from edrak.core.config import settings

    value = settings.LLM_PARALLELISM
    if not value:
        try:
            from edrak.core.llm import nvidia_key_pool

            keys = 1 + len(nvidia_key_pool())
        except Exception:
            keys = 1
        value = keys * max(1, settings.LLM_CALLS_PER_KEY)
    value = max(floor, int(value))
    return min(value, ceiling) if ceiling else value
