"""Prompt versioning through Langfuse Prompt Management (edrak.core.prompts)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest
from langchain_core.callbacks.base import BaseCallbackHandler
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from edrak.core import observability
from edrak.core import prompts as P
from edrak.core.config import settings
from edrak.core.llm import EdrakChat


class FakePrompt:
    """Stands in for a Langfuse TextPromptClient."""

    def __init__(self, text: str, version: int = 3, labels=("production",)) -> None:
        self.prompt = text
        self.version = version
        self.labels = list(labels)
        self.is_fallback = False
        self.name = "fake"


class FakeClient:
    def __init__(self, prompts: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        self.prompts = prompts or {}
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    def get_prompt(self, name: str, **kwargs: Any) -> Any:
        self.calls.append((name, kwargs))
        if self.error is not None:
            raise self.error
        if name not in self.prompts:
            raise RuntimeError(f"Prompt not found: {name}")
        return self.prompts[name]


class StubChat(EdrakChat):
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="done"))])

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        return self._generate(messages)


class Recorder(BaseCallbackHandler):
    """Records chain and chat-model runs the way the Langfuse handler sees them."""

    def __init__(self) -> None:
        self.chains: list[dict] = []
        self.generations: list[dict] = []

    def on_chain_start(self, serialized, inputs, *, run_id, parent_run_id=None, metadata=None, **kwargs):
        self.chains.append({"run_id": run_id, "parent": parent_run_id, "metadata": dict(metadata or {})})

    def on_chat_model_start(self, serialized, messages, *, run_id, parent_run_id=None, metadata=None, **kwargs):
        self.generations.append({"run_id": run_id, "parent": parent_run_id, "metadata": dict(metadata or {})})


@pytest.fixture(autouse=True)
def clean_registry(monkeypatch):
    P.reset_prompt_cache()
    saved = dict(P._REGISTRY)
    monkeypatch.setattr(settings, "LANGFUSE_PROMPTS_ENABLED", True)
    monkeypatch.setattr(settings, "LANGFUSE_PROMPT_LABEL", "production")
    monkeypatch.setattr(settings, "LANGFUSE_PROMPT_CACHE_TTL_S", 60)
    yield
    P.reset_prompt_cache()
    P._REGISTRY.clear()
    P._REGISTRY.update(saved)


def _langfuse(monkeypatch, client: Any) -> None:
    monkeypatch.setattr(observability, "is_observability_enabled", lambda: True)
    monkeypatch.setattr(observability, "get_langfuse_client", lambda: client)


def _langfuse_off(monkeypatch) -> None:
    monkeypatch.setattr(observability, "is_observability_enabled", lambda: False)
    monkeypatch.setattr(observability, "get_langfuse_client", lambda: None)


LONG = "You are a test assistant for the prompt registry. Answer with care and cite your sources. "


# --- registry and fallback -----------------------------------------------------------


def test_langfuse_off_uses_code_default(monkeypatch):
    _langfuse_off(monkeypatch)
    P.register_prompt("test/plain", LONG)
    result = P.get_prompt("test/plain")
    assert result.text == LONG
    assert result.source == P.SOURCE_CODE_DEFAULT
    assert result.version is None and result.prompt is None
    assert result.trace_metadata() == {"prompt_name": "test/plain", "prompt_source": "code_default"}


def test_prompts_switch_off_skips_langfuse(monkeypatch):
    client = FakeClient({"test/plain": FakePrompt("from langfuse")})
    _langfuse(monkeypatch, client)
    monkeypatch.setattr(settings, "LANGFUSE_PROMPTS_ENABLED", False)
    P.register_prompt("test/plain", LONG)
    assert P.get_prompt("test/plain").text == LONG
    assert client.calls == []


def test_langfuse_error_falls_back_logs_once_and_caches_the_miss(monkeypatch, caplog):
    client = FakeClient(error=ConnectionError("down"))
    _langfuse(monkeypatch, client)
    P.register_prompt("test/plain", LONG)
    with caplog.at_level(logging.INFO, logger="edrak.core.prompts"):
        first = P.get_prompt("test/plain")
        second = P.get_prompt("test/plain")
    assert first.text == second.text == LONG
    assert first.source == P.SOURCE_CODE_DEFAULT
    assert len(client.calls) == 1  # the failure is cached for the TTL
    messages = [r.getMessage() for r in caplog.records if "test/plain" in r.getMessage()]
    assert len(messages) == 1


def test_prompt_missing_in_langfuse_falls_back(monkeypatch):
    _langfuse(monkeypatch, FakeClient())
    P.register_prompt("test/plain", LONG)
    assert P.get_prompt("test/plain").source == P.SOURCE_CODE_DEFAULT


def test_langfuse_version_is_used_with_label_and_ttl(monkeypatch):
    client = FakeClient({"test/vars": FakePrompt("Hi {{name}} from Langfuse", version=7)})
    _langfuse(monkeypatch, client)
    monkeypatch.setattr(settings, "LANGFUSE_PROMPT_LABEL", "staging")
    monkeypatch.setattr(settings, "LANGFUSE_PROMPT_CACHE_TTL_S", 30)
    P.register_prompt("test/vars", "Hi {name} from code", python_format=True)
    result = P.get_prompt("test/vars", name="Ada")
    assert result.text == "Hi Ada from Langfuse"
    assert result.source == P.SOURCE_LANGFUSE
    assert result.version == 7 and result.label == "staging"
    assert result.trace_metadata()["prompt_version"] == 7
    name, kwargs = client.calls[0]
    assert name == "test/vars" and kwargs["label"] == "staging" and kwargs["cache_ttl_seconds"] == 0
    P.get_prompt("test/vars", name="Bo")
    assert len(client.calls) == 1  # cached


def test_chat_prompt_in_langfuse_falls_back(monkeypatch):
    chat = FakePrompt("x")
    chat.prompt = [{"role": "system", "content": "x"}]
    _langfuse(monkeypatch, FakeClient({"test/plain": chat}))
    P.register_prompt("test/plain", LONG)
    assert P.get_prompt("test/plain").source == P.SOURCE_CODE_DEFAULT


def test_unregistered_prompt_with_default():
    assert P.get_prompt("test/adhoc", "Hello {{who}}", who="you").text == "Hello you"
    with pytest.raises(KeyError):
        P.get_prompt("test/unknown-without-default")


def test_same_name_different_text_is_rejected():
    P.register_prompt("test/dupe", "one")
    P.register_prompt("test/dupe", "one")
    with pytest.raises(ValueError):
        P.register_prompt("test/dupe", "two")


# --- variables -------------------------------------------------------------------------


def test_python_format_template_compiles_like_str_format():
    template = 'Reply as JSON {{"ok": true}} about {entity} in {market}. Again: {entity}.'
    P.register_prompt("test/py", template, python_format=True)
    spec = P.registered_prompts()["test/py"]
    assert spec.variables == ("entity", "market")
    assert spec.default == 'Reply as JSON {"ok": true} about {{entity}} in {{market}}. Again: {{entity}}.'
    assert P.get_prompt("test/py", entity="Acme", market="EU").text == template.format(entity="Acme", market="EU")


def test_missing_declared_variable_becomes_empty():
    P.register_prompt("test/py2", "A={a};B={b}", python_format=True)
    assert P.get_prompt("test/py2", a="1").text == "A=1;B="


def test_values_are_not_reparsed():
    P.register_prompt("test/py3", "Q: {q}", python_format=True)
    assert P.get_prompt("test/py3", q="{{other}} {x}").text == "Q: {{other}} {x}"


def test_prompts_render_when_langfuse_is_not_installed(monkeypatch):
    """Langfuse is optional: without it a prompt still renders, instead of failing the caller."""
    import sys

    monkeypatch.setitem(sys.modules, "langfuse.model", None)  # makes "from langfuse.model import ..." raise ImportError
    P.register_prompt("test/nolf", "A={a};B={b};{{{{literal}}}}", python_format=True)
    assert P.get_prompt("test/nolf", a="1").text == "A=1;B=;{{literal}}"
    assert P.get_prompt("test/nolf", a="{{b}} {a}", b="x").text == "A={{b}} {a};B=x;{{literal}}"  # values are not reparsed
    P.register_prompt("test/nolf2", "Hi {{name}} and {{ other }}; {{unknown}}")
    assert P.get_prompt("test/nolf2", name="Ann", other=None).text == "Hi Ann and ; {{unknown}}"


def test_every_registered_prompt_renders_like_before():
    """Each module's prompt renders to exactly the text the code produced before."""
    from edrak.agents.customer_trends import prompts as ct
    from edrak.agents.metrics import prompts as metrics
    from edrak.company_profile import prompts as profile
    from edrak.guardrails import query

    specs = P.load_prompt_modules()
    assert len(specs) >= 20
    values = {"entity": "Acme", "question": "Why?", "max_steps": 4, "gaps": "g", "done": "d", "aliases": ["a", "b"]}
    for template, name in ct._PROMPT_NAMES.items():
        expected = template.format_map(ct._Defaults({k: ct._text(v) for k, v in values.items()}))
        assert ct.render(template, values) == expected, name
    found = dict(metric_id="m", definition="d", aliases="a", entities="e", passages="p")
    assert metrics.render(**found) == metrics.FIND_NUMBERS.format(**found)
    assert P.get_prompt(profile.REPAIR_PROMPT_NAME, error="E").text == profile.REPAIR_PROMPT.format(error="E")
    assert P.get_prompt(query._SCOPE_PROMPT_NAME, text="T").text == query._SCOPE_PROMPT.format(text="T")


