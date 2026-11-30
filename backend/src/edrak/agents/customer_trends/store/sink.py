"""Hand-off of the worker's result package to the stages that read it (SPEC section 7)."""

import hashlib
import json
import re
from pathlib import Path
from typing import Protocol

from edrak.agents.customer_trends.schemas.findings import CustomerTrendsResult
from edrak.agents.customer_trends.store.evidence_store import EvidenceStore, UnknownRunError

_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_ARTIFACT_COMPONENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def _safe_artifact_component(value: str) -> str:
    if _ARTIFACT_COMPONENT.fullmatch(value):
        return value
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _attempt_of(run_id: str) -> int:
    match = re.search(r"\.a(\d+)$", run_id)
    return int(match.group(1)) if match else 1


class ResultSink(Protocol):
    def write_result(self, result: CustomerTrendsResult) -> str:
        """Persist the result and return its location."""
        ...

    def read_result(self, run_id: str) -> CustomerTrendsResult: ...


class LocalSink:
    """Stores attempt results in the task output artifact and registers each result.

    `parent_request_id` names the orchestrator request the run belongs to. A run started on its
    own (the CLI, the UI, the tests) has none, and its run id stands in for it.
    """

    def __init__(
        self,
        store: EvidenceStore,
        artifacts_dir: Path,
        *,
        parent_request_id: str | None = None,
    ) -> None:
        self._store = store
        self._root = artifacts_dir
        self._parent_request_id = parent_request_id

    def result_path(self, run_id: str, task_id: str | None = None) -> Path:
        if not _RUN_ID.fullmatch(run_id):
            raise ValueError(f"invalid run_id: {run_id!r}")
        request_id = self._request_id(run_id)
        if not _RUN_ID.fullmatch(request_id):
            raise ValueError(f"invalid parent_request_id: {request_id!r}")
        if task_id is None:
            try:
                task_id = self._store.run_summary(run_id).task_id
            except UnknownRunError:
                task_id = run_id.rsplit(".a", 1)[0] if ".a" in run_id else run_id
            if not isinstance(task_id, str):
                task_id = run_id.rsplit(".a", 1)[0] if ".a" in run_id else run_id
        task_folder = _safe_artifact_component(task_id)
        task_folder = f"{task_folder}.a{_attempt_of(run_id)}"
        return self._root / "runs" / request_id / "customer_trends" / task_folder / "output.json"

    def _request_id(self, run_id: str) -> str:
        return self._parent_request_id or run_id

    def write_result(self, result: CustomerTrendsResult) -> str:
        path = self.result_path(result.run_id, result.task_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        self._store.register_result(result.run_id, str(path))
        return str(path)

    def read_result(self, run_id: str) -> CustomerTrendsResult:
        path = self.result_path(run_id)
        if not path.is_file():
            return self._read_legacy_result(run_id)
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            raise ValueError(f"customer-trends result missing from {path}")
        if "brief" in record and "control_summary" in record:
            return CustomerTrendsResult.model_validate(record)
        metadata = record.get("metadata")
        if isinstance(metadata, dict) and isinstance(metadata.get("customer_trends_result"), dict):
            return CustomerTrendsResult.model_validate(metadata["customer_trends_result"])
        raise ValueError(f"customer-trends result missing from {path}")

    def _read_legacy_result(self, run_id: str) -> CustomerTrendsResult:
        legacy_path = (
            self._root
            / "runs"
            / self._request_id(run_id)
            / "customer_trends_tracing.json"
        )
        if legacy_path.is_file():
            record = json.loads(legacy_path.read_text(encoding="utf-8"))
            if isinstance(record, dict):
                results = record.get("results")
                if isinstance(results, dict):
                    result = results.get(run_id)
                    if result is not None:
                        return CustomerTrendsResult.model_validate(result)
        legacy_result_path = legacy_path.with_name(f"customer_trends_{run_id}_result.json")
        if legacy_result_path.is_file():
            return CustomerTrendsResult.model_validate_json(
                legacy_result_path.read_text(encoding="utf-8")
            )
        raise FileNotFoundError(self.result_path(run_id))
