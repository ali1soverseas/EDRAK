"""Versioned prompts: Langfuse Prompt Management first, the text in the code as the fallback.

Each prompt the app sends is registered here under a stable name, with today's text as
its default::

    register_prompt("orchestration/planner", PLANNER_SYSTEM_PROMPT)
    text = get_prompt("orchestration/planner").text

``get_prompt`` asks Langfuse for the version that carries ``LANGFUSE_PROMPT_LABEL``
(``production`` by default) and keeps it for ``LANGFUSE_PROMPT_CACHE_TTL_S`` seconds. When
Langfuse is off or unreachable, or the prompt has not been created there yet, it returns the
default from the code and logs that once per prompt. It never raises into the caller.

Variables use Langfuse's ``{{name}}`` syntax. A default written for Python's ``str.format``
(``{name}``, with ``{{`` for a literal brace) is registered with ``python_format=True`` and
converted once, so the code and Langfuse hold the same template.

Every rendered prompt is remembered by its text. When the shared chat model
(``edrak.core.llm.EdrakChat``) sends messages that contain one, it links that generation to
the Langfuse prompt version, or records ``prompt_source: code_default`` and the prompt name in
the generation's metadata. Call sites only swap the constant for ``get_prompt(...).text``.
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
import string
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence

from edrak.core.config import settings

logger = logging.getLogger(__name__)

SOURCE_LANGFUSE = "langfuse"
SOURCE_CODE_DEFAULT = "code_default"

# Modules that register prompts when imported. The push script imports them all.
PROMPT_MODULES: tuple[str, ...] = (
    "edrak.orchestration.prompts",
    "edrak.agents.internal_intelligence.prompts",
    "edrak.company_profile.prompts",
    "edrak.company_research.extraction.prompts",
    "edrak.DecisionAnalysis.prompts",
    "edrak.guardrails.query",
    "edrak.agents.metrics.prompts",
    "edrak.agents.customer_trends.prompts",
    "edrak.evaluation.langfuse_runner",
)


@dataclass(frozen=True)
class PromptSpec:
    """A registered prompt: its stable name and its default template in Langfuse syntax."""

    name: str
    default: str
    variables: tuple[str, ...] = ()
    description: str = ""
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class PromptResult:
    """A rendered prompt and where it came from."""

    name: str
    text: str
    source: str  # SOURCE_LANGFUSE or SOURCE_CODE_DEFAULT
    version: Optional[int] = None
    label: Optional[str] = None
    prompt: Any = field(default=None, compare=False, repr=False)  # the Langfuse prompt client

    @property
    def is_langfuse(self) -> bool:
        return self.source == SOURCE_LANGFUSE and self.prompt is not None

    def trace_metadata(self) -> Dict[str, Any]:
        """Keys recorded on the generation so a trace says which prompt produced it."""
        meta: Dict[str, Any] = {"prompt_name": self.name, "prompt_source": self.source}
        if self.version is not None:
            meta["prompt_version"] = self.version
        if self.label:
            meta["prompt_label"] = self.label
        return meta

    def __str__(self) -> str:
        return self.text


_REGISTRY: Dict[str, PromptSpec] = {}
_LOCK = threading.Lock()
# (name, label) -> (expires_at, langfuse prompt client or None for a failed fetch)
_FETCHED: Dict[tuple[str, str], tuple[float, Any]] = {}
_WARNED: set[str] = set()
# Rendered text -> result, newest last, so a generation can be matched to its prompt.
_RENDERED: "OrderedDict[str, PromptResult]" = OrderedDict()
_RENDERED_MAX = 256
# Shortest rendered text that is matched inside a longer message. Short repair notes are
# matched only when a message is exactly that text.
_MIN_SUBSTRING_MATCH = 80
# Last result per prompt name, for evaluation run metadata.
_LAST_USED: Dict[str, PromptResult] = {}
# name -> versions seen, for the pipeline run in progress (see record_prompt_versions).
_RUN_VERSIONS: contextvars.ContextVar[Optional[Dict[str, List[str]]]] = contextvars.ContextVar(
    "_RUN_VERSIONS", default=None
)


def python_to_mustache(template: str) -> tuple[str, tuple[str, ...]]:
    """Turn a ``str.format`` template into Langfuse syntax and list its variables.

    ``{name}`` becomes ``{{name}}`` and ``{{`` / ``}}`` become literal braces, so compiling the
    result gives the same text ``template.format(...)`` gave.
    """
    parts: List[str] = []
    names: List[str] = []
    for literal, field_name, spec, conversion in string.Formatter().parse(template):
        parts.append(literal)
        if field_name is None:
            continue
        if spec or conversion:
            raise ValueError(f"format specs are not supported in prompt templates: {{{field_name}}}")
        parts.append("{{" + field_name + "}}")
        if field_name not in names:
            names.append(field_name)
    return "".join(parts), tuple(names)


def register_prompt(
    name: str,
    default: str,
    *,
    python_format: bool = False,
    description: str = "",
    tags: Sequence[str] = (),
) -> str:
    """Register ``default`` under ``name`` and return ``default`` unchanged.

    Registering the same name twice with a different text is an error, so two prompts can
    never share a name by accident.
    """
    if python_format:
        template, variables = python_to_mustache(default)
    else:
        template, variables = default, ()
    spec = PromptSpec(name=name, default=template, variables=variables, description=description, tags=tuple(tags))
    with _LOCK:
        existing = _REGISTRY.get(name)
        if existing is not None and existing.default != spec.default:
            raise ValueError(f"prompt {name!r} is already registered with a different default")
        _REGISTRY[name] = spec
    return default


def registered_prompts() -> Dict[str, PromptSpec]:
    """Every registered prompt, by name. Import ``PROMPT_MODULES`` first to see them all."""
    with _LOCK:
        return dict(_REGISTRY)


def load_prompt_modules() -> Dict[str, PromptSpec]:
    """Import every module in ``PROMPT_MODULES`` and return the registry."""
    import importlib

    for module in PROMPT_MODULES:
        importlib.import_module(module)
    return registered_prompts()


def _prompts_from_langfuse() -> bool:
    if not getattr(settings, "LANGFUSE_PROMPTS_ENABLED", True):
        return False
    try:
        from edrak.core.observability import is_observability_enabled

        return is_observability_enabled()
    except Exception:
        return False


def _label() -> str:
    return str(getattr(settings, "LANGFUSE_PROMPT_LABEL", "") or "production")


def _warn_once(name: str, reason: str) -> None:
    with _LOCK:
        if name in _WARNED:
            return
        _WARNED.add(name)
    logger.info("Prompt %r: using the default from the code (%s)", name, reason)


def _fetch(name: str, label: str) -> Optional[Any]:
    """The Langfuse prompt client for ``name``, or None. Failures are cached for the TTL too.

    The SDK's own cache is bypassed (TTL 0) so a new version goes live within one TTL. When a
    refresh fails, the last version fetched is kept rather than falling back to the code.
    """
    ttl = max(int(getattr(settings, "LANGFUSE_PROMPT_CACHE_TTL_S", 60) or 0), 0)
    key = (name, label)
    now = time.monotonic()
    with _LOCK:
        cached = _FETCHED.get(key)
    if cached is not None and cached[0] > now:
        return cached[1]

    prompt_obj: Optional[Any] = None
    try:
        from edrak.core.observability import get_langfuse_client

        client = get_langfuse_client()
        if client is None:
            _warn_once(name, "Langfuse client is not available")
        else:
            prompt_obj = client.get_prompt(
                name,
                label=label,
                type="text",
                cache_ttl_seconds=0,
                max_retries=0,
                fetch_timeout_seconds=float(getattr(settings, "LANGFUSE_PROMPT_FETCH_TIMEOUT_S", 2.0) or 2.0),
            )
            if getattr(prompt_obj, "is_fallback", False) or not isinstance(getattr(prompt_obj, "prompt", None), str):
                _warn_once(name, "Langfuse returned no text prompt for this name")
                prompt_obj = None
    except Exception as exc:  # noqa: BLE001 - prompts never fail the caller
        prompt_obj = cached[1] if cached is not None else None
        if prompt_obj is None:
            _warn_once(name, f"not served by Langfuse: {type(exc).__name__}")
        else:
            logger.debug("Prompt %r: refresh failed (%s); keeping version %s", name, type(exc).__name__,
                         getattr(prompt_obj, "version", None))

    with _LOCK:
        _FETCHED[key] = (now + max(ttl, 1), prompt_obj)
    return prompt_obj


_VARIABLE = re.compile(r"\{\{\s*([^{}\s]+)\s*\}\}")


def _compile(template: str, variables: Iterable[str], values: Mapping[str, Any]) -> str:
    data = {key: ("" if value is None else value) for key, value in values.items()}
    # Declared variables the caller left out become empty, as the code templates always did.
    for name in variables:
        data.setdefault(name, "")
    try:
        from langfuse.model import TemplateParser
    except ImportError:
        # Langfuse is optional. Without it the same {{name}} substitution is done here, so a prompt
        # still renders (an unknown name is left as written, as Langfuse does).
        return _VARIABLE.sub(lambda m: str(data[m.group(1)]) if m.group(1) in data else m.group(0), template)
    return TemplateParser.compile_template(template, data)


def _remember(result: PromptResult) -> PromptResult:
    with _LOCK:
        _RENDERED.pop(result.text, None)
        _RENDERED[result.text] = result
        while len(_RENDERED) > _RENDERED_MAX:
            _RENDERED.popitem(last=False)
        _LAST_USED[result.name] = result
        record = _RUN_VERSIONS.get()
        if record is not None:
            seen = record.setdefault(result.name, [])
            version = _version_label(result)
            if version not in seen:
                seen.append(version)
    return result


def _version_label(result: PromptResult) -> str:
    return str(result.version) if result.version is not None else result.source


def resolve_template(name: str, default: Optional[str] = None) -> tuple[str, Optional[Any], tuple[str, ...]]:
    """The raw template for ``name`` and the Langfuse prompt client it came from, if any."""
    spec = registered_prompts().get(name)
    if default is None:
        if spec is None:
            raise KeyError(f"prompt {name!r} is not registered and no default was given")
        default = spec.default
    variables = spec.variables if spec is not None else ()
    if _prompts_from_langfuse():
        prompt_obj = _fetch(name, _label())
        if prompt_obj is not None:
            return str(prompt_obj.prompt), prompt_obj, variables
    return default, None, variables


def get_prompt(name: str, default: Optional[str] = None, /, **variables: Any) -> PromptResult:
    """Render prompt ``name`` from Langfuse, or from ``default`` / the registered default.

    Returns a :class:`PromptResult` with the text, the source (``langfuse`` or
    ``code_default``), the version, and the Langfuse prompt client. Never raises for a
    Langfuse problem; it raises ``KeyError`` only when ``name`` is unknown and no default is
    given, which is a bug in the caller.
    """
    template, prompt_obj, declared = resolve_template(name, default)
    try:
        text = _compile(template, declared, variables)
    except Exception as exc:  # noqa: BLE001 - a broken Langfuse template falls back to the code
        if prompt_obj is None:
            raise
        _warn_once(name, f"the Langfuse template did not compile: {type(exc).__name__}")
        fallback = default if default is not None else registered_prompts()[name].default
        text, prompt_obj = _compile(fallback, declared, variables), None
    return _remember(_result(name, text, prompt_obj))


def render_with(name: str, default: str, render: Callable[[str], str]) -> PromptResult:
    """Fetch ``name`` and render it with the caller's own function (for legacy templates)."""
    template, prompt_obj, _declared = resolve_template(name, default)
    try:
        text = render(template)
    except Exception:  # noqa: BLE001
        if prompt_obj is None:
            raise
        _warn_once(name, "the Langfuse template did not render")
        text, prompt_obj = render(default), None
    return _remember(_result(name, text, prompt_obj))