def test_versioned_prompt_wrapper_still_works(monkeypatch):
    _langfuse_off(monkeypatch)
    assert observability.get_versioned_prompt("test/old", "Hi {{a}} and {b}", a="1", b="2") == "Hi 1 and 2"


# --- trace metadata and prompt linking --------------------------------------------------


def _model(recorder: Recorder) -> StubChat:
    return StubChat(model="stub", api_key="test-token", callbacks=[recorder])


def test_generation_links_langfuse_prompt_version(monkeypatch):
    fake = FakePrompt(LONG + "{{topic}}", version=4)
    _langfuse(monkeypatch, FakeClient({"test/linked": fake}))
    P.register_prompt("test/linked", LONG + "{topic}", python_format=True)
    prompt = P.get_prompt("test/linked", topic="pricing")
    recorder = Recorder()
    _model(recorder).invoke([{"role": "system", "content": prompt.text}, {"role": "user", "content": "go"}])

    gen = recorder.generations[0]
    assert gen["metadata"]["prompt_name"] == "test/linked"
    assert gen["metadata"]["prompt_version"] == 4
    assert gen["metadata"]["prompt_source"] == "langfuse"
    markers = [c for c in recorder.chains if c["metadata"].get("langfuse_prompt") is fake]
    assert len(markers) == 1
    # The Langfuse handler registers a prompt only on a chain run that has a parent.
    assert markers[0]["parent"] is not None
    parents = {c["run_id"]: c["parent"] for c in recorder.chains}
    chain = gen["parent"]
    ancestors = set()
    while chain is not None:
        ancestors.add(chain)
        chain = parents.get(chain)
    assert markers[0]["parent"] in ancestors


