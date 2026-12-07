"""Tests for EDRAK Langfuse observability, tracing, and prompt versioning."""

import json
import logging
from unittest.mock import patch

import pytest
from langchain_core.callbacks.base import BaseCallbackHandler

from edrak.core.config import settings
from edrak.core.llm import get_chat_model
from edrak.core import observability
from edrak.core.observability import (
    _probe_langfuse,
    _safe_format,
    build_observability_config,
    check_langfuse_health,
    flush_observability,
    get_langfuse_callback_handler,
    get_langfuse_client,
    get_versioned_prompt,
    is_observability_enabled,
)
from edrak.orchestration.prompts import (
    PLANNER_SYSTEM_PROMPT,
    REQUEST_BUILDER_SYSTEM_PROMPT,
    get_planner_prompt,
    get_request_builder_prompt,
)


def test_safe_format_mustache_and_python():
    """Verify both mustache {{key}} and python {key} formatting work seamlessly."""
    template = "Hello {{company}}, assessing market in {market}."
    rendered = _safe_format(template, company="NVIDIA", market="EMEA")
    assert rendered == "Hello NVIDIA, assessing market in EMEA."


def test_observability_disabled_behavior(monkeypatch):
    """When disabled, observability functions return None and don't fail."""
    monkeypatch.setattr(settings, "LANGFUSE_ENABLED", False)
    monkeypatch.setattr(observability, "_LANGFUSE_HEALTHY", None)

    assert not is_observability_enabled()
    cfg = build_observability_config("test-trace", metadata={"langfuse_trace_name": "hidden", "step": "plan"})
    assert cfg["callbacks"] == []
    assert cfg["run_name"] == "test-trace"
    assert "langfuse_trace_name" not in cfg["metadata"]
    assert cfg["metadata"]["step"] == "plan"


def test_observability_enabled_config_generation(monkeypatch):
    """When enabled and configured, config attaches metadata and callback handler."""
    monkeypatch.setattr(observability, "_LANGFUSE_HEALTHY", None)
    monkeypatch.setattr(observability, "_CLIENT", None)
    monkeypatch.setattr(observability, "_CLIENT_INITIALIZED", False)
    monkeypatch.setattr(settings, "LANGFUSE_ENABLED", True)
    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "pk-lf-mock-1234")
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", "sk-lf-mock-5678")

    assert is_observability_enabled()
    cfg = build_observability_config(
        "analysis-101",
        session_id="session-xyz",
        user_id="user-corp",
        tags=["nvidia", "orchestration"],
        metadata={"custom_env": "pytest"},
    )

    assert cfg["run_name"] == "analysis-101"
    assert cfg["metadata"]["langfuse_session_id"] == "session-xyz"
    assert cfg["metadata"]["langfuse_user_id"] == "user-corp"
    assert cfg["metadata"]["custom_env"] == "pytest"
    assert "nvidia" in cfg["tags"]
    # Handler should be present in callbacks
    assert len(cfg["callbacks"]) == 1


def test_versioned_prompt_offline_fallback():
    """Verify fallback template works with variable substitution when prompt server is unavailable."""
    rendered = get_versioned_prompt(
        prompt_name="nonexistent-prompt",
        fallback_template="Analyze competitors for {{target}} in market {region}",
        target="Blackwell",
        region="APAC",
    )
    assert rendered == "Analyze competitors for Blackwell in market APAC"


def test_orchestration_versioned_prompts():
    """Verify planner and request builder prompt getters return valid templates."""
    planner_prompt = get_planner_prompt()
    assert "You are the EDRAK control-plane planner" in planner_prompt

    builder_prompt = get_request_builder_prompt()
    assert "You turn a user's business query into a structured EDRAK research request" in builder_prompt


def test_get_chat_model_accepts_callbacks(monkeypatch):
    """Verify get_chat_model accepts callbacks parameter without error."""
    class DummyHandler(BaseCallbackHandler):
        pass

    handler = DummyHandler()
    monkeypatch.setenv("NVIDIA_API_KEY", "test-token")
    model = get_chat_model(callbacks=[handler])
    assert model is not None
    assert handler in model.callbacks


def test_flush_observability_fail_open():
    """Verify flush_observability never raises errors even when client is unconfigured or fails."""
    flush_observability()


class _HttpResult:
    def __init__(self, status: int, body: bytes = b"") -> None:
        self.status = status
        self.body = body


