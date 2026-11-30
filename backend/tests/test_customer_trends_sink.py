import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from edrak.agents.customer_trends.schemas.findings import (
    Confidence,
    ControlSummary,
    CustomerTrendsResult,
    EvidenceRef,
)
from edrak.agents.customer_trends.schemas.task import brief_from_task
from edrak.agents.customer_trends.store.evidence_store import EvidenceStore
from edrak.agents.customer_trends.store.sink import LocalSink
from edrak.contracts import (
    BusinessContext,
    CompanyProfile,
    ResearchTask,
    UseCase,
    WorkerType,
)
from edrak.orchestration.artifacts import save_task_artifacts
from edrak.orchestration.nodes import _write_json_artifact


def _result(attempt: int) -> CustomerTrendsResult:
    task = ResearchTask(
        parent_request_id="parent-request",
        task_id="task-id",
        worker=WorkerType.CUSTOMER_TRENDS,
        goal="Understand customer sentiment about AI products.",
        focus="Customer trends and sentiment.",
        company_profile=CompanyProfile(name="NVIDIA"),
        business_context=BusinessContext(
            use_case=UseCase.COMPETITIVE_INTELLIGENCE,
            targets=["AMD", "Intel"],
        ),
        attempt=attempt,
    )
    brief = brief_from_task(task)
    return CustomerTrendsResult(
        task_id=brief.task_id,
        run_id=brief.run_id,
        brief=brief,
        evidence_ref=EvidenceRef(store_path="data/evidence.db", run_id=brief.run_id, count=0),
        control_summary=ControlSummary(
            status="insufficient",
            headline="",
            overall_confidence=Confidence.LOW,
            findings_count=0,
            evidence_count=0,
        ),
        created_at=datetime.now(UTC),
    )


def test_customer_results_use_per_attempt_output_artifacts(
    tmp_path: Path,
) -> None:
    store = Mock(spec=EvidenceStore)
    sink = LocalSink(
        store,
        tmp_path,
        parent_request_id="parent-request",
    )

    first_result = _result(1)
    retry_result = _result(2)
    first = Path(sink.write_result(first_result))
    retry = Path(sink.write_result(retry_result))
    first_path = (
        tmp_path / "runs" / "parent-request" / "customer_trends" / "task-id.a1" / "output.json"
    )
    retry_path = (
        tmp_path / "runs" / "parent-request" / "customer_trends" / "task-id.a2" / "output.json"
    )

    assert first == first_path and retry == retry_path
    assert not (tmp_path / "runs" / "parent-request" / "customer_trends_tracing.json").exists()
    assert json.loads(first.read_text(encoding="utf-8"))["run_id"] == first_result.run_id
    assert json.loads(retry.read_text(encoding="utf-8"))["run_id"] == retry_result.run_id
    assert sink.read_result(first_result.run_id) == first_result
    assert sink.read_result(retry_result.run_id) == retry_result
    assert store.register_result.call_count == 2


def test_full_result_survives_both_worker_output_writers(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    store = Mock(spec=EvidenceStore)
    sink = LocalSink(store, tmp_path / "artifacts", parent_request_id="parent-request")
    result = _result(1)
    output_path = Path(sink.write_result(result))
    worker_payload = {
        "task_id": result.task_id,
        "worker": "customer_trends",
        "status": "completed",
        "metadata": {"artifact": {"result_location": str(output_path)}},
    }
    task = SimpleNamespace(
        parent_request_id="parent-request",
        worker=SimpleNamespace(value="customer_trends"),
        task_id=result.task_id,
        attempt=1,
        model_dump=lambda mode: {"task_id": result.task_id},
    )
    worker_result = SimpleNamespace(model_dump=lambda mode: worker_payload)

    save_task_artifacts(task, worker_result)
    _write_json_artifact(output_path.parent, "output", worker_payload)

    saved = json.loads(output_path.read_text(encoding="utf-8"))
    assert saved["metadata"]["customer_trends_result"] == result.model_dump(mode="json")
    assert sink.read_result(result.run_id) == result


def test_legacy_result_artifacts_remain_readable(tmp_path: Path) -> None:
    store = Mock(spec=EvidenceStore)
    sink = LocalSink(store, tmp_path, parent_request_id="parent-request")
    result = _result(1)
    legacy_trace = tmp_path / "runs" / "parent-request" / "customer_trends_tracing.json"
    legacy_trace.parent.mkdir(parents=True)

    legacy_trace.write_text(
        json.dumps({"results": {result.run_id: result.model_dump(mode="json")}}),
        encoding="utf-8",
    )
    assert sink.read_result(result.run_id) == result

    legacy_trace.unlink()
    legacy_result = legacy_trace.with_name(f"customer_trends_{result.run_id}_result.json")
    legacy_result.write_text(result.model_dump_json(), encoding="utf-8")
    assert sink.read_result(result.run_id) == result
