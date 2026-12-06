"""LLM access for EDRAK.

One model, one client. Every component builds its chat model here, so there is
a single place where the provider, endpoint, credential and output method are
decided.

The provider is OpenRouter. The endpoint is OpenAI-compatible
(https://openrouter.ai/api/v1). The default model is openai/gpt-oss-120b:
a 117B mixture-of-experts model (5.1B active) with a 131K context, native
structured output, and a reasoning effort control. That is the same model
the structured-output path in this file was measured on, and 131K covers
the research and profile blocks this project sends.

Structured output goes through json_schema plus the schema restated in the
prompt, and both halves are load-bearing. Measured on gpt-oss:120b against the
schemas this project actually sends, first attempt, repair off:

  json_schema + schema instruction   works on flat and nested schemas alike
  function_calling                  0/5 on every nested-list schema tried

Tool calling is not merely worse here, it returns nothing at all for a schema
whose top-level field is a list of objects, which is most of them. And
`json_schema` alone is not sufficient: without the instruction the model
answers in prose or picks its own shape, such as returning the bare array
instead of the object wrapping it.

So `get_structured` binds json_schema and `schema_instruction` puts the schema
in the prompt. Do not drop either, and do not copy a method from another
worker without measuring it on that worker's own schemas.
"""

import asyncio
import contextvars
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Optional

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

from edrak.core.config import settings

logger = logging.getLogger(__name__)

# Credentials are resolved from os.environ, but they normally live in .env, which
# pydantic reads into its own fields without exporting them. Load it here so the
# per-agent variables are visible. An existing environment variable wins over
# .env, which is the precedence you want for CI and local overrides.
_REPO_ENV = Path(__file__).resolve().parents[4] / ".env"
if _REPO_ENV.is_file():
    load_dotenv(_REPO_ENV, override=False)

# Every component that can call a model. Each maps to its own credential so one
# agent exhausting its quota cannot starve the others. One OpenRouter key is
# shared across the account; scoped keys still work when each agent has its own.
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
    It never reads another agent's, which is what keeps one agent's exhausted
    quota from affecting the rest.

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
    # checks settings, because a credential renamed with an alias (LLM_API_KEY
    # for OPENROUTER_API_KEY) is resolved there and never reaches os.environ.
    value = os.getenv(name, "").strip()
    if value:
        return value, name
    configured = getattr(settings, name, None)
    configured = getattr(configured, "get_secret_value", lambda: configured)()
    return str(configured or "").strip(), name


def openrouter_key(agent: str | None = None) -> str:
    key, variable = provider_key("OPENROUTER_API_KEY", agent)
    if not key:
        raise RuntimeError(
            f"{variable} is not configured. Set it in the environment or .env. "
            "Create a key at https://openrouter.ai/keys"
        )
    logger.info("LLM credential resolved from %s", variable)
    return key


def nvidia_key(agent: str | None = None) -> str:
    key, variable = provider_key("NVIDIA_API_KEY", agent)
    if not key:
        raise RuntimeError(
            f"{variable} is not configured. Set NVIDIA_API_KEY (or a scoped "
            "NVIDIA_API_KEY_<AGENT>) in the environment or repository .env file. "
            "Create a key at https://build.nvidia.com/settings/api-keys"
        )
    logger.info("LLM credential resolved from %s", variable)
    return key


def openai_key(agent: str | None = None) -> str:
    key, variable = provider_key("OPENAI_API_KEY", agent)
    if not key:
        raise RuntimeError(
            f"{variable} is not configured. Set OPENAI_API_KEY (or a scoped "
            "OPENAI_API_KEY_<AGENT>) in the environment or repository .env file."
        )
    logger.info("LLM credential resolved from %s", variable)
    return key


def _float_setting(name: str, fallback: float) -> float:
    value = os.getenv(name)
    return float(value) if value else fallback


# A structured reply over a real evidence pool runs long: internal synthesis
# reached 2048 on eight items and was cut off mid-string, which surfaces as a
# JSON parse error rather than as a truncation. This leaves room for a reply
# several times that size. It is a ceiling, not a target; temperature and the
# schema decide the actual length. gpt-oss-120b accepts far more than this;
# 16384 stays inside a single completion without inviting a runaway reply.
DEFAULT_MAX_TOKENS = 16384
LONG_FORM_NUM_PREDICT = 32768

