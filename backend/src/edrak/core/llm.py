"""Shared chat model (NVIDIA by default; Ollama/OpenAI via LLM_PROVIDER), credential
resolution, and structured-output helpers.

Merged from feat/graphRag_version (Langfuse agent tagging, OpenAI-compatible client)
and feat/optimized_version (num_predict/timeout argument names, per-provider key helpers).
Both argument spellings are accepted so workers from either branch call it unchanged.
"""

import contextvars
import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from pydantic import PrivateAttr

from edrak.core.config import settings
from edrak.core.key_pool import KeyPool, shared_pool

logger = logging.getLogger(__name__)

# The language a run writes its user-facing prose in. Set once per run or request.
OUTPUT_LANG: contextvars.ContextVar[str] = contextvars.ContextVar("edrak_output_lang", default="en")

ARABIC_PROSE = (
    "Write every human-readable string value in Modern Standard Arabic. Keep JSON keys, "
    "enum values, ids, numbers, URLs, metric names, and company, product, and people names unchanged."
)
# A field such as statement_ar or gaps_ar: an Arabic twin of an English field.
_TWIN_FIELD = re.compile(r"\b[a-z]+(?:_[a-z]+)*_ar\b")
SKIP_TWINS = (
    "This run is in English: leave every field whose name ends in _ar empty "
    "(an empty string or an empty list). Do not write Arabic."
)


def set_output_language(lang: str | None) -> contextvars.Token:
    """Set the prose language for this task and the tasks it starts."""
    return OUTPUT_LANG.set("ar" if str(lang or "").lower().startswith("ar") else "en")


def language_instruction() -> str:
    """The extra system line a prose call needs, or an empty string."""
    return ARABIC_PROSE if OUTPUT_LANG.get() == "ar" else ""


def _messages(input: Any) -> Any:
    if isinstance(input, str):
        return [{"role": "user", "content": input}]
    if isinstance(input, list):
        return list(input)
    if hasattr(input, "to_messages"):
        return input.to_messages()
    return None


def _with_twin_rule(input: Any) -> Any:
    """On an English run, tell a call with Arabic twin fields to leave them empty.

    Arabic twins are only read on an Arabic run, so an English run does not pay for them.
    """
    if OUTPUT_LANG.get() == "ar" or not _TWIN_FIELD.search(str(input)):
        return input
    messages = _messages(input)
    if messages is None:
        return input
    return [*messages, {"role": "user", "content": SKIP_TWINS}]


def _with_language(input: Any) -> Any:
    """Prepend the Arabic prose line to a message list or a plain prompt."""
    line = language_instruction()
    if not line:
        return input
    if isinstance(input, str):
        return [{"role": "system", "content": line}, {"role": "user", "content": input}]
    if isinstance(input, list):
        return [{"role": "system", "content": line}, *input]
    if hasattr(input, "to_messages"):
        from langchain_core.messages import SystemMessage

        return [SystemMessage(content=line), *input.to_messages()]
    return input