def test_async_generation_links_prompt(monkeypatch):
    fake = FakePrompt(LONG, version=2)
    _langfuse(monkeypatch, FakeClient({"test/linked": fake}))
    P.register_prompt("test/linked", LONG)
    prompt = P.get_prompt("test/linked")
    recorder = Recorder()
    asyncio.run(_model(recorder).ainvoke([{"role": "system", "content": prompt.text + "\n\nextra"}]))
    assert recorder.generations[0]["metadata"]["prompt_version"] == 2
    assert any(c["metadata"].get("langfuse_prompt") is fake for c in recorder.chains)


def test_code_default_is_recorded_in_metadata(monkeypatch):
    _langfuse(monkeypatch, FakeClient())
    P.register_prompt("test/default", LONG)
    prompt = P.get_prompt("test/default")
    recorder = Recorder()
    _model(recorder).invoke([{"role": "system", "content": prompt.text}, {"role": "user", "content": "go"}])
    meta = recorder.generations[0]["metadata"]
    assert meta["prompt_name"] == "test/default"
    assert meta["prompt_source"] == "code_default"
    assert "prompt_version" not in meta
    assert not any("langfuse_prompt" in c["metadata"] for c in recorder.chains)


def test_structured_output_links_prompt(monkeypatch):
    from pydantic import BaseModel

    class Reply(BaseModel):
        ok: bool

    class JsonStub(StubChat):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content='{"ok": true}'))])

    fake = FakePrompt(LONG, version=9)
    _langfuse(monkeypatch, FakeClient({"test/linked": fake}))
    P.register_prompt("test/linked", LONG)
    recorder = Recorder()
    model = JsonStub(model="stub", api_key="test-token", callbacks=[recorder])
    out = model.with_structured_output(Reply, method="json_mode").invoke(
        [{"role": "system", "content": P.get_prompt("test/linked").text}]
    )
    assert out.ok is True
    assert recorder.generations[0]["metadata"]["prompt_version"] == 9
    assert any(c["metadata"].get("langfuse_prompt") is fake for c in recorder.chains)