def _scripted_http(responses: dict[str, _HttpResult]):
    def read(url: str, timeout: float, headers: dict | None = None) -> tuple[int, bytes]:
        del timeout, headers
        for suffix, result in responses.items():
            if url.endswith(suffix):
                return result.status, result.body
        raise AssertionError(url)

    return read


def test_probe_reports_unreachable(monkeypatch):
    def down(url: str, timeout: float, headers: dict | None = None) -> tuple[int, bytes]:
        del url, timeout, headers
        raise OSError("connection refused")

    monkeypatch.setattr(observability, "_read_http", down)
    ok, reason = _probe_langfuse("http://localhost:3000", "pk", "sk", 1)
    assert ok is False
    assert reason == "unreachable"


def test_probe_stops_on_failed_health(monkeypatch):
    calls = []

    def read(url: str, timeout: float, headers: dict | None = None) -> tuple[int, bytes]:
        del timeout, headers
        calls.append(url)
        return 503, b""

    monkeypatch.setattr(observability, "_read_http", read)
    ok, reason = _probe_langfuse("http://localhost:3000", "pk", "sk", 1)
    assert ok is False
    assert reason == "health check returned 503"
    assert calls == ["http://localhost:3000/api/public/health"]


def test_probe_accepts_project_credentials(monkeypatch):
    seen = {}

    def read(url: str, timeout: float, headers: dict | None = None) -> tuple[int, bytes]:
        del timeout
        seen[url] = headers
        if url.endswith("/health"):
            return 200, b'{"status":"OK"}'
        return 200, json.dumps({"data": [{"id": "project"}]}).encode()

    monkeypatch.setattr(observability, "_read_http", read)
    ok, reason = _probe_langfuse("http://localhost:3000", "pk", "sk", 1)
    assert ok is True
    assert reason == ""
    assert seen["http://localhost:3000/api/public/projects"]["Authorization"].startswith("Basic ")


def test_probe_rejects_empty_project_list(monkeypatch):
    monkeypatch.setattr(
        observability,
        "_read_http",
        _scripted_http({
            "/api/public/health": _HttpResult(404, b""),
            "/api/public/projects": _HttpResult(200, b'{"data":[]}'),
        }),
    )
    ok, reason = _probe_langfuse("http://localhost:3000", "pk", "sk", 1)
    assert ok is False
    assert reason == "no project for the configured keys"


def test_probe_rejects_bad_credentials(monkeypatch):
    monkeypatch.setattr(
        observability,
        "_read_http",
        _scripted_http({
            "/api/public/health": _HttpResult(200, b'{"status":"OK"}'),
            "/api/public/projects": _HttpResult(401, b""),
        }),
    )
    ok, reason = _probe_langfuse("http://localhost:3000", "pk", "sk", 1)
    assert ok is False
    assert reason == "authentication failed (401)"


def _quiet_langfuse_state(monkeypatch) -> None:
    monkeypatch.setattr(observability, "_LANGFUSE_HEALTHY", None)
    monkeypatch.setattr(observability, "_INACTIVE_WARNED", False)
    monkeypatch.setattr(observability, "_CLIENT", None)
    monkeypatch.setattr(observability, "_CLIENT_INITIALIZED", False)


def test_healthcheck_failure_disables_langfuse_and_warns_once(monkeypatch, caplog):
    _quiet_langfuse_state(monkeypatch)
    monkeypatch.setattr(settings, "LANGFUSE_ENABLED", True)
    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", "sk")
    monkeypatch.setenv("NVIDIA_API_KEY", "test-token")
    monkeypatch.setattr(observability, "_probe_langfuse", lambda *args, **kwargs: (False, "unreachable"))

    with caplog.at_level(logging.DEBUG, logger="edrak.core.observability"):
        assert check_langfuse_health() is False
        assert check_langfuse_health() is False
        assert observability._LANGFUSE_HEALTHY is False
        assert not is_observability_enabled()
        assert get_langfuse_client() is None

        warned = [record.getMessage() for record in caplog.records]
        assert warned.count("Langfuse is inactive: unreachable") == 1

        marked = len(caplog.records)
        cfg = build_observability_config("later-trace")
        flush_observability()
        rendered = get_versioned_prompt("unused", "Hello {name}", name="Ada")
        model = get_chat_model()

    assert cfg["callbacks"] == []
    assert "langfuse_trace_name" not in cfg["metadata"]
    assert rendered == "Hello Ada"
    assert not any(str(key).startswith("langfuse") for key in (model.metadata or {}))
    follow_up = [record.getMessage() for record in caplog.records[marked:]]
    assert not any("langfuse" in message.lower() for message in follow_up)


