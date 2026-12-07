"""Observability, tracing, and prompt management for EDRAK via Langfuse.

Provides centralized tracing, execution graph visualization, token accounting,
and prompt versioning with zero-overhead offline fallbacks.
"""

from __future__ import annotations

import contextvars
import functools
import inspect
import logging
import os
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, List, Optional

from edrak.core.config import settings

logger = logging.getLogger(__name__)

_CLIENT: Optional[Any] = None
_CLIENT_INITIALIZED: bool = False
# None until the server startup check runs. False means that check failed, and
# tracing stays off for the rest of the process.
_LANGFUSE_HEALTHY: Optional[bool] = None
# Open propagate_attributes scopes of the current context (see _propagate_trace_attributes).
_TRACE_SCOPES: contextvars.ContextVar[tuple] = contextvars.ContextVar("edrak_langfuse_trace_scopes", default=())
_INACTIVE_WARNED: bool = False
_HEALTH_TIMEOUT_S = 3.0
# One handler per public key. LangChain drops a handler it already holds only when it is the same
# object, so a new one per model recorded every call twice (the graph's and the model's).
_HANDLERS: Dict[str, Any] = {}
_CURRENT_PROMPT_OBJ: contextvars.ContextVar[Optional[Any]] = contextvars.ContextVar(
    "_CURRENT_PROMPT_OBJ", default=None
)
_CURRENT_AGENT: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "_CURRENT_AGENT", default=None
)
_CURRENT_SESSION_ID: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "_CURRENT_SESSION_ID", default=None
)
# Who the LLM call is for, and which product feature made it. Every generation carries both, so
# the Usage tab can scope usage to one workspace and group spend outside analysis runs.
_CURRENT_WORKSPACE: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "_CURRENT_WORKSPACE", default=None
)
_CURRENT_FEATURE: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "_CURRENT_FEATURE", default=None
)


def get_current_prompt_obj() -> Optional[Any]:
    """Return the active Langfuse prompt client object in the current context."""
    return _CURRENT_PROMPT_OBJ.get()


def set_current_prompt_obj(prompt_obj: Optional[Any]) -> None:
    """Explicitly set the active Langfuse prompt client object in the current context."""
    _CURRENT_PROMPT_OBJ.set(prompt_obj)


def get_current_agent() -> Optional[str]:
    """Return the active agent identifier in the current context."""
    return _CURRENT_AGENT.get()


def set_current_agent(agent: Optional[str]) -> None:
    """Set the active agent identifier in the current context."""
    _CURRENT_AGENT.set(agent)


def get_current_session_id() -> Optional[str]:
    """Return the active session/request ID in the current context."""
    return _CURRENT_SESSION_ID.get()


def set_current_session_id(session_id: Optional[str]) -> None:
    """Set the active session/request ID in the current context (also Langfuse's session_id)."""
    _CURRENT_SESSION_ID.set(session_id)
    if session_id:
        _propagate_trace_attributes(session_id=str(session_id))


def get_current_workspace() -> Optional[str]:
    """Return the workspace the current LLM work belongs to."""
    return _CURRENT_WORKSPACE.get()


def set_current_workspace(workspace_id: Optional[str]) -> None:
    """Set the workspace the current LLM work belongs to (sent to Langfuse as user_id)."""
    _CURRENT_WORKSPACE.set(workspace_id or None)
    if workspace_id:
        _propagate_trace_attributes(user_id=str(workspace_id))


_PROPAGATED_CONTEXT_KEY = "langfuse.propagated.{}"  # how the Langfuse SDK stores them in the context