def test_no_prompt_metadata_when_langfuse_is_off(monkeypatch):
    _langfuse_off(monkeypatch)
    P.register_prompt("test/default", LONG)
    recorder = Recorder()
    _model(recorder).invoke([{"role": "system", "content": P.get_prompt("test/default").text}])
    assert "prompt_name" not in recorder.generations[0]["metadata"]
    assert recorder.chains == []


def test_unmatched_messages_get_no_prompt_metadata(monkeypatch):
    _langfuse(monkeypatch, FakeClient())
    recorder = Recorder()
    _model(recorder).invoke([{"role": "user", "content": "no registered prompt here"}])
    assert "prompt_name" not in recorder.generations[0]["metadata"]


def test_match_prefers_system_message_and_lists_all(monkeypatch):
    _langfuse(monkeypatch, FakeClient())
    P.register_prompt("test/system", LONG)
    P.register_prompt("test/repair", "Fix it: {error}", python_format=True)
    system = P.get_prompt("test/system")
    repair = P.get_prompt("test/repair", error="bad")
    found = P.match_prompts([("user", repair.text), ("system", system.text)])
    assert [r.name for r in found] == ["test/system", "test/repair"]
    meta = P.generation_metadata(found)
    assert meta["prompt_name"] == "test/system"
    assert meta["prompts"] == ["test/system@code_default", "test/repair@code_default"]


def test_prompt_versions_for_evaluation_runs(monkeypatch):
    _langfuse(monkeypatch, FakeClient({"test/linked": FakePrompt(LONG, version=5)}))
    P.register_prompt("test/linked", LONG)
    P.register_prompt("test/default", LONG + "x")
    P.get_prompt("test/linked")
    P.get_prompt("test/default")
    assert P.prompt_versions() == {"test/default": "code_default", "test/linked": "5"}


def test_run_record_collects_versions_across_tasks_and_resumes(monkeypatch, tmp_path):
    _langfuse(monkeypatch, FakeClient({"test/linked": FakePrompt(LONG, version=5)}))
    P.register_prompt("test/linked", LONG)
    P.register_prompt("test/default", LONG + "x")
    path = tmp_path / "run" / "prompt_versions.json"

    async def worker() -> None:
        await asyncio.to_thread(P.get_prompt, "test/default")

    with P.record_prompt_versions(path) as record:
        P.get_prompt("test/linked")
        asyncio.run(worker())
    assert record == {"test/linked": ["5"], "test/default": ["code_default"]}

    P.get_prompt("test/linked")  # outside any run: not recorded
    P.reset_prompt_cache()
    _langfuse(monkeypatch, FakeClient({"test/linked": FakePrompt(LONG, version=6)}))
    with P.record_prompt_versions(path):  # the run resumes after a new version went live
        P.get_prompt("test/linked")
    import json

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved == {"test/default": ["code_default"], "test/linked": ["5", "6"]}
    assert P.run_prompt_metadata(saved) == {"prompt:test/default": "code_default", "prompt:test/linked": "5,6"}


def test_golden_publish_reads_the_run_prompt_versions(monkeypatch, tmp_path):
    import json

    from edrak.evaluation import golden_langfuse

    run = tmp_path / "abc123"
    run.mkdir()
    (run / "prompt_versions.json").write_text(json.dumps({"orchestration/planner": ["2"]}), encoding="utf-8")
    monkeypatch.setattr(golden_langfuse, "RUNS_DIR", tmp_path)
    assert golden_langfuse._run_prompt_versions("abc123") == {"prompt:orchestration/planner": "2"}
    assert golden_langfuse._run_prompt_versions("missing-run") == {}


def test_failed_refresh_keeps_last_langfuse_version(monkeypatch):
    client = FakeClient({"test/linked": FakePrompt(LONG, version=8)})
    _langfuse(monkeypatch, client)
    monkeypatch.setattr(settings, "LANGFUSE_PROMPT_CACHE_TTL_S", 0)  # every call refreshes
    P.register_prompt("test/linked", LONG + "code")
    assert P.get_prompt("test/linked").version == 8
    P._FETCHED[("test/linked", "production")] = (0.0, P._FETCHED[("test/linked", "production")][1])
    client.error = ConnectionError("down")
    stale = P.get_prompt("test/linked")
    assert stale.version == 8 and stale.text == LONG