def test_healthcheck_skipped_when_disabled(monkeypatch, caplog):
    _quiet_langfuse_state(monkeypatch)
    monkeypatch.setattr(settings, "LANGFUSE_ENABLED", False)
    called = []
    monkeypatch.setattr(
        observability,
        "_probe_langfuse",
        lambda *args, **kwargs: called.append(True) or (True, ""),
    )

    with caplog.at_level(logging.WARNING, logger="edrak.core.observability"):
        assert check_langfuse_health() is False

    assert called == []
    assert observability._LANGFUSE_HEALTHY is False
    assert not any("Langfuse" in record.getMessage() for record in caplog.records)


def test_healthcheck_missing_credentials_warns_once(monkeypatch, caplog):
    _quiet_langfuse_state(monkeypatch)
    monkeypatch.setattr(settings, "LANGFUSE_ENABLED", True)
    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", None)
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", None)
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)

    with caplog.at_level(logging.WARNING, logger="edrak.core.observability"):
        assert check_langfuse_health() is False
        assert check_langfuse_health() is False

    messages = [record.getMessage() for record in caplog.records]
    assert messages.count("Langfuse is inactive: credentials are not set") == 1
    assert observability._LANGFUSE_HEALTHY is False


def test_healthcheck_success_marks_langfuse_active(monkeypatch, caplog):
    _quiet_langfuse_state(monkeypatch)
    monkeypatch.setattr(settings, "LANGFUSE_ENABLED", True)
    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", "sk")
    monkeypatch.setattr(observability, "_probe_langfuse", lambda *args, **kwargs: (True, ""))

    with caplog.at_level(logging.INFO, logger="edrak.core.observability"):
        assert check_langfuse_health() is True

    assert observability._LANGFUSE_HEALTHY is True
    assert is_observability_enabled()
    assert any(record.getMessage().startswith("Langfuse is active") for record in caplog.records)
    assert not any("inactive" in record.getMessage() for record in caplog.records)


def test_chat_model_includes_langfuse_metadata_when_active(monkeypatch):
    monkeypatch.setattr(observability, "_LANGFUSE_HEALTHY", True)
    monkeypatch.setattr(settings, "LANGFUSE_ENABLED", True)
    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", "sk")
    monkeypatch.setenv("NVIDIA_API_KEY", "test-token")
    monkeypatch.setattr(observability, "get_langfuse_callback_handler", lambda **kwargs: None)

    model = get_chat_model()

    assert model.metadata["langfuse_trace_name"] == "agent-default"
    assert model.metadata["langfuse_tags"] == ["agent:default"]


def _run_in_fresh_context(fn):
    import contextvars

    return contextvars.copy_context().run(fn)


def test_chat_model_carries_workspace_and_feature_when_active(monkeypatch):
    monkeypatch.setattr(observability, "_LANGFUSE_HEALTHY", True)
    monkeypatch.setattr(settings, "LANGFUSE_ENABLED", True)
    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", "sk")
    monkeypatch.setenv("NVIDIA_API_KEY", "test-token")
    monkeypatch.setattr(observability, "get_langfuse_callback_handler", lambda **kwargs: None)

    def build():
        observability.set_current_workspace("ws-1")
        observability.set_current_feature("chat")
        return get_chat_model(agent="orchestrator")

    model = _run_in_fresh_context(build)

    assert model.metadata["langfuse_user_id"] == "ws-1"
    assert model.metadata["feature"] == "chat"
    assert model.metadata["agent"] == "orchestrator"


def test_chat_model_keeps_feature_but_no_langfuse_keys_when_inactive(monkeypatch):
    monkeypatch.setattr(settings, "LANGFUSE_ENABLED", False)
    monkeypatch.setenv("NVIDIA_API_KEY", "test-token")

    def build():
        observability.set_current_workspace("ws-1")
        observability.set_current_feature("pipeline")
        return get_chat_model()

    model = _run_in_fresh_context(build)

    assert model.metadata["feature"] == "pipeline"
    assert "langfuse_user_id" not in model.metadata