def refresh_trace_attributes() -> None:
    """Re-apply the workspace and session to the Langfuse context if something dropped them.

    The FastAPI OpenTelemetry instrumentation runs dependencies (where the workspace is set) in a
    span context it detaches before the endpoint runs, which drops the propagated attributes while
    the context variables above survive. The model factories call this, so the attributes are in
    place wherever the LLM work actually starts.
    """
    workspace, session_id = _CURRENT_WORKSPACE.get(), _CURRENT_SESSION_ID.get()
    if not workspace and not session_id:
        return
    try:
        from opentelemetry import context as otel_context

        missing: Dict[str, str] = {}
        if workspace and otel_context.get_value(_PROPAGATED_CONTEXT_KEY.format("user_id")) != str(workspace):
            missing["user_id"] = str(workspace)
        if session_id and otel_context.get_value(_PROPAGATED_CONTEXT_KEY.format("session_id")) != str(session_id):
            missing["session_id"] = str(session_id)
    except Exception:  # noqa: BLE001 - tracing must never break the caller
        return
    if missing:
        _propagate_trace_attributes(**missing)


def _propagate_trace_attributes(**attributes: str) -> None:
    """Put trace attributes on every Langfuse span created from here on in this context.

    The model metadata (``langfuse_user_id``, ``langfuse_session_id``) only reaches Langfuse when
    the model is the root of the LangChain run; when it runs inside a chain (a prompt chain,
    guardrails, structured output) the root chain's metadata wins and the user would be lost.
    ``propagate_attributes`` works on the OpenTelemetry context instead, so every span is covered.

    The scope is entered and deliberately not exited: it lives in the current context (a request
    or a background task) and ends with it, the same lifetime as the context variables above.
    ``propagate_attributes`` is a generator context manager, so a reference is kept in a context
    variable: dropping it would close the generator and detach the attributes at once. When the
    context ends, the SDK's teardown ignores the detach from another context.
    """
    if get_langfuse_client() is None:
        return
    try:
        from langfuse import propagate_attributes

        scope = propagate_attributes(**attributes)
        scope.__enter__()
        _TRACE_SCOPES.set((*_TRACE_SCOPES.get(), scope))
    except Exception as exc:  # noqa: BLE001 - tracing must never break the caller
        logger.debug("Could not propagate Langfuse trace attributes %s: %s", sorted(attributes), exc)


def get_current_feature() -> Optional[str]:
    """Return the product feature the current LLM work belongs to."""
    return _CURRENT_FEATURE.get()


def set_current_feature(feature: Optional[str]) -> None:
    """Set the product feature (pipeline, chat, company_research, ...) for the current LLM work."""
    _CURRENT_FEATURE.set(feature or None)


def _credentials() -> tuple[Optional[str], Optional[str], str]:
    pub_key = getattr(settings, "LANGFUSE_PUBLIC_KEY", None) or os.getenv("LANGFUSE_PUBLIC_KEY")
    sec_key = getattr(settings, "LANGFUSE_SECRET_KEY", None) or os.getenv("LANGFUSE_SECRET_KEY")
    host = getattr(settings, "LANGFUSE_HOST", None) or os.getenv("LANGFUSE_HOST") or "http://localhost:3000"
    return pub_key, sec_key, str(host).rstrip("/")


def _warn_langfuse_inactive(reason: str) -> None:
    """Log the inactive state once per process. Later calls stay quiet."""
    global _INACTIVE_WARNED
    if _INACTIVE_WARNED:
        return
    _INACTIVE_WARNED = True
    logger.warning("Langfuse is inactive: %s", reason)


def _mark_langfuse_inactive(reason: str) -> None:
    """Turn Langfuse off for this process and warn once."""
    global _CLIENT, _CLIENT_INITIALIZED, _LANGFUSE_HEALTHY
    _LANGFUSE_HEALTHY = False
    _CLIENT = None
    _CLIENT_INITIALIZED = False
    _warn_langfuse_inactive(reason)


def _read_http(url: str, timeout: float, headers: Optional[Dict[str, str]] = None) -> tuple[int, bytes]:
    import urllib.error
    import urllib.request

    request = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(response.status), response.read(4096)
    except urllib.error.HTTPError as exc:
        body = exc.read(4096) if exc.fp is not None else b""
        return int(exc.code), body