def _result(name: str, text: str, prompt_obj: Optional[Any]) -> PromptResult:
    if prompt_obj is None:
        return PromptResult(name=name, text=text, source=SOURCE_CODE_DEFAULT)
    return PromptResult(
        name=name,
        text=text,
        source=SOURCE_LANGFUSE,
        version=getattr(prompt_obj, "version", None),
        label=_label(),
        prompt=prompt_obj,
    )


# --------------------------------------------------------------------------------------
# Matching a generation to the prompts it was built from
# --------------------------------------------------------------------------------------


def _message_texts(input_: Any) -> List[str]:
    """The text of every message in a chat model input, system messages first."""
    if input_ is None:
        return []
    if isinstance(input_, str):
        return [input_]
    to_messages = getattr(input_, "to_messages", None)
    if callable(to_messages):
        try:
            input_ = to_messages()
        except Exception:
            return []
    if not isinstance(input_, (list, tuple)):
        return []
    system: List[str] = []
    other: List[str] = []
    for message in input_:
        role, content = None, None
        if isinstance(message, str):
            content = message
        elif isinstance(message, dict):
            role, content = message.get("role"), message.get("content")
        elif isinstance(message, (list, tuple)) and len(message) == 2:
            role, content = message
        else:
            role, content = getattr(message, "type", None), getattr(message, "content", None)
        if isinstance(content, list):
            content = "".join(
                block.get("text", "") for block in content if isinstance(block, dict) and isinstance(block.get("text"), str)
            )
        if not isinstance(content, str) or not content:
            continue
        (system if role in ("system", "developer") else other).append(content)
    return system + other