# One try plus two retries. These happen here, not inside the HTTP client, so
# each failed attempt can be written to the trace before the next try.
_CALL_ATTEMPTS = 3
_TRANSIENT_STATUS = frozenset({429, 500, 502, 503, 504})

# bind().invoke re-enters EdrakChat.invoke. The outer call owns the retry.
_IN_CALL: contextvars.ContextVar[bool] = contextvars.ContextVar("edrak_llm_in_call", default=False)

# The language a run writes its user-facing prose in. Set once per run or request.
OUTPUT_LANG: contextvars.ContextVar[str] = contextvars.ContextVar("edrak_output_lang", default="en")

ARABIC_PROSE = (
    "Write every human-readable string value in Modern Standard Arabic. Keep JSON keys, "
    "enum values, ids, numbers, URLs, metric names, and company, product, and people names unchanged."
)


def set_output_language(lang: str | None) -> contextvars.Token:
    """Set the prose language for this task and the tasks it starts."""
    return OUTPUT_LANG.set("ar" if str(lang or "").lower().startswith("ar") else "en")


def language_instruction() -> str:
    """The extra system line a prose call needs, or an empty string."""
    return ARABIC_PROSE if OUTPUT_LANG.get() == "ar" else ""


# A field such as statement_ar or gaps_ar: an Arabic twin of an English field.
_TWIN_FIELD = re.compile(r"\b[a-z]+(?:_[a-z]+)*_ar\b")
SKIP_TWINS = (
    "This run is in English: leave every field whose name ends in _ar empty "
    "(an empty string or an empty list). Do not write Arabic."
)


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


def _transient(exc: BaseException) -> bool:
    """Rate limits, server errors, and dropped connections are worth another try."""
    status = getattr(exc, "status_code", None)
    response = getattr(exc, "response", None)
    if status is None and response is not None:
        status = getattr(response, "status_code", None)
    if status in _TRANSIENT_STATUS:
        return True
    return isinstance(exc, (TimeoutError, ConnectionError)) or type(exc).__name__ in {
        "Timeout",
        "APITimeoutError",
        "APIConnectionError",
        "ConnectError",
        "ReadTimeout",
        "ConnectTimeout",
        "RemoteProtocolError",
    }


def _record_retry(agent: str, attempt: int, exc: BaseException) -> None:
    from edrak.core.observability import record_event

    # A retry is progress, not a failure. WARNING is reserved for provider exhaustion.
    record_event(
        "retry",
        agent=agent or "llm",
        level="DEFAULT",
        message=f"attempt {attempt} failed: {type(exc).__name__}: {exc}",
        metadata={"attempt": attempt},
    )