def _probe_langfuse(host: str, public_key: str, secret_key: str, timeout: float) -> tuple[bool, str]:
    """Reach the public health route, then confirm the keys belong to a project."""
    import base64
    import json

    try:
        status, _body = _read_http(f"{host}/api/public/health", timeout)
    except Exception:
        return False, "unreachable"
    # Older servers have no health route. The credentials request still decides.
    if status not in (200, 404):
        return False, f"health check returned {status}"

    token = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode("ascii")
    try:
        status, body = _read_http(
            f"{host}/api/public/projects",
            timeout,
            {"Authorization": f"Basic {token}"},
        )
    except Exception:
        return False, "unreachable"
    if status != 200:
        return False, f"authentication failed ({status})"

    try:
        payload = json.loads(body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return True, ""
    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, list) and not data:
        return False, "no project for the configured keys"
    return True, ""


def check_langfuse_health() -> bool:
    """Check Langfuse once when the server starts.

    A failed check sets the active flag to false. Tracing, prompts, and score
    mirroring then stay unused, and the process logs a single inactive warning.
    """
    global _LANGFUSE_HEALTHY, _CLIENT, _CLIENT_INITIALIZED

    if not getattr(settings, "LANGFUSE_ENABLED", False):
        _LANGFUSE_HEALTHY = False
        return False

    public_key, secret_key, host = _credentials()
    if not public_key or not secret_key:
        _mark_langfuse_inactive("credentials are not set")
        return False

    ok, reason = _probe_langfuse(host, public_key, secret_key, _HEALTH_TIMEOUT_S)
    if not ok:
        _mark_langfuse_inactive(reason or "health check failed")
        return False

    _LANGFUSE_HEALTHY = True
    _CLIENT = None
    _CLIENT_INITIALIZED = False
    logger.info("Langfuse is active (%s)", host)
    return True


def is_observability_enabled() -> bool:
    """Return True if Langfuse is configured and the startup healthcheck has not failed."""
    if _LANGFUSE_HEALTHY is False:
        return False
    if not getattr(settings, "LANGFUSE_ENABLED", False):
        return False
    public_key, secret_key, _host = _credentials()
    return bool(public_key and secret_key)


def get_langfuse_client() -> Optional[Any]:
    """Get the singleton Langfuse client instance, or None if disabled/unreachable."""
    global _CLIENT, _CLIENT_INITIALIZED
    if _LANGFUSE_HEALTHY is False:
        return None
    if _CLIENT_INITIALIZED:
        return _CLIENT

    if not is_observability_enabled():
        _CLIENT = None
        _CLIENT_INITIALIZED = True
        return None

    try:
        from langfuse import Langfuse

        pub_key, sec_key, host = _credentials()
        release = getattr(settings, "LANGFUSE_RELEASE", "edrak-2.0.0")

        _CLIENT = Langfuse(
            public_key=pub_key,
            secret_key=sec_key,
            host=host,
            release=release,
        )
        logger.info("Langfuse observability client initialized for host: %s", host)
    except Exception as exc:
        _mark_langfuse_inactive(f"client setup failed ({type(exc).__name__})")
        return None

    _CLIENT_INITIALIZED = True
    return _CLIENT


def get_langfuse_callback_handler(
    *,
    session_id: Optional[str] = None,
    user_id: Optional[str] = None,
    tags: Optional[List[str]] = None,
    trace_name: Optional[str] = None,
) -> Optional[Any]:
    """Get a LangChain CallbackHandler for tracing LLM and LangGraph runs."""
    if not is_observability_enabled():
        return None

    client = get_langfuse_client()
    if client is None:
        return None

    try:
        from langfuse.langchain import CallbackHandler

        pub_key, _sec_key, _host = _credentials()
        handler = _HANDLERS.get(pub_key)
        if handler is None:
            handler = _HANDLERS.setdefault(pub_key, CallbackHandler(public_key=pub_key))
        return handler
    except Exception as exc:
        _mark_langfuse_inactive(f"client setup failed ({type(exc).__name__})")
        return None