class EdrakChat(ChatOpenAI):
    """The OpenAI-compatible chat model, with each generation linked to its prompt version.

    When the messages contain a prompt rendered by ``edrak.core.prompts.get_prompt``, the
    generation is linked to that Langfuse prompt version, or records ``prompt_source:
    code_default`` and the prompt name. With Langfuse inactive this is a plain ChatOpenAI.
    Structured output and tool binding go through ``invoke``/``ainvoke`` too.

    ``edrak_prose`` marks a user-facing writer: its strings follow OUTPUT_LANG.
    Other calls keep English and skip Arabic twin fields on an English run.
    """

    edrak_prose: bool = False

    # Set by get_chat_model when more than one key is configured: each call then
    # leases the least busy key and runs through a copy of this model built on it.
    _edrak_pool: Optional[KeyPool] = PrivateAttr(default=None)
    _edrak_init: dict = PrivateAttr(default_factory=dict)
    _edrak_delegates: dict = PrivateAttr(default_factory=dict)

    def _language(self, input: Any) -> Any:
        return _with_language(input) if self.edrak_prose else _with_twin_rule(input)

    def _delegate(self, key: str) -> ChatOpenAI:
        delegate = self._edrak_delegates.get(key)
        if delegate is None:
            delegate = ChatOpenAI(**self._edrak_init, api_key=key)
            self._edrak_delegates[key] = delegate
        return delegate

    def _pooled_invoke(self, value, cfg, **kwargs):
        pool = self._edrak_pool
        if pool is None or len(pool) < 2:
            return ChatOpenAI.invoke(self, value, cfg, **kwargs)
        tried: set[int] = set()
        while True:
            with pool.lease(tried) as (index, key):
                try:
                    return self._delegate(key).invoke(value, cfg, **kwargs)
                except Exception as exc:
                    if not _is_rate_limit(exc) or len(tried) + 1 >= len(pool):
                        raise
                    pool.cool_down(index)
                    tried.add(index)
                    logger.warning("LLM key #%d rate-limited; retrying on another pooled key", index + 1)

    async def _pooled_ainvoke(self, value, cfg, **kwargs):
        pool = self._edrak_pool
        if pool is None or len(pool) < 2:
            return await ChatOpenAI.ainvoke(self, value, cfg, **kwargs)
        tried: set[int] = set()
        while True:
            with pool.lease(tried) as (index, key):
                try:
                    return await self._delegate(key).ainvoke(value, cfg, **kwargs)
                except Exception as exc:
                    if not _is_rate_limit(exc) or len(tried) + 1 >= len(pool):
                        raise
                    pool.cool_down(index)
                    tried.add(index)
                    logger.warning("LLM key #%d rate-limited; retrying on another pooled key", index + 1)

    def invoke(self, input, config=None, **kwargs):  # noqa: A002 - LangChain's signature
        from edrak.core.prompts import invoke_with_prompt_link

        input = self._language(input)
        return invoke_with_prompt_link(
            lambda value, cfg: self._pooled_invoke(value, cfg, **kwargs), input, config, self._own_handlers()
        )

    async def ainvoke(self, input, config=None, **kwargs):  # noqa: A002
        from edrak.core.prompts import ainvoke_with_prompt_link

        input = self._language(input)
        return await ainvoke_with_prompt_link(
            lambda value, cfg: self._pooled_ainvoke(value, cfg, **kwargs), input, config, self._own_handlers()
        )

    def _own_handlers(self) -> list:
        callbacks = self.callbacks
        if callbacks is None:
            return []
        if isinstance(callbacks, list):
            return callbacks
        return list(getattr(callbacks, "handlers", []) or [])

def _is_rate_limit(exc: BaseException) -> bool:
    try:
        import openai

        if isinstance(exc, openai.RateLimitError):
            return True
    except Exception:
        pass
    return getattr(exc, "status_code", None) == 429


# Credentials are resolved from os.environ, but they normally live in .env, which
# pydantic reads into its own fields without exporting them. Load it here so the
# per-agent variables are visible. An existing environment variable wins over
# .env, which is the precedence you want for CI and local overrides.
_REPO_ENV = Path(__file__).resolve().parents[4] / ".env"
if _REPO_ENV.is_file():
    load_dotenv(_REPO_ENV, override=False)

# Components that can use independently managed credentials.
AGENTS = (
    "orchestrator",
    "competitor",
    "market",
    "internal",
    "cross_signal",
    "customer_trends",
)


def provider_key(name: str, agent: str | None = None, *, backup: bool = True) -> tuple[str, str]:
    """Resolve a credential and report which variable supplied it.

    Lookup order is the agent's primary, then the agent's backup, then the
    shared variable. A scoped variable therefore always beats the shared one,
    and the backup is only reached when the primary is absent or empty.

    An agent only ever reads its own scoped variables and the shared fallback.
    It never reads another agent's credentials.

    Returns the value and the name of the variable it came from, so a caller can
    log which credential was spent without ever logging the value.
    """
    if agent:
        scoped = f"{name}_{agent.upper()}"
        candidates = [scoped, f"{scoped}_BACKUP"] if backup else [scoped]
        for candidate in candidates:
            value = os.getenv(candidate, "").strip()
            if value:
                return value, candidate

    # Scoped variables only exist in the environment. The shared fallback also
    # checks settings, because API keys are Pydantic SecretStr values.
    value = os.getenv(name, "").strip()
    if value:
        return value, name
    configured = getattr(settings, name, None)
    configured = getattr(configured, "get_secret_value", lambda: configured)()
    if configured:
        return str(configured).strip(), name

    # Legacy generic configuration remains a fallback during provider migration.
    if name == "NVIDIA_API_KEY":
        value = os.getenv("LLM_API_KEY", "").strip()
        if value:
            return value, "LLM_API_KEY"
        configured = getattr(settings, "LLM_API_KEY", None)
        configured = getattr(configured, "get_secret_value", lambda: configured)()
        if configured:
            return str(configured).strip(), "LLM_API_KEY"
    return "", name