class EdrakChat(ChatOpenAI):
    """ChatOpenAI that also accepts the Ollama-era `format` and `reasoning` invoke kwargs.

    Profile import passes the JSON schema as `format` and a reasoning effort as
    `reasoning`. OpenRouter takes those as response_format and reasoning.effort.
    Thinking stays off unless a call asks for it, so a long JSON reply is not
    spent on a reasoning trace.

    ``edrak_agent`` is stamped onto every call so the trace shows which worker
    made it. The HTTP client does not retry on its own; this class does, and
    records each failed attempt.
    """

    edrak_agent: str = ""
    # User-facing writer. Follows OUTPUT_LANG; workers and planners stay English.
    edrak_prose: bool = False

    def _config_for_agent(self, config: Optional[dict]) -> dict:
        cfg = dict(config or {})
        from edrak.core.observability import agent_label, current_agent

        # Prefer the open agent_scope label so a stage that borrows another
        # credential (verification → orchestrator key) is still tagged as itself.
        agent = current_agent() or agent_label(self.edrak_agent)
        if not agent:
            return cfg
        metadata = dict(cfg.get("metadata") or {})
        metadata["agent"] = agent
        lf_tags = [str(tag) for tag in (metadata.get("langfuse_tags") or [])]
        if agent not in lf_tags:
            lf_tags.append(agent)
        metadata["langfuse_tags"] = lf_tags
        cfg["metadata"] = metadata
        tags = [str(tag) for tag in (cfg.get("tags") or [])]
        if agent not in tags:
            tags.append(agent)
        cfg["tags"] = tags
        # Always name the generation after the agent. Leaving LangChain's default
        # (ChatOpenAI) is what made the tree unreadable.
        cfg["run_name"] = agent
        return cfg

    def _prepare_call(self, config: Optional[dict], kwargs: dict) -> tuple[dict, dict]:
        fmt = kwargs.pop("format", None)
        reasoning = kwargs.pop("reasoning", None)
        extra_body = dict(kwargs.pop("extra_body", None) or {})
        if reasoning:
            effort = str(reasoning).lower()
            if effort not in {"minimal", "low", "medium", "high"}:
                effort = "low"
            extra_body["reasoning"] = {"effort": effort}
        bind_kwargs: dict[str, Any] = {}
        if fmt is not None:
            bind_kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "response", "schema": fmt},
            }
        if extra_body:
            bind_kwargs["extra_body"] = extra_body
        return self._config_for_agent(config), bind_kwargs

    def _once(self, input: Any, config: dict, kwargs: dict, bind_kwargs: dict) -> Any:
        if not bind_kwargs:
            return super().invoke(input, config=config, **kwargs)
        return self.bind(**bind_kwargs).invoke(input, config=config, **kwargs)

    async def _aonce(self, input: Any, config: dict, kwargs: dict, bind_kwargs: dict) -> Any:
        if not bind_kwargs:
            return await super().ainvoke(input, config=config, **kwargs)
        return await self.bind(**bind_kwargs).ainvoke(input, config=config, **kwargs)

    def _retry(self, call: Callable[[], Any]) -> Any:
        agent = self.edrak_agent or "llm"
        for attempt in range(1, _CALL_ATTEMPTS + 1):
            try:
                return call()
            except Exception as exc:
                if attempt >= _CALL_ATTEMPTS or not _transient(exc):
                    raise
                _record_retry(agent, attempt, exc)
                time.sleep(min(0.5 * attempt, 4))
        raise AssertionError("unreachable")

    async def _aretry(self, call: Callable[[], Any]) -> Any:
        agent = self.edrak_agent or "llm"
        for attempt in range(1, _CALL_ATTEMPTS + 1):
            try:
                return await call()
            except Exception as exc:
                if attempt >= _CALL_ATTEMPTS or not _transient(exc):
                    raise
                _record_retry(agent, attempt, exc)
                await asyncio.sleep(min(0.5 * attempt, 4))
        raise AssertionError("unreachable")

    def invoke(self, input: Any, config: Optional[dict] = None, **kwargs: Any) -> Any:
        config, bind_kwargs = self._prepare_call(config, kwargs)
        if _IN_CALL.get():
            return self._once(input, config, kwargs, bind_kwargs)
        input = _with_language(input) if self.edrak_prose else _with_twin_rule(input)
        token = _IN_CALL.set(True)
        try:
            return self._retry(lambda: self._once(input, config, kwargs, bind_kwargs))
        finally:
            _IN_CALL.reset(token)

    async def ainvoke(self, input: Any, config: Optional[dict] = None, **kwargs: Any) -> Any:
        config, bind_kwargs = self._prepare_call(config, kwargs)
        if _IN_CALL.get():
            return await self._aonce(input, config, kwargs, bind_kwargs)
        input = _with_language(input) if self.edrak_prose else _with_twin_rule(input)
        token = _IN_CALL.set(True)
        try:
            return await self._aretry(lambda: self._aonce(input, config, kwargs, bind_kwargs))
        finally:
            _IN_CALL.reset(token)