@contextmanager
def agent_scope(agent: str) -> Iterator[None]:
    """Tag everything traced inside the block with ``agent:<name>``.

    Only agents that actually run get their tag on the trace. Tracing errors never reach the caller.
    """
    scope = None
    if get_langfuse_client() is not None:
        try:
            from langfuse import propagate_attributes

            scope = propagate_attributes(tags=[f"agent:{agent}"])
            scope.__enter__()
        except Exception as exc:
            logger.debug("Could not tag the trace for agent %s: %s", agent, exc)
            scope = None
    try:
        yield
    finally:
        if scope is not None:
            try:
                scope.__exit__(None, None, None)
            except Exception as exc:
                logger.debug("Could not close the trace tag for agent %s: %s", agent, exc)


def traced_agent(agent: str, node: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a graph node, sync or async, in :func:`agent_scope`."""
    if inspect.iscoroutinefunction(node):
        @functools.wraps(node)
        async def run_async(*args: Any, **kwargs: Any) -> Any:
            with agent_scope(agent):
                return await node(*args, **kwargs)

        return run_async

    @functools.wraps(node)
    def run(*args: Any, **kwargs: Any) -> Any:
        with agent_scope(agent):
            return node(*args, **kwargs)

    return run


def build_observability_config(
    trace_name: str,
    *,
    session_id: Optional[str] = None,
    user_id: Optional[str] = None,
    tags: Optional[List[str]] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Construct a LangChain/LangGraph config dict attaching callbacks and trace metadata."""
    if not is_observability_enabled():
        extra = {
            key: value
            for key, value in dict(metadata or {}).items()
            if not str(key).startswith("langfuse")
        }
        return {
            "callbacks": [],
            "metadata": extra,
            "tags": list(tags) if tags else [],
            "run_name": trace_name,
        }

    handler = get_langfuse_callback_handler(
        session_id=session_id,
        user_id=user_id,
        tags=tags,
        trace_name=trace_name,
    )
    callbacks = [handler] if handler is not None else []
    all_tags = list(tags) if tags else []

    meta: Dict[str, Any] = {
        "langfuse_trace_name": trace_name,
    }
    if session_id:
        meta["langfuse_session_id"] = str(session_id)
    if user_id:
        meta["langfuse_user_id"] = str(user_id)
    if all_tags:
        meta["langfuse_tags"] = all_tags
    if metadata:
        meta.update(metadata)

    return {
        "callbacks": callbacks,
        "metadata": meta,
        "tags": all_tags,
        "run_name": trace_name,
    }


def _safe_format(template: str, **kwargs: Any) -> str:
    """Format template substituting {{key}} or {key} with fallback to key name."""
    result = template
    # Replace mustache style {{var}}
    for k, v in kwargs.items():
        result = result.replace(f"{{{{{k}}}}}", str(v))
    # Replace python style {var} if left
    for k, v in kwargs.items():
        result = result.replace(f"{{{k}}}", str(v))
    return result


def get_versioned_prompt(
    prompt_name: str,
    fallback_template: str,
    *,
    label: Optional[str] = None,
    **kwargs: Any,
) -> str:
    """Older entry point to :func:`edrak.core.prompts.get_prompt`.

    Fills both ``{{key}}`` and ``{key}`` placeholders. The prompt comes from Langfuse when it
    has one (``label`` is ignored; ``LANGFUSE_PROMPT_LABEL`` decides), else from
    ``fallback_template``, and the generation that sends it is linked to that version.
    """
    from edrak.core.prompts import render_with

    return render_with(prompt_name, fallback_template, lambda template: _safe_format(template, **kwargs)).text


def flush_observability() -> None:
    """Flush any queued trace events to the Langfuse server."""
    client = get_langfuse_client()
    if client is not None:
        try:
            client.flush()
        except Exception as exc:
            logger.debug("Failed to flush Langfuse events: %s", exc)