def provider_api_key(provider: str, agent: str | None = None) -> str:
    key_names = {
        "nvidia": "NVIDIA_API_KEY",
        "ollama": "OLLAMA_API_KEY",
        "openai": "OPENAI_API_KEY",
    }
    key_name = key_names.get(provider)
    if key_name is None:
        raise RuntimeError(
            f"Unsupported LLM provider {provider!r}; supported providers: "
            "nvidia, ollama, openai."
        )
    key, variable = provider_key(key_name, agent)
    if not key:
        key, variable = provider_key("LLM_API_KEY", agent)
    if not key:
        raise RuntimeError(
            f"{key_name} is not configured. Set {key_name} (or legacy LLM_API_KEY) "
            "in the environment or .env."
        )
    logger.info("LLM credential resolved from %s", variable)
    return key


def nvidia_key(agent: str | None = None) -> str:
    provider = os.getenv(
        "LLM_PROVIDER",
        getattr(settings, "LLM_PROVIDER", "nvidia"),
    ).strip().lower()
    return provider_api_key(provider, agent)


def _split_keys(raw: str) -> list[str]:
    return [part.strip() for part in re.split(r"[,\s]+", raw or "") if part.strip()]


def nvidia_key_pool() -> list[str]:
    """Extra NVIDIA keys from NVIDIA_API_KEY_POOL (comma separated)."""
    raw = os.getenv("NVIDIA_API_KEY_POOL", "")
    if not raw.strip():
        configured = getattr(settings, "NVIDIA_API_KEY_POOL", None)
        raw = str(getattr(configured, "get_secret_value", lambda: configured)() or "")
    return _split_keys(raw)


def provider_api_keys(provider: str, agent: str | None = None) -> list[str]:
    """Every key a call for this agent may use, the primary first.

    An agent with its own NVIDIA_API_KEY_<AGENT> (or _BACKUP) keeps using only
    that key. Otherwise NVIDIA calls share the pool: NVIDIA_API_KEY (or legacy
    LLM_API_KEY) plus NVIDIA_API_KEY_POOL.
    """
    primary = provider_api_key(provider, agent)
    if provider != "nvidia":
        return [primary]
    if agent:
        scoped = f"NVIDIA_API_KEY_{agent.upper()}"
        if os.getenv(scoped, "").strip() or os.getenv(f"{scoped}_BACKUP", "").strip():
            return [primary]
    keys = [primary]
    for key in nvidia_key_pool():
        if key not in keys:
            keys.append(key)
    return keys


DEFAULT_MAX_TOKENS = 16384
# optimized_version names for the same ceilings. A structured reply over a real
# evidence pool runs long; long-form stages (decision analysis) get twice the room.
DEFAULT_NUM_PREDICT = DEFAULT_MAX_TOKENS
LONG_FORM_NUM_PREDICT = 32768
NATIVE_BASE_URL = "https://ollama.com"


def ollama_key(agent: str | None = None) -> str:
    return provider_api_key("ollama", agent)


def openai_key(agent: str | None = None) -> str:
    return provider_api_key("openai", agent)


def _float_setting(name: str, fallback: float) -> float:
    value = os.getenv(name)
    return float(value) if value else fallback


