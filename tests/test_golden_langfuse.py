"""Golden evaluation -> Langfuse pipeline: dataset sync, report -> scores, publish, webhook checks."""

import hashlib
import hmac
import json
from pathlib import Path

import pytest

from edrak.evaluation import golden_langfuse as gl


class Evaluation:
    def __init__(self, *, name, value, comment=None, metadata=None, data_type=None, config_id=None):
        self.name, self.value, self.comment, self.data_type = name, value, comment, data_type


class Item:
    def __init__(self, raw):
        self.id = raw["id"]
        self.input = raw["input"]
        self.expected_output = raw["expected_output"]
        self.metadata = raw["metadata"]


class ItemResult:
    def __init__(self, item, output, evaluations):
        self.item, self.output, self.evaluations = item, output, evaluations


class FakeDataset:
    def __init__(self, client):
        self.client = client

    def run_experiment(self, *, name, run_name, description, task, evaluators, run_evaluators, max_concurrency, metadata):
        results = []
        for raw in self.client.items.values():
            item = Item(raw)
            output = task(item=item)
            evals = [e for ev in evaluators for e in ev(input=item.input, output=output,
                                                         expected_output=item.expected_output, metadata=item.metadata)]
            results.append(ItemResult(item, output, evals))
        run_evals = [e for ev in run_evaluators for e in ev(item_results=results)]
        self.client.experiments.append({"name": name, "run_name": run_name, "metadata": metadata,
                                        "results": results, "run_evaluations": run_evals})
        return type("Result", (), {"experiment_url": "http://langfuse/experiment"})()


class FakeClient:
    def __init__(self):
        self.datasets, self.items, self.experiments, self.flushed = [], {}, [], 0

    def create_dataset(self, **kw):
        self.datasets.append(kw)

    def create_dataset_item(self, *, dataset_name, id, input, expected_output, metadata):
        assert dataset_name == gl.DATASET_NAME
        self.items[id] = {"id": id, "input": input, "expected_output": expected_output, "metadata": metadata}

    def get_dataset(self, name):
        assert name == gl.DATASET_NAME
        return FakeDataset(self)

    def flush(self):
        self.flushed += 1


def _rubric(agent, goal_key="worker_definition"):
    rubric = {
        "agent": agent,
        "dataset_version": "test",
        "research_requirements": [{"id": "REQ-1", "requirement": "Cover it."}],
        "test_cases": [{
            "test_case": {"id": f"{agent}-case"},
            "golden_reference": {"expected_findings": [
                {"id": f"{agent}-F1", "requirement_id": "REQ-1", "finding": "Must", "primary_claim": "x",
                 "acceptance_criteria": ["a"], "priority": "mandatory"},
                {"id": f"{agent}-F2", "requirement_id": "REQ-1", "finding": "Nice", "primary_claim": "y",
                 "acceptance_criteria": ["b"], "priority": "optional"},
            ]},
        }],
    }
    if goal_key == "worker_definition":
        rubric["worker_definition"] = {"goal": f"{agent} goal", "focus": "f"}
    else:
        rubric["use_case_goal"] = "use case goal"
    return rubric


GOLDEN = {
    "dataset_name": "edrak_combined_golden_dataset",
    "dataset_version": "9.9.9",
    "snapshot_date": "2026-11-24",
    "worker_datasets": {w: _rubric(w) for w in gl.WORKER_UNITS},
    "verification": {"test_cases": []},
    "verification_stage_rubric": _rubric("verification_stage", "use_case"),
    "cross_signal": _rubric("cross_signal", "use_case"),
    "decision_analysis": _rubric("decision_analysis", "use_case"),
}


def _worker_entry(worker, coverage, quality, faithfulness=0.7):
    return {
        "worker": worker, "status": "partial", "finding_count": 5, "evidence_count": 6, "gap_count": 1, "error": None,
        "evaluation": {
            "coverage_score": coverage, "strict_coverage_score": 0.0, "mandatory_finding_count": 1,
            "coverage_definition": "covered=1, partial=0.5",
            "deterministic_checks": {"evidence_reference_rate": 1.0, "reference_resolution_rate": 1.0,
                                     "findings_with_unsupported_numbers": 2},
            "worker_result_quality": {"overall_score": quality, "aggregation": "mean", "metrics": {
                "relevancy": {"score": 0.5, "reason": "r"}, "correctness": {"score": 0.5, "reason": "c"},
                "faithfulness": {"score": faithfulness, "reason": None}, "completeness": {"score": 0.4, "reason": "m"}}},
            "scope_compliance": {"scope_policy_pass": True, "policy": "p", "competitor_presence": {"AMD": True}},
            "finding_results": [{"finding_id": f"{worker}-F1", "requirement_id": "REQ-1", "title": "Must",
                                 "status": "partial", "score": 0.5, "final_status": "partial", "final_score": 0.53,
                                 "reason": "why", "criteria_results": [{"criterion": "a", "score": 0.6, "status": "partial"}]}],
            "limitations": [{"limitation": "L"}], "recommended_enhancements": [{"enhancement": "E"}],
        },
        "evaluation_file": f"workers/{worker}.json",
    }