def match_prompts(input_: Any) -> List[PromptResult]:
    """The rendered prompts found in a chat model input, in message order, system first."""
    texts = _message_texts(input_)
    if not texts:
        return []
    with _LOCK:
        if not _RENDERED:
            return []
        rendered = list(reversed(_RENDERED.items()))  # newest first
    found: List[PromptResult] = []
    seen: set[str] = set()
    for content in texts:
        hit = next((result for text, result in rendered if text == content), None)
        if hit is None:
            candidates = [
                result for text, result in rendered if len(text) >= _MIN_SUBSTRING_MATCH and text in content
            ]
            hit = max(candidates, key=lambda result: len(result.text), default=None)
        if hit is not None and hit.name not in seen:
            seen.add(hit.name)
            found.append(hit)
    return found


def generation_metadata(found: Sequence[PromptResult]) -> Dict[str, Any]:
    """Metadata for a generation built from ``found``; the first prompt is the linked one."""
    if not found:
        return {}
    meta = found[0].trace_metadata()
    if len(found) > 1:
        meta["prompts"] = [
            f"{result.name}@{result.version}" if result.version is not None else f"{result.name}@{result.source}"
            for result in found
        ]
    return meta


def _with_metadata(config: Any, extra: Mapping[str, Any]) -> Dict[str, Any]:
    cfg = dict(config or {})
    cfg["metadata"] = {**dict(cfg.get("metadata") or {}), **extra}
    return cfg