def _tracing_metadata(effective_agent: Optional[str], trace_tags: list, trace_name: str) -> dict:
    """Model metadata. Langfuse keys are added only while Langfuse is active."""
    meta = {"agent": effective_agent or "default"}
    try:
        from edrak.core.observability import (
            get_current_feature,
            get_current_session_id,
            get_current_workspace,
            is_observability_enabled,
            refresh_trace_attributes,
        )

        feature = get_current_feature()
        if feature:
            meta["feature"] = feature
        if not is_observability_enabled():
            return meta
        # The langfuse_* keys below only count when this model is the root of the LangChain run;
        # the propagated attributes also cover models that run inside a chain.
        refresh_trace_attributes()
        meta["langfuse_tags"] = trace_tags
        meta["langfuse_trace_name"] = trace_name
        session_id = get_current_session_id()
        if session_id:
            meta["langfuse_session_id"] = str(session_id)
        workspace = get_current_workspace()
        if workspace:
            meta["langfuse_user_id"] = str(workspace)
    except Exception:
        return meta
    return meta


def get_chat_model(
    model: Optional[str] = None,
    *,
    agent: Optional[str] = None,
    provider: Optional[str] = None,
    temperature: Optional[float] = None,
    timeout_seconds: Optional[float] = None,
    max_tokens: Optional[int] = None,
    base_url: Optional[str] = None,
    callbacks: Optional[list] = None,
    num_predict: Optional[int] = None,
    timeout: Optional[float] = None,
    prose: bool = False,
) -> EdrakChat:
    """The chat model every component uses.

    `agent` selects which credential and tracing tags are used.
    `num_predict` / `timeout` are accepted as aliases of `max_tokens` / `timeout_seconds`.
    """
    if max_tokens is None:
        max_tokens = num_predict
    if timeout_seconds is None:
        timeout_seconds = timeout
    provider_override = provider
    configured_provider = os.getenv(
        "LLM_PROVIDER",
        getattr(settings, "LLM_PROVIDER", "nvidia"),
    ).strip().lower()
    provider = (provider_override or configured_provider).strip().lower()
    if provider not in ("nvidia", "ollama", "openai"):
        raise RuntimeError(
            f"Unsupported LLM_PROVIDER {provider!r}; supported providers: nvidia, ollama, openai."
        )

    # Resolve effective agent from parameter or ambient contextvar
    effective_agent = agent
    try:
        from edrak.core.observability import get_current_agent
        if not effective_agent:
            effective_agent = get_current_agent()
    except Exception:
        pass

    agent_tag = f"agent:{effective_agent}" if effective_agent else "agent:default"
    trace_name = f"agent-{effective_agent}" if effective_agent else "agent-default"
    trace_tags = [agent_tag]
    trace_metadata = _tracing_metadata(effective_agent, trace_tags, trace_name)

    extra_kwargs = {
        "tags": trace_tags,
        "metadata": trace_metadata,
    }
    if callbacks is not None:
        extra_kwargs["callbacks"] = list(callbacks)
    else:
        try:
            from edrak.core.observability import get_langfuse_callback_handler, is_observability_enabled

            if is_observability_enabled():
                handler = get_langfuse_callback_handler(tags=trace_tags, trace_name=trace_name)
                if handler is not None:
                    extra_kwargs["callbacks"] = [handler]
        except Exception:
            pass

    prefix = {
        "nvidia": "NVIDIA",
        "ollama": "OLLAMA",
        "openai": "OPENAI",
    }[provider]
    configured_temperature = _float_setting(
        f"{prefix}_TEMPERATURE",
        _float_setting("LLM_TEMPERATURE", getattr(settings, f"{prefix}_TEMPERATURE", 0.2)),
    )
    configured_timeout = _float_setting(
        f"{prefix}_TIMEOUT_S", getattr(settings, f"{prefix}_TIMEOUT_S", 60.0)
    )
    configured_model = (
        os.getenv(f"{prefix}_MODEL")
        or os.getenv("LLM_MODEL")
        or getattr(settings, f"{prefix}_MODEL", None)
        or getattr(settings, "LLM_MODEL", "gpt-oss:120b")
    )
    default_base_url = (
        "https://api.openai.com/v1"
        if provider == "openai"
        else "https://ollama.com/v1"
    )
    if provider_override is None:
        configured_base_url = (
            base_url
            or os.getenv(f"{prefix}_BASE_URL")
            or os.getenv("LLM_BASE_URL")
            or getattr(settings, f"{prefix}_BASE_URL", None)
            or getattr(settings, "LLM_BASE_URL", default_base_url)
        )
    else:
        configured_base_url = (
            base_url
            or os.getenv(f"{prefix}_BASE_URL")
            or getattr(settings, f"{prefix}_BASE_URL", None)
            or default_base_url
        )
    if configured_base_url and not configured_base_url.rstrip("/").endswith("/v1") and "api.openai.com" not in configured_base_url:
        configured_base_url = configured_base_url.rstrip("/") + "/v1"
    init = dict(
        model=model or configured_model,
        base_url=configured_base_url,
        temperature=configured_temperature if temperature is None else temperature,
        max_tokens=max_tokens or DEFAULT_MAX_TOKENS,
        timeout=timeout_seconds if timeout_seconds is not None else configured_timeout,
        max_retries=2,
        **extra_kwargs,
    )
    keys = provider_api_keys(provider, agent)
    chat = EdrakChat(api_key=keys[0], edrak_prose=prose, **init)
    if len(keys) > 1:
        chat._edrak_pool = shared_pool(keys)
        chat._edrak_init = init
    return chat