def _stage_entry(coverage, quality, **det):
    return {"status": "completed", "deterministic_checks": det, "quality_judgment": {"score": quality, "reason": "q"},
            "benchmark_evaluation": {"coverage_score": coverage, "strict_coverage_score": 0.25, "finding_results": []},
            "evaluation_file": "stages/x.json"}


REPORT = {
    "status": "completed", "run_id": "9e373b46748a80c11cc0949128b4e228", "evaluation_mode": "combined",
    "ground_truth": "edrak_combined_golden_dataset", "errors": [], "output": "Evaluation/run_evaluations/x/report.json",
    "workers": [
        _worker_entry("competitor_intelligence", 0.5, 0.525),
        _worker_entry("customer_trends", 0.35, 0.1333, faithfulness=None),
        _worker_entry("internal_intelligence", 0.5625, 0.625),
        _worker_entry("market_intelligence", 0.3182, 0.675),
    ],
    "stages": {
        "verification": _stage_entry(0.5833, 0.5833, assessment_coverage=1.0, input_finding_count=67),
        "cross_signal": _stage_entry(0.6429, 0.6429, signal_count=6),
        "decision_analysis": _stage_entry(0.5714, 0.5714, option_count=3),
    },
}


@pytest.fixture(autouse=True)
def _no_real_sdk(monkeypatch):
    monkeypatch.setattr(gl, "_evaluation_cls", lambda: Evaluation)
    monkeypatch.setattr(gl, "get_git_context", lambda: {"git_branch": "feat/Unified_version", "git_commit": "abc1234"})