def get_chat_model(
    model: Optional[str] = None,
    *,
    agent: Optional[str] = None,
    temperature: Optional[float] = None,
    base_url: Optional[str] = None,
    max_tokens: Optional[int] = None,
    num_predict: Optional[int] = None,
    timeout: Optional[float] = None,
    callbacks: Optional[list] = None,
    provider: Optional[str] = None,
    prose: bool = False,
) -> EdrakChat:
    """The chat model every component uses.

    The default provider is NVIDIA NIM. `provider="openai"` or `"openrouter"` is for the
    few callers that name one. `agent` selects a scoped key when one is set.
    `num_predict` is the name older callers use for the output ceiling.
    """
    chosen = (provider or "nvidia").strip().lower()
    ceiling = max_tokens or num_predict or DEFAULT_MAX_TOKENS
    if chosen == "openai":
        return EdrakChat(
            model=model or "gpt-4o-mini",
            base_url=base_url or os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"),
            api_key=openai_key(agent),
            temperature=0.2 if temperature is None else temperature,
            max_tokens=ceiling,
            timeout=timeout or 180,
            max_retries=0,
            edrak_agent=agent or "",
            edrak_prose=prose,
            callbacks=callbacks,
        )
    if chosen == "openrouter":
        return EdrakChat(
            model=model or settings.OPENROUTER_MODEL,
            base_url=base_url or settings.OPENROUTER_BASE_URL,
            api_key=openrouter_key(agent),
            temperature=settings.OPENROUTER_TEMPERATURE if temperature is None else temperature,
            max_tokens=ceiling,
            timeout=timeout or settings.OPENROUTER_TIMEOUT_S,
            max_retries=0,
            edrak_agent=agent or "",
            edrak_prose=prose,
            callbacks=callbacks,
        )
    return EdrakChat(
        model=model or settings.NVIDIA_MODEL,
        base_url=base_url or settings.NVIDIA_BASE_URL,
        api_key=nvidia_key(agent),
        temperature=settings.NVIDIA_TEMPERATURE if temperature is None else temperature,
        max_tokens=ceiling,
        timeout=timeout or settings.NVIDIA_TIMEOUT_S,
        max_retries=0,
        edrak_agent=agent or "",
        edrak_prose=prose,
        callbacks=callbacks,
    )


def schema_instruction(schema: type) -> dict:
    """Restate `schema` in the prompt as the shape to answer with.

    Every structured call needs this. json_schema alone does not hard-constrain
    the decoder, so without it the model answers in prose or picks its own
    shape. Measured on the cross-signal schema: 0/5 without this message, 5/5
    with it.
    """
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
    prose: bool = False,
):
    """A model bound to `schema` for structured output.

    `prose=True` marks a user-facing writer: its strings follow the run's OUTPUT_LANG.

    Defaults to `json_schema`, with the schema restated in the prompt by
    `schema_instruction`. Measured, not preferred: `function_calling`, the
    previous default, returned no structured output at all on every
    nested-list schema tried here. Pass `method` only with a measurement
    behind it, and never without the instruction.

    json_schema steers the reply rather than hard-constraining the decoder, so
    still validate: a prose reply or a wrong top-level shape does slip
    through when the instruction is omitted.
    """
    runnable = get_chat_model(
        model, agent=agent, temperature=temperature, timeout=timeout, provider=provider, prose=prose
    ).with_structured_output(schema, method=method)
    try:
        from edrak.core.observability import get_current_prompt_obj
        prompt_obj = get_current_prompt_obj()
        if prompt_obj is not None:
            return runnable.with_config(metadata={"langfuse_prompt": prompt_obj})
    except Exception:
        pass
    return runnable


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
    try:
        from edrak.core.observability import get_current_prompt_obj
        prompt_obj = get_current_prompt_obj()
        cfg = {"metadata": {"langfuse_prompt": prompt_obj}} if prompt_obj is not None else None
    except Exception:
        cfg = None
    message = get_chat_model(
        model, agent=agent, temperature=temperature, callbacks=callbacks, prose=prose
    ).invoke([{"role": "system", "content": system}, {"role": "user", "content": user}], config=cfg)
    text = message.content if isinstance(message.content, str) else json.dumps(message.content, ensure_ascii=False)
    text = text.strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        raise ValueError(f"model reply contained no JSON object: {text[:200]!r}")
    return json.loads(match.group(0))
