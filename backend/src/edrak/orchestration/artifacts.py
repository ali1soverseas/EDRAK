"""Persistence helpers for artifacts consumed by the evaluation pipeline."""

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_ARTIFACT_COMPONENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def _safe_artifact_component(value: object) -> str:
    value = str(value)
    if _ARTIFACT_COMPONENT.fullmatch(value):
        return value
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _include_customer_trends_result(
    output_path: Path, payload: dict[str, Any]
) -> dict[str, Any]:
    if payload.get("worker") != "customer_trends":
        return payload
    try:
        existing = json.loads(output_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return payload
    if not isinstance(existing, dict):
        return payload

    full_result = None
    if "brief" in existing and "control_summary" in existing:
        full_result = existing
    else:
        metadata = existing.get("metadata")
        if isinstance(metadata, dict):
            full_result = metadata.get("customer_trends_result")
    if not isinstance(full_result, dict):
        return payload

    enriched = dict(payload)
    metadata = dict(enriched.get("metadata") or {})
    metadata["customer_trends_result"] = full_result
    enriched["metadata"] = metadata
    return enriched


def save_task_artifacts(task: Any, result: Any) -> None:
    """Persist one worker task in the evaluator's expected directory layout."""

    task_dir = (
        Path("artifacts")
        / "runs"
        / _safe_artifact_component(task.parent_request_id)
        / _safe_artifact_component(task.worker.value)
        / f"{_safe_artifact_component(task.task_id)}.a{task.attempt}"
    )
    try:
        task_dir.mkdir(parents=True, exist_ok=True)
        (task_dir / "input.json").write_text(
            json.dumps(task.model_dump(mode="json"), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        output_path = task_dir / "output.json"
        output = result.model_dump(mode="json")
        output = _include_customer_trends_result(output_path, output)
        output_path.write_text(
            json.dumps(output, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as exc:  # artifact persistence must not fail the worker run
        logger.warning("Could not save worker task artifacts to %s: %s", task_dir, exc)