def message_text(message: object) -> str:
    """Extract text from a LangChain message, including provider content blocks."""
    content = getattr(message, "content", message)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        text_blocks = [
            block["text"]
            for block in content
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        ]
        if text_blocks:
            return "".join(text_blocks)
    return str(content)


def schema_instruction(schema: type) -> dict:
    """Restate the expected output shape in a user-facing prompt message."""
    return {
        "role": "user",
        "content": (
            "Reply with only a JSON object that validates against this JSON schema, "
            "with no prose and no code fences:\n"
            + json.dumps(schema.model_json_schema(), ensure_ascii=False)
        ),
    }


def get_structured(
    schema,
    model: Optional[str] = None,
    *,
    agent: Optional[str] = None,
    temperature: Optional[float] = None,
    method: str = "json_schema",
    timeout: Optional[float] = None,
    provider: Optional[str] = None,
    max_tokens: Optional[int] = None,
    prose: bool = False,
):
    """A model bound to `schema` for structured output.

    `prose=True` marks a user-facing writer: its strings follow the run's OUTPUT_LANG.

    The schema is also restated in the prompt to keep the requested object
    shape explicit for NVIDIA's OpenAI-compatible endpoint.
    """
    effective_agent = agent
    try:
        from edrak.core.observability import get_current_agent
        if not effective_agent:
            effective_agent = get_current_agent()
    except Exception:
        pass

    agent_tag = f"agent:{effective_agent}" if effective_agent else "agent:default"
    trace_name = f"agent-{effective_agent}" if effective_agent else "agent-default"
    trace_meta = _tracing_metadata(effective_agent, [agent_tag], trace_name)

    runnable = get_chat_model(
        model, agent=effective_agent, temperature=temperature,
        timeout_seconds=timeout, provider=provider, prose=prose,
    ).with_structured_output(
        schema, method=method, max_tokens=max_tokens or DEFAULT_MAX_TOKENS
    )
    return runnable.with_config(metadata=trace_meta, tags=[agent_tag])


def get_json_object(
    system: str,
    user: str,
    *,
    agent: Optional[str] = None,
    model: Optional[str] = None,
    temperature: Optional[float] = None,
    callbacks: Optional[list] = None,
    prose: bool = False,
) -> dict:
    """Ask for a JSON object and return it as a dict.

    For callers whose reply shape is large, optional or still evolving, where
    pinning a pydantic schema would be more churn than the guarantee is worth.
    """
    effective_agent = agent
    try:
        from edrak.core.observability import get_current_agent
        if not effective_agent:
            effective_agent = get_current_agent()
    except Exception:
        pass

    agent_tag = f"agent:{effective_agent}" if effective_agent else "agent:default"
    trace_name = f"agent-{effective_agent}" if effective_agent else "agent-default"
    trace_meta = _tracing_metadata(effective_agent, [agent_tag], trace_name)

    cfg = {"metadata": trace_meta, "tags": [agent_tag]}
    message = get_chat_model(
        model, agent=effective_agent, temperature=temperature, callbacks=callbacks, prose=prose
    ).invoke(
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
        config=cfg,
        max_tokens=DEFAULT_MAX_TOKENS,
    )
    text = message_text(message).strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        raise ValueError(f"model reply contained no JSON object: {text[:200]!r}")
    return json.loads(match.group(0))