def _with_callbacks(config: Dict[str, Any], callbacks: Optional[Sequence[Any]]) -> Dict[str, Any]:
    """Put the model's own handlers on the wrapper chain, so the chain is traced too.

    ``get_chat_model`` attaches the Langfuse handler to the model object. Without it on the
    config, the wrapper runs untraced and the generation has no parent to carry the link.
    """
    own = [handler for handler in (callbacks or []) if handler is not None]
    if not own:
        return config
    current = config.get("callbacks")
    if current is None:
        config["callbacks"] = list(own)
    elif isinstance(current, list):
        config["callbacks"] = current + [handler for handler in own if handler not in current]
    else:  # a callback manager from an enclosing run already carries the trace
        for handler in own:
            if handler not in current.handlers:
                current.add_handler(handler, inherit=True)
    return config


def _identity(value: Any) -> Any:
    return value


def _linked_chain(found: Sequence[PromptResult], body: Any) -> Any:
    """``marker | body``: the marker carries ``langfuse_prompt`` so the Langfuse callback links
    the generation inside ``body`` to that prompt version. The callback registers a prompt
    only on a chain run that has a parent, so the marker sits inside its own sequence."""
    from langchain_core.runnables import RunnableLambda

    linked = next(result for result in found if result.is_langfuse)
    run_name = f"prompt:{linked.name}" + (f" v{linked.version}" if linked.version is not None else "")
    marker = RunnableLambda(_identity, name=run_name).with_config(metadata={"langfuse_prompt": linked.prompt})
    return (marker | body).with_config(run_name=run_name)