def _write(path: Path, data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_sync_builds_one_item_per_unit_and_is_idempotent(tmp_path):
    client = FakeClient()
    golden = _write(tmp_path / "golden.json", GOLDEN)
    assert gl.sync_golden_dataset(client, golden) == 7
    assert gl.sync_golden_dataset(client, golden) == 7
    assert sorted(client.items) == sorted(f"{gl.DATASET_NAME}:{u}" for u in gl.UNITS)
    comp = client.items[f"{gl.DATASET_NAME}:competitor_intelligence"]
    assert comp["input"]["goal"] == "competitor_intelligence goal"
    assert [f["id"] for f in comp["expected_output"]["mandatory_findings"]] == ["competitor_intelligence-F1"]
    assert [f["id"] for f in comp["expected_output"]["optional_findings"]] == ["competitor_intelligence-F2"]
    # The verification stage is judged against the stage rubric, not the 19-case verification golden.
    ver = client.items[f"{gl.DATASET_NAME}:verification"]
    assert ver["expected_output"]["mandatory_findings"][0]["id"] == "verification_stage-F1"
    assert ver["input"]["goal"] == "use case goal"


def test_report_units_map_scores():
    units = gl.report_units(REPORT)
    assert set(units) == set(gl.UNITS)
    comp = {s["name"]: s for s in units["competitor_intelligence"]["scores"]}
    assert comp["coverage_score"]["value"] == 0.5
    assert comp["quality_faithfulness"]["value"] == 0.7
    assert comp["findings_with_unsupported_numbers"]["value"] == 2.0
    assert comp["scope_policy_pass"] == {"name": "scope_policy_pass", "value": 1.0, "comment": "p", "data_type": "BOOLEAN"}
    assert units["competitor_intelligence"]["finding_results"][0]["status"] == "partial"
    assert units["competitor_intelligence"]["finding_results"][0]["score"] == 0.53
    # A metric the judge could not score is left out, not sent as 0.
    assert "quality_faithfulness" not in {s["name"] for s in units["customer_trends"]["scores"]}
    ver = {s["name"]: s["value"] for s in units["verification"]["scores"]}
    assert ver == {"coverage_score": 0.5833, "strict_coverage_score": 0.25, "quality_overall": 0.5833, "assessment_coverage": 1.0}


def test_run_scores_are_means():
    scores = {s["name"]: s["value"] for s in gl.run_scores(gl.report_units(REPORT))}
    assert scores["workers_mean_coverage"] == round((0.5 + 0.35 + 0.5625 + 0.3182) / 4, 4)
    assert scores["stages_mean_quality"] == round((0.5833 + 0.6429 + 0.5714) / 3, 4)
    assert scores["units_evaluated"] == 7.0
    assert "overall_coverage" in scores


def test_publish_report_creates_one_experiment_run(tmp_path):
    client = FakeClient()
    gl.sync_golden_dataset(client, _write(tmp_path / "golden.json", GOLDEN))
    gl.publish_report(client, REPORT, trigger="langfuse_ui")
    [exp] = client.experiments
    assert exp["name"] == gl.EXPERIMENT_NAME
    assert exp["run_name"].startswith("9e373b46 feat/Unified_version@abc1234")
    assert exp["metadata"]["pipeline_run_id"] == REPORT["run_id"]
    assert exp["metadata"]["trigger"] == "langfuse_ui"
    by_unit = {r.item.input["unit"]: r for r in exp["results"]}
    comp = {e.name: e.value for e in by_unit["competitor_intelligence"].evaluations}
    assert comp["coverage_score"] == 0.5 and comp["evaluated"] == 1.0
    assert {e.name for e in exp["run_evaluations"]} >= {"workers_mean_coverage", "overall_coverage"}


def test_unit_missing_from_report_is_marked_not_evaluated(tmp_path):
    client = FakeClient()
    gl.sync_golden_dataset(client, _write(tmp_path / "golden.json", GOLDEN))
    report = dict(REPORT, stages={})
    gl.publish_report(client, report)
    by_unit = {r.item.input["unit"]: r for r in client.experiments[0]["results"]}
    assert by_unit["cross_signal"].output["status"] == "not_evaluated"
    assert {e.name: e.value for e in by_unit["cross_signal"].evaluations} == {"evaluated": 0.0}


def test_resolve_run_dir_latest_and_rejects_bad_ids(tmp_path):
    runs = tmp_path / "runs"
    (runs / "old" / "market_intelligence").mkdir(parents=True)
    (runs / "new" / "competitor_intelligence").mkdir(parents=True)
    (runs / "empty").mkdir()
    import os
    os.utime(runs / "old", (1, 1))
    assert gl.resolve_run_dir("latest", runs).name == "new"
    assert gl.resolve_run_dir("old", runs).name == "old"
    with pytest.raises(ValueError):
        gl.resolve_run_dir("../etc", runs)
    with pytest.raises(ValueError):
        gl.resolve_run_dir("missing", runs)


def test_pipeline_publishes_existing_report_without_judging(tmp_path, monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(gl, "GOLDEN_PATH", _write(tmp_path / "golden.json", GOLDEN))
    monkeypatch.setattr(gl, "evaluate_run", lambda *a, **k: pytest.fail("must not re-judge"))
    report = _write(tmp_path / "report.json", REPORT)
    out = gl.run_pipeline(report_path=report, client=client)
    assert out["synced_items"] == 7 and out["run_id"] == REPORT["run_id"]
    assert len(client.experiments) == 1
    assert not gl.is_running()


def test_pipeline_evaluates_the_run_and_refuses_overlap(tmp_path, monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(gl, "GOLDEN_PATH", _write(tmp_path / "golden.json", GOLDEN))
    monkeypatch.setattr(gl, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(gl, "REPORTS_DIR", tmp_path / "reports")
    (tmp_path / "runs" / "r1" / "market_intelligence").mkdir(parents=True)
    calls = []
    monkeypatch.setattr(gl, "evaluate_run", lambda run_dir, **k: calls.append(run_dir.name) or REPORT)
    gl.run_pipeline(run_id="latest", client=client)
    assert calls == ["r1"]
    gl._RUN_LOCK.acquire()
    try:
        with pytest.raises(RuntimeError):
            gl.run_pipeline(client=client)
    finally:
        gl._RUN_LOCK.release()


def test_webhook_signature_and_payload():
    router = pytest.importorskip("edrak.api.routers.langfuse_eval")
    body = b'{"datasetName": "edrak-golden-evaluation", "payload": "{\\"run_id\\": \\"abc\\"}"}'
    ts = "1700000000"
    sig = hmac.new(b"s3cret", ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    assert router.verify_signature(body, f"t={ts},v1={sig}", "s3cret", now=1700000010)
    assert not router.verify_signature(body, f"t={ts},v1={sig}", "other", now=1700000010)
    assert not router.verify_signature(body + b" ", f"t={ts},v1={sig}", "s3cret", now=1700000010)
    assert not router.verify_signature(body, f"t={ts},v1={sig}", "s3cret", now=1700009999)  # too old
    assert not router.verify_signature(body, None, "s3cret")
    assert router.parse_options(json.loads(body)) == {"run_id": "abc", "reuse_report": False, "resume_from": None}
    assert router.parse_options({"payload": {}})["run_id"] == "latest"
    with pytest.raises(ValueError):
        router.parse_options({"payload": {"command": "rm"}})