def test_feature_for_path_groups_api_routes():
    from edrak.api.deps import feature_for_path

    assert feature_for_path("/api/chat/threads/1/messages") == "chat"
    assert feature_for_path("/api/company/research/runs") == "company_research"
    assert feature_for_path("/api/company/profile/import/url") == "profile_import"
    assert feature_for_path("/api/briefs/b1/action-plan") == "action_plan"
    assert feature_for_path("/api/analyses/draft") == "pipeline"
    assert feature_for_path("/api/usage/overview") == "other"


def test_model_call_is_traced_once_and_only_agents_that_ran_are_tagged(monkeypatch):
    """The graph and the model both carry the handler: one generation, tagged with the agent that ran."""
    import asyncio
    from typing import TypedDict

    from langchain_core.language_models.fake_chat_models import FakeListChatModel
    from langfuse import Langfuse
    from langgraph.graph import END, StateGraph
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from edrak.core import observability

    monkeypatch.setattr(settings, "LANGFUSE_ENABLED", True)
    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "pk-lf-once-test")
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", "sk-lf-once-test")
    monkeypatch.setattr(observability, "_LANGFUSE_HEALTHY", None)
    exporter = InMemorySpanExporter()
    client = Langfuse(public_key="pk-lf-once-test", secret_key="sk-lf-once-test", span_exporter=exporter)
    monkeypatch.setattr(observability, "_CLIENT", client)
    monkeypatch.setattr(observability, "_CLIENT_INITIALIZED", True)

    class State(TypedDict, total=False):
        out: str

    def model():
        return FakeListChatModel(responses=["ok"], callbacks=[get_langfuse_callback_handler()])

    def sync_node(state):
        return {"out": model().invoke("sync question").content}

    async def async_node(state):
        return {"out": (await model().ainvoke("async question")).content}

    graph = StateGraph(State)
    graph.add_node("a", observability.traced_agent("market", sync_node))
    graph.add_node("b", observability.traced_agent("cross_signal", async_node))
    graph.set_entry_point("a")
    graph.add_edge("a", "b")
    graph.add_edge("b", END)
    asyncio.run(graph.compile().ainvoke({}, build_observability_config("run", tags=["orchestration"])))
    client.flush()

    spans = exporter.get_finished_spans()
    calls = [s for s in spans if s.attributes.get("langfuse.observation.type") == "generation"]
    assert len(calls) == 2
    assert len({s.context.trace_id for s in spans}) == 1
    tags = {tag for s in spans for tag in s.attributes.get("langfuse.trace.tags", ())}
    assert tags == {"orchestration", "agent:market", "agent:cross_signal"}


def test_workspace_and_session_propagate_to_the_langfuse_context(monkeypatch):
    """Models inside a chain only get the user through the propagated OTel context."""
    import contextvars

    from opentelemetry import context as otel_context

    from edrak.core import observability as obs

    monkeypatch.setattr(obs, "get_langfuse_client", lambda: object())

    def run():
        obs.set_current_workspace("ws-42")
        obs.set_current_session_id("req-7")
        assert otel_context.get_value("langfuse.propagated.user_id") == "ws-42"
        assert otel_context.get_value("langfuse.propagated.session_id") == "req-7"

    contextvars.copy_context().run(run)


def test_refresh_restores_attributes_dropped_by_a_detached_span_context(monkeypatch):
    """FastAPI's OTel instrumentation detaches the dependency span context before the endpoint."""
    import contextvars

    from opentelemetry import context as otel_context

    from edrak.core import observability as obs

    monkeypatch.setattr(obs, "get_langfuse_client", lambda: object())

    def run():
        token = otel_context.attach(otel_context.set_value("dependency-span", True))
        obs.set_current_workspace("ws-42")
        otel_context.detach(token)  # what the instrumentation does after the dependencies ran
        assert otel_context.get_value("langfuse.propagated.user_id") is None
        obs.refresh_trace_attributes()
        assert otel_context.get_value("langfuse.propagated.user_id") == "ws-42"

    contextvars.copy_context().run(run)


def test_nothing_propagates_while_langfuse_is_off(monkeypatch):
    import contextvars

    from opentelemetry import context as otel_context

    from edrak.core import observability as obs

    monkeypatch.setattr(obs, "get_langfuse_client", lambda: None)

    def run():
        obs.set_current_workspace("ws-42")
        assert otel_context.get_value("langfuse.propagated.user_id") is None

    contextvars.copy_context().run(run)