def invoke_with_prompt_link(
    call: Callable[[Any, Any], Any], input_: Any, config: Any, callbacks: Optional[Sequence[Any]] = None
) -> Any:
    """Run ``call(input, config)`` so its generation names the prompt it was built from."""
    found = _found_for_trace(input_)
    if not found:
        return call(input_, config)
    cfg = _with_metadata(config, generation_metadata(found))
    if not any(result.is_langfuse for result in found):
        return call(input_, cfg)
    from langchain_core.runnables import RunnableLambda

    body = RunnableLambda(lambda value, config: call(value, config), name="generation")
    return _linked_chain(found, body).invoke(input_, _with_callbacks(cfg, callbacks))


async def ainvoke_with_prompt_link(
    call: Callable[[Any, Any], Any], input_: Any, config: Any, callbacks: Optional[Sequence[Any]] = None
) -> Any:
    """Async form of :func:`invoke_with_prompt_link`; ``call`` returns an awaitable."""
    found = _found_for_trace(input_)
    if not found:
        return await call(input_, config)
    cfg = _with_metadata(config, generation_metadata(found))
    if not any(result.is_langfuse for result in found):
        return await call(input_, cfg)
    from langchain_core.runnables import RunnableLambda

    async def run(value: Any, config: Any) -> Any:
        return await call(value, config)

    body = RunnableLambda(run, name="generation")
    return await _linked_chain(found, body).ainvoke(input_, _with_callbacks(cfg, callbacks))


def _found_for_trace(input_: Any) -> List[PromptResult]:
    try:
        from edrak.core.observability import is_observability_enabled

        if not is_observability_enabled():
            return []
        return match_prompts(input_)
    except Exception as exc:  # noqa: BLE001 - tracing never fails the call
        logger.debug("Could not match the prompt for a generation: %s", exc)
        return []


def prompt_versions() -> Dict[str, str]:
    """``name -> version`` (or ``code_default``) for each prompt rendered in this process.

    Evaluation runs record this so their results say which prompt versions produced them.
    """
    with _LOCK:
        used = dict(_LAST_USED)
    return {
        name: (str(result.version) if result.version is not None else result.source)
        for name, result in sorted(used.items())
    }


def configured_prompt_versions() -> Dict[str, str]:
    """``name -> version`` for every registered prompt, as Langfuse would serve it now."""
    out: Dict[str, str] = {}
    for name, spec in load_prompt_modules().items():
        try:
            _template, prompt_obj, _vars = resolve_template(name, spec.default)
        except Exception:  # noqa: BLE001
            prompt_obj = None
        version = getattr(prompt_obj, "version", None) if prompt_obj is not None else None
        out[name] = str(version) if version is not None else SOURCE_CODE_DEFAULT
    return out


@contextmanager
def record_prompt_versions(path: Optional[Path] = None) -> Iterator[Dict[str, List[str]]]:
    """Collect ``name -> [versions]`` for every prompt rendered inside the block.

    Tasks and threads started inside the block share the record. With ``path``, versions already
    in the file are kept (a paused run resumes in a new block) and the merged record is written
    back on exit, so evaluations of the run can say which prompt versions produced it.
    """
    record: Dict[str, List[str]] = {}
    if path is not None:
        try:
            loaded = json.loads(Path(path).read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                record = {str(k): [str(v) for v in (vs if isinstance(vs, list) else [vs])] for k, vs in loaded.items()}
        except FileNotFoundError:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.debug("Could not read %s: %s", path, exc)
    token = _RUN_VERSIONS.set(record)
    try:
        yield record
    finally:
        _RUN_VERSIONS.reset(token)
        if path is not None and record:
            try:
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                Path(path).write_text(json.dumps(record, indent=2, sort_keys=True), encoding="utf-8")
            except Exception as exc:  # noqa: BLE001 - recording never fails a run
                logger.debug("Could not write %s: %s", path, exc)


def run_prompt_metadata(record: Mapping[str, Any]) -> Dict[str, str]:
    """``prompt:<name> -> "3"`` (or ``"2,3"`` / ``code_default``) for experiment metadata."""
    out: Dict[str, str] = {}
    for name, versions in sorted(record.items()):
        values = versions if isinstance(versions, list) else [versions]
        out[f"prompt:{name}"] = ",".join(str(v) for v in values)
    return out


def reset_prompt_cache() -> None:
    """Forget fetched prompts, warnings and rendered texts (tests, and after a push)."""
    with _LOCK:
        _FETCHED.clear()
        _WARNED.clear()
        _RENDERED.clear()
        _LAST_USED.clear()
