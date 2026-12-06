"""Fallback model prices for calls Langfuse did not price.

Ported from the archived ``feat/usage-tracking`` branch and keyed by model name only, since a
Langfuse generation records the model but not the provider. A model with no price yields an
unknown cost rather than zero, so the Usage tab never claims a call was free when it was merely
unpriced.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

import yaml

_YAML = Path(__file__).with_name("pricing.yaml")


@dataclass(frozen=True)
class Price:
    """USD per one million tokens."""

    input_per_million: Optional[float] = None
    output_per_million: Optional[float] = None
    cached_input_per_million: Optional[float] = None
    free_tier: bool = False

    @property
    def known(self) -> bool:
        if self.free_tier:
            return True
        return self.input_per_million is not None and self.output_per_million is not None


def model_key(model: Optional[str]) -> str:
    """Environment-variable stem for a model name: gpt-oss:120b -> GPT_OSS_120B."""
    return re.sub(r"[^0-9A-Za-z]+", "_", model or "").strip("_").upper()


def _env_float(name: str) -> Optional[float]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _env_bool(name: str) -> Optional[bool]:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return None
    return raw in {"1", "true", "yes", "on"}


def _load_yaml() -> dict[str, Any]:
    try:
        return yaml.safe_load(_YAML.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}


@lru_cache(maxsize=1)
def _catalogue() -> dict[str, Price]:
    out: dict[str, Price] = {}
    for model, spec in (_load_yaml().get("models") or {}).items():
        spec = spec or {}
        out[str(model).lower()] = Price(
            input_per_million=spec.get("input_per_million"),
            output_per_million=spec.get("output_per_million"),
            cached_input_per_million=spec.get("cached_input_per_million"),
            free_tier=bool(spec.get("free_tier", False)),
        )
    return out


def reload() -> None:
    """Forget the cached catalogue. Tests call this after changing the environment."""
    _catalogue.cache_clear()


def _base_price(model: str) -> Optional[Price]:
    catalogue = _catalogue()
    name = model.lower()
    if name in catalogue:
        return catalogue[name]
    # "openai/gpt-4o-mini" or "gpt-4o-mini-2024-07-18" still match "gpt-4o-mini".
    tail = name.rsplit("/", 1)[-1]
    if tail in catalogue:
        return catalogue[tail]
    for known in sorted(catalogue, key=len, reverse=True):
        if tail.startswith(known):
            return catalogue[known]
    return None


def price_for(model: Optional[str]) -> Optional[Price]:
    """The effective price for a model, environment overrides applied, or None."""
    if not model:
        return None
    base = _base_price(model)
    key = model_key(model)

    model_in = _env_float(f"LLM_PRICE_{key}_INPUT_PER_MILLION")
    model_out = _env_float(f"LLM_PRICE_{key}_OUTPUT_PER_MILLION")
    model_cached = _env_float(f"LLM_PRICE_{key}_CACHED_INPUT_PER_MILLION")
    model_free = _env_bool(f"LLM_PRICE_{key}_FREE_TIER")

    inp = model_in if model_in is not None else _env_float("LLM_PRICE_INPUT_PER_MILLION")
    out = model_out if model_out is not None else _env_float("LLM_PRICE_OUTPUT_PER_MILLION")
    cached = model_cached if model_cached is not None else _env_float("LLM_PRICE_CACHED_INPUT_PER_MILLION")

    if base is None and inp is None and out is None and model_free is None:
        return None

    return Price(
        input_per_million=inp if inp is not None else (base.input_per_million if base else None),
        output_per_million=out if out is not None else (base.output_per_million if base else None),
        cached_input_per_million=cached if cached is not None else (base.cached_input_per_million if base else None),
        free_tier=model_free if model_free is not None else (base.free_tier if base else False),
    )


def estimate_cost(
    model: Optional[str],
    input_tokens: Optional[int],
    output_tokens: Optional[int],
    cached_input_tokens: Optional[int] = None,
) -> Optional[float]:
    """Estimate one call's cost in USD, or None when the model is unpriced.

    ``input_tokens`` already includes cached tokens, so those are taken out of the billable input
    and charged at the cached rate (the input rate when no cached rate is set).
    """
    price = price_for(model)
    if price is None or not price.known:
        return None
    if price.free_tier:
        return 0.0
    if input_tokens is None and output_tokens is None:
        return None
    cached_tokens = cached_input_tokens or 0
    billable_input = max((input_tokens or 0) - cached_tokens, 0)
    cached_rate = price.cached_input_per_million
    if cached_rate is None:
        cached_rate = price.input_per_million
    cost = (
        billable_input * (price.input_per_million or 0.0)
        + cached_tokens * (cached_rate or 0.0)
        + (output_tokens or 0) * (price.output_per_million or 0.0)
    ) / 1_000_000
    return round(cost, 8)
