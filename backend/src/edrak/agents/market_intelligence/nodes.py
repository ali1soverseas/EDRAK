from __future__ import annotations

import contextvars
import json
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, Token
from datetime import datetime
from functools import wraps
from pathlib import Path
from typing import Any, Callable

from deepeval.tracing import observe, update_current_span
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field, ValidationError

from edrak.agents.market_intelligence.prompts import (
    analysis_prompt,
    conclude_prompt,
    task_planner_prompt,
    tool_arg_prompt,
    tool_catalog_lines,
)
from edrak.agents.market_intelligence.schemas import (
    AnalysisClaim,
    AnalysisReply,
    Conclusion,
    SearchQuery,
    TaskPlan,
)
from edrak.agents.market_intelligence.search_scope import (
    SearchScope,
    domains_in_text,
    market_label,
    markets_from_brief,
    query_spec,
    scope_from_brief,
    scope_from_mapping,
)
from edrak.agents.market_intelligence.source_tiers import (
    DEFAULT_SOURCE_TIERS,
    SourceTier,
    source_weight,
)
from edrak.agents.market_intelligence.state import (
    DEFAULT_FALLBACK,
    MAX_RETRIES,
    MAX_TOOL_FALLBACK,
    MAX_PLANNED_TASKS,
    MAX_TOTAL_TASKS,
    MAX_URL_CANDIDATES,
    MAX_URLS_PER_TASK,
    SEARCH_TOOLS,
    TASK_BATCH,
    TOOL_FALLBACK_CHAIN,
    URL_BEARING_TOOLS,
    MarketAgentState,
    _banner,
    _kv,
    _section,
)
from edrak.core.action_log import log_action
from edrak.core.config import settings
from edrak.core.llm import get_chat_model
from edrak.mcp.web_tools import (
    ALL_SCRAPER_TOOLS,
    TOOL_MAP,
    extract_urls_from_tool_result,
    scrape_url_content,
    tool_is_configured,
)

_TRACE_REQUEST_ID: ContextVar[str | None] = ContextVar("market_trace_request_id", default=None)
_TRACE_TASK_ID: ContextVar[str | None] = ContextVar("market_trace_task_id", default=None)
_TRACE_ATTEMPT: ContextVar[int | None] = ContextVar("market_trace_attempt", default=None)
_TRACE_RUN_ID: ContextVar[str | None] = ContextVar("market_trace_run_id", default=None)
_TRACE_PARENT_ID: ContextVar[str | None] = ContextVar("market_trace_parent_id", default=None)
_TRACE_RECORDS: dict[str, list[dict[str, Any]]] = {}
_TRACE_ACTIVE: dict[str, int] = {}
_TRACE_LOCK = threading.Lock()
# A span keeps this much of any one string. Full page text made the trace file
# grow with every span and every rewrite.
_TRACE_TEXT_LIMIT = 8000
# State keys that are working memory, not results. page_cache holds raw pages.
_TRACE_SKIP_KEYS = frozenset({"page_cache"})


def _jsonable(value: Any) -> Any:
    """Convert common application objects to JSON-safe values for a trace span.

    Long strings are cut to _TRACE_TEXT_LIMIT and the raw page cache is left out.
    """
    if value is None or isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, str):
        if len(value) <= _TRACE_TEXT_LIMIT:
            return value
        return value[:_TRACE_TEXT_LIMIT] + f"... [{len(value) - _TRACE_TEXT_LIMIT} chars cut]"
    if isinstance(value, dict):
        return {
            str(key): _jsonable(item)
            for key, item in value.items()
            if key not in _TRACE_SKIP_KEYS
        }
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    if hasattr(value, "model_dump"):
        try:
            return _jsonable(value.model_dump(mode="json"))
        except Exception:
            pass
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except Exception:
            pass
    return _jsonable(str(value))


def map_in_context(func: Callable[[Any], Any], items: list, max_workers: int) -> list:
    """`pool.map` that keeps this thread's context variables in every worker.

    A ThreadPoolExecutor thread starts with an empty context, so the trace IDs
    and the DeepEval parent span were lost and spans landed in "unscoped".
    Each item gets its own copy: one Context cannot be entered by two threads.
    """
    if len(items) <= 1 or max_workers <= 1:
        return [func(item) for item in items]
    with ThreadPoolExecutor(max_workers=min(max_workers, len(items))) as pool:
        futures = [
            pool.submit(contextvars.copy_context().run, func, item)
            for item in items
        ]
        return [future.result() for future in futures]


def _state_from_call(args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
    state = kwargs.get("state")
    if state is None and args:
        state = args[0]
    return state if isinstance(state, dict) else {}


def _run_id_from_call(args: tuple[Any, ...], kwargs: dict[str, Any]) -> str:
    state = _state_from_call(args, kwargs)
    return str(state.get("run_id") or _TRACE_RUN_ID.get() or "unscoped")


def _trace_path(run_id: str) -> Path:
    request_id = _TRACE_REQUEST_ID.get() or run_id
    safe_request_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", request_id).strip("._") or "unscoped"
    return (
        Path("artifacts")
        / "runs"
        / safe_request_id
        / "market_intelligence_tracing.json"
    )


def bind_trace_context(
    request_id: str,
    task_id: str,
    attempt: int,
) -> tuple[Token[str | None], Token[str | None], Token[int | None]]:
    return (
        _TRACE_REQUEST_ID.set(request_id),
        _TRACE_TASK_ID.set(task_id),
        _TRACE_ATTEMPT.set(attempt),
    )


def reset_trace_context(
    tokens: tuple[Token[str | None], Token[str | None], Token[int | None]],
) -> None:
    request_token, task_token, attempt_token = tokens
    _TRACE_REQUEST_ID.reset(request_token)
    _TRACE_TASK_ID.reset(task_token)
    _TRACE_ATTEMPT.reset(attempt_token)


def _persist_spans(run_id: str) -> None:
    """Write the run's spans. Called under _TRACE_LOCK."""
    path = _trace_path(run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    payload = json.dumps(_TRACE_RECORDS.get(run_id, []), ensure_ascii=False, indent=2, default=str)
    temp_path.write_text(payload, encoding="utf-8")
    temp_path.replace(path)


def begin_trace(run_id: str) -> None:
    """Mark one market task as running under this request."""
    with _TRACE_LOCK:
        _TRACE_ACTIVE[run_id] = _TRACE_ACTIVE.get(run_id, 0) + 1


def end_trace(run_id: str) -> None:
    """Write the run's spans, and free them once no task of the request is running.

    Spans were kept in memory for the life of the process before, page text included.
    """
    with _TRACE_LOCK:
        if run_id in _TRACE_RECORDS:
            _persist_spans(run_id)
        remaining = _TRACE_ACTIVE.get(run_id, 1) - 1
        if remaining > 0:
            _TRACE_ACTIVE[run_id] = remaining
        else:
            _TRACE_ACTIVE.pop(run_id, None)
            _TRACE_RECORDS.pop(run_id, None)


def json_trace(
    name: str,
    *,
    span_type: str = "node",
    input_builder: Callable[[tuple[Any, ...], dict[str, Any]], Any] | None = None,
    reset_run: bool = False,
):
    """Record one span in a per-run JSON array while the outer @observe records it in DeepEval."""
    def decorate(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            run_id = _run_id_from_call(args, kwargs)
            if reset_run and run_id != "unscoped":
                # Drop only this task's earlier spans. Another market task of the
                # same request may be writing to the same file.
                task_id = _TRACE_TASK_ID.get()
                with _TRACE_LOCK:
                    _TRACE_RECORDS[run_id] = [
                        item for item in _TRACE_RECORDS.get(run_id, [])
                        if item.get("task_id") != task_id
                    ]

            span_id = uuid.uuid4().hex
            parent_id = _TRACE_PARENT_ID.get()
            run_token = _TRACE_RUN_ID.set(run_id)
            parent_token = _TRACE_PARENT_ID.set(span_id)
            started_at = datetime.now().astimezone().isoformat()
            started_clock = time.perf_counter()
            try:
                span_input = (
                    input_builder(args, kwargs)
                    if input_builder is not None
                    else {"args": args, "kwargs": kwargs}
                )
            except Exception as exc:
                span_input = {"input_capture_error": type(exc).__name__}
            record = {
                "span_id": span_id,
                "parent_span_id": parent_id,
                "name": name,
                "type": span_type,
                "request_id": _TRACE_REQUEST_ID.get() or run_id,
                "task_id": _TRACE_TASK_ID.get(),
                "attempt": _TRACE_ATTEMPT.get(),
                "run_id": run_id,
                "started_at": started_at,
                "ended_at": None,
                "duration_ms": None,
                "status": "running",
                "input": _jsonable(span_input),
                "output": None,
                "error": None,
            }
            with _TRACE_LOCK:
                _TRACE_RECORDS.setdefault(run_id, []).append(record)

            try:
                update_current_span(
                    input=_jsonable(span_input),
                    metadata={
                        "worker": "market_intelligence",
                        "json_span_id": span_id,
                        "json_trace_file": str(_trace_path(run_id)),
                        "run_id": run_id,
                    },
                )
            except Exception:
                # JSON export remains available even if DeepEval metadata updates fail.
                pass

            try:
                result = func(*args, **kwargs)
                output = _jsonable(result)
                record["output"] = output
                record["status"] = "completed"
                return result
            except Exception as exc:
                record["status"] = "failed"
                record["error"] = {"type": type(exc).__name__, "message": str(exc)}
                record["output"] = record["error"]
                try:
                    update_current_span(output=record["output"])
                except Exception:
                    pass
                raise
            finally:
                record["ended_at"] = datetime.now().astimezone().isoformat()
                record["duration_ms"] = round((time.perf_counter() - started_clock) * 1000, 2)
                try:
                    update_current_span(
                        output=record["output"],
                        metadata={
                            "worker": "market_intelligence",
                            "json_span_id": span_id,
                            "json_trace_file": str(_trace_path(run_id)),
                            "duration_ms": record["duration_ms"],
                            "status": record["status"],
                        },
                    )
                except Exception:
                    pass
                # Write when a graph node ends, not on every tool and model span.
                # Rewriting the whole file per span made the run slower as it grew.
                if parent_id is None:
                    with _TRACE_LOCK:
                        _persist_spans(run_id)
                _TRACE_PARENT_ID.reset(parent_token)
                _TRACE_RUN_ID.reset(run_token)
        return wrapper
    return decorate


def _planner_trace_input(args, kwargs):
    state = _state_from_call(args, kwargs)
    return {
        "run_id": state.get("run_id"),
        "goal": state.get("goal"),
        "business_context": state.get("business_context"),
    }


def _executor_trace_input(args, kwargs):
    state = _state_from_call(args, kwargs)
    tasks = state.get("task_list") or []
    index = state.get("current_task_idx", 0)
    current = tasks[index] if isinstance(index, int) and 0 <= index < len(tasks) else None
    return {
        "run_id": state.get("run_id"),
        "goal": state.get("goal"),
        "business_context": state.get("business_context"),
        "current_task_idx": index,
        "current_task": current,
        "existing_findings_count": len(state.get("market_findings") or []),
        "existing_gap_count": len(state.get("market_gaps") or []),
    }


def _gap_fill_trace_input(args, kwargs):
    state = _state_from_call(args, kwargs)
    return {
        "run_id": state.get("run_id"),
        "skipped_tasks": [task for task in (state.get("task_list") or []) if task.get("status") == "skipped"],
        "gap_count_before_retry": len(state.get("market_gaps") or []),
    }


def _output_trace_input(args, kwargs):
    state = _state_from_call(args, kwargs)
    return {
        "run_id": state.get("run_id"),
        "goal": state.get("goal"),
        "task_count": len(state.get("task_list") or []),
        "finding_count": len(state.get("market_findings") or []),
        "gap_count": len(state.get("market_gaps") or []),
    }


def _structured_call_trace_input(args, kwargs):
    schema = args[0] if args else kwargs.get("schema")
    prompt = args[1] if len(args) > 1 else kwargs.get("prompt", "")
    return {
        "schema": getattr(schema, "__name__", str(schema)),
        "method": kwargs.get("method", "function_calling"),
        "retries": kwargs.get("retries", 1),
        "prompt": prompt,
    }


def _search_tool_trace_input(args, kwargs):
    tool_obj = args[0] if args else kwargs.get("tool_obj")
    tool_args = args[1] if len(args) > 1 else kwargs.get("tool_args", {})
    return {
        "tool_name": getattr(tool_obj, "name", type(tool_obj).__name__),
        "arguments": tool_args,
    }


def _scrape_tool_trace_input(args, kwargs):
    url = args[0] if args else kwargs.get("url")
    return {"tool_name": "scrape_url_content", "url": url}



@observe(type="tool", name="market_intelligence.scrape_url_content")
@json_trace("scrape_url_content", span_type="tool", input_builder=_scrape_tool_trace_input)
def invoke_scrape_tool(url: str) -> str:
    """Trace one URL scraping call. The span keeps the first _TRACE_TEXT_LIMIT characters."""
    return scrape_url_content(url)


def log_block(agent: str, title: str, body: str) -> None:
    """Write a titled multi-line record using the shared one-line logger."""
    text = body if isinstance(body, str) else str(body)
    log_action(agent, title)
    for line in text.strip().splitlines() or [text]:
        log_action(agent, line)


@observe(type="llm", name="market_intelligence.call_structured")
@json_trace("call_structured", span_type="llm", input_builder=_structured_call_trace_input)
def call_structured(schema, prompt: str, *, method: str = "function_calling", retries: int = 1):
    """Ask for a validated `schema` instance, or None.

    `method` defaults to tool calling, which is what constrains output against
    Ollama Cloud. A prompt that reads as a prose question can still be answered
    without a tool call, so a caller whose prompt already states the schema uses
    json_mode instead: that parses rather than enforces, and a reply that is
    not JSON fails rather than slipping through.

    Retries, which replaces the retry loop the free-text helper used to own.
    A schema call returns None rather than raising, so a caller cannot tell a
    parse failure from an empty answer without this.
    """
    last_error = "the model did not respond"
    for attempt in range(max(retries, 1)):
        try:
            return get_chat_model(
                agent="market",
                temperature=0,
                timeout_seconds=settings.MARKET_LLM_TIMEOUT_S,
            ).with_structured_output(
                schema, method=method
            ).invoke(prompt)
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            log_action("market_intelligence", f"structured call failed: {last_error}")
            if attempt < retries - 1:
                time.sleep(2**attempt)
    return None


_STOPWORDS = {
    "about", "after", "also", "analyze", "analyse", "and", "are", "assess", "barriers",
    "based", "compare", "conditions", "current", "evaluate", "examine", "find", "for",
    "foreign", "from", "identify", "impact", "into", "market", "research", "should",
    "software", "that", "their", "this", "with",
}
_REGULATION_MARKERS = ("regulat", "licens", "law", "residen", "compliance")
_NEWS_MARKERS = ("breaking news", "announcement", "this week", "adoption news")
_QUERY_NOISE = ("cpiaucsl", "fedfunds", "panw", "crwd", "ny.gdp", "series_ids", "tickers")


def content_terms(text: str) -> list[str]:
    found: list[str] = []
    for word in re.findall(r"[A-Za-z][A-Za-z0-9-]{3,}", text.lower()):
        if word in _STOPWORDS or word in found:
            continue
        found.append(word)
    for word in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        if word not in found:
            found.append(word)
    return found[:12]


def route_tool(description: str, hint: str) -> str:
    """Laws go to Tavily. News tasks may use NewsAPI. Everything else starts on Serper."""
    lowered = description.lower()
    if any(marker in lowered for marker in _REGULATION_MARKERS):
        return "tool_web_search"
    if any(marker in lowered for marker in _NEWS_MARKERS) and hint == "tool_newsapi":
        return "tool_newsapi"
    if hint in ("tool_serper", "tool_web_search"):
        return hint
    if hint in SEARCH_TOOLS:
        return "tool_serper"
    return "tool_serper"


def keyword_queries(task: str, goal: str, attempt: int) -> list[str]:
    terms = content_terms(task)
    extras = [term for term in content_terms(goal) if term not in terms][:3]
    pools = [
        terms[:6] + extras[:2],
        terms[2:8] + extras[:2],
        extras[:3] + terms[:4],
    ]
    words = [word for word in pools[attempt % len(pools)] if word]
    if not words:
        words = content_terms(goal)[:6] or ["market", "trends"]
    return [" ".join(words[:8])]


def _keyword_query(query: str, task: str) -> bool:
    text = query.strip()
    lowered = text.lower()
    if not text or lowered.startswith("research:"):
        return False
    if any(noise in lowered for noise in _QUERY_NOISE):
        return False
    if len(text.split()) > 12:
        return False
    if lowered in task.lower() and len(text.split()) > 8:
        return False
    return True


def _place_tokens(scope: SearchScope) -> list[str]:
    tokens: list[str] = []
    if scope.place:
        tokens.append(scope.place.lower())
        tokens.extend(part for part in scope.place.lower().split() if len(part) >= 2)
    if scope.gl:
        tokens.append(scope.gl.lower())
    if scope.gl == "us":
        tokens.extend(["united states", "u.s.", "usa", "us"])
    seen: set[str] = set()
    ordered: list[str] = []
    for token in tokens:
        if token not in seen:
            seen.add(token)
            ordered.append(token)
    return sorted(ordered, key=len, reverse=True)


def _strip_place_from_query(text: str, task: str, scope: SearchScope) -> str:
    """Region is in gl. Keep it in q only when the task itself is about that place."""
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return cleaned
    task_l = task.lower()
    lowered = cleaned.lower()
    prefixes = list(_place_tokens(scope))
    for extra in ("united states", "u.s.", "usa", "us"):
        if extra not in prefixes:
            prefixes.append(extra)
    prefixes.sort(key=len, reverse=True)
    for token in prefixes:
        if len(token) < 2 or token in task_l:
            continue
        if lowered.startswith(token + " "):
            cleaned = cleaned[len(token):].strip(" ,:-")
            lowered = cleaned.lower()
    return cleaned or text.strip()


def _query_fields(item) -> tuple[str, str, list | None]:
    if isinstance(item, str):
        return item.strip(), "", None
    if isinstance(item, dict):
        text = str(item.get("q") or item.get("query") or "").strip()
        language = str(item.get("language") or "").strip()
        domains = item.get("include_domains")
        return text, language, domains if isinstance(domains, list) else None
    return "", "", None


def _specs_from_queries(
    raw_queries,
    task: str,
    scope: SearchScope,
    seen: set[str],
) -> list[dict]:
    specs: list[dict] = []
    if not isinstance(raw_queries, list):
        return specs
    for item in raw_queries:
        text, language, domains = _query_fields(item)
        text = _strip_place_from_query(text, task, scope)
        if not _keyword_query(text, task) or text.lower() in seen:
            continue
        specs.append(query_spec(text, scope, language, domains))
    return specs


class QueryArgs(BaseModel):
    """The query list tool_arg_prompt asks for."""

    queries: list[SearchQuery] = Field(default_factory=list)


def search_arguments(
    reply: QueryArgs | None,
    task: str,
    goal: str,
    attempt: int,
    seen: set[str],
    context: str = "",
    scope: SearchScope | None = None,
) -> dict:
    """Keep short keyword queries and stamp the brief's region, language, and recency."""
    scope = scope or scope_from_brief(goal, context)
    raw_queries = [item.model_dump() for item in reply.queries] if reply else None
    specs = _specs_from_queries(raw_queries, task, scope, seen)
    if not specs:
        fallback = [query for query in keyword_queries(task, goal, attempt) if query.lower() not in seen]
        if not fallback:
            fallback = keyword_queries(task, goal, attempt + 3)
        specs = [
            query_spec(_strip_place_from_query(query, task, scope), scope, "en")
            for query in fallback
        ]
    for spec in specs:
        seen.add(spec["q"].lower())
    limit = 4 if scope.needs_local_queries else 3
    return {"queries": specs[:limit]}


def _local_reject(text: str) -> str:
    """A reason to skip the model when the payload is empty or only an error."""
    body = (text or "").strip()
    if len(body) < 80:
        return "too short"
    lowered = body.lower()
    has_link = "http://" in lowered or "https://" in lowered
    if "not enough credits" in lowered and not has_link:
        return "not enough credits"
    if not has_link and re.search(r"\b(status\s+\d{3}|failed to retrieve page)\b", lowered):
        return "http error"
    if len(body) < 500 and re.search(r"\b(0 hits|no results|empty result)\b", lowered):
        return "empty result"
    return ""


def relevant_excerpt(text: str, task: str, goal: str, limit: int = 1200) -> str:
    """Keep the page region that matches the task, not the navigation header."""
    terms = content_terms(f"{task} {goal}")
    lines = [line.strip() for line in text.splitlines() if len(line.strip()) >= 40]
    if not lines:
        compact = re.sub(r"\s+", " ", text).strip()
        return compact[:limit]
    best_at = 0
    best_score = -1
    window = 6
    for index in range(len(lines)):
        chunk = " ".join(lines[index:index + window]).lower()
        score = sum(chunk.count(term) for term in terms)
        if score > best_score:
            best_at = index
            best_score = score
    return "\n".join(lines[best_at:best_at + window])[:limit]


def _scope_match(blob: str, scope: SearchScope) -> float:
    if not scope.place and not scope.gl:
        return 0.0
    if scope.place and scope.place.lower() in blob:
        return 1.0
    words = re.findall(r"[a-z]{4,}", scope.place.lower())
    if words and any(word in blob for word in words):
        return 1.0
    if scope.gl and re.search(rf"(?<![a-z]){re.escape(scope.gl)}(?![a-z])", blob):
        return 0.5
    return 0.0


def _result_score(node: dict) -> float:
    score = node.get("score")
    if isinstance(score, (int, float)):
        return float(score)
    position = node.get("position")
    if isinstance(position, int) and position > 0:
        return max(0.05, 1 - (position - 1) * 0.08)
    return 0.0


def _scored_hits(
    raw: str,
    task: str,
    goal: str,
    scope: SearchScope | None = None,
    tiers: tuple[SourceTier, ...] = DEFAULT_SOURCE_TIERS,
    vendor_domains: tuple[str, ...] = (),
) -> list[dict]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    scope = scope or scope_from_brief(goal)
    terms = content_terms(task) or content_terms(f"{task} {goal}")
    best: dict[str, dict] = {}

    def walk(node) -> None:
        if isinstance(node, dict):
            url = node.get("link") or node.get("url") or node.get("story_url")
            title = str(node.get("title") or "")
            snippet = str(node.get("snippet") or node.get("description") or node.get("content") or "")
            blob = f"{title} {snippet} {url}".lower()
            if isinstance(url, str) and url.startswith("http"):
                hits = sum(1 for term in terms if term in blob)
                keyword = hits / max(len(terms), 1)
                total = (
                    _result_score(node)
                    + keyword
                    + _scope_match(blob, scope)
                    + source_weight(url, tiers, vendor_domains)
                )
                previous = best.get(url)
                if previous is None or total > previous["score"]:
                    best[url] = {
                        "url": url,
                        "title": title,
                        "snippet": snippet,
                        "score": total,
                    }
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(data)
    return sorted(best.values(), key=lambda item: item["score"], reverse=True)


def ranked_urls(
    raw: str,
    task: str,
    goal: str,
    scope: SearchScope | None = None,
    tiers: tuple[SourceTier, ...] = DEFAULT_SOURCE_TIERS,
    vendor_domains: tuple[str, ...] = (),
) -> list[str]:
    """Rank links by search score, keyword match, scope match, and source tier."""
    return [
        item["url"]
        for item in _scored_hits(raw, task, goal, scope, tiers, vendor_domains)
    ]


def search_hit_preview(
    raw: str,
    task: str,
    goal: str,
    scope: SearchScope | None = None,
    limit: int = 8,
) -> str:
    """Compact ranked titles and snippets for the usefulness check."""
    return _preview_from_hits(_scored_hits(raw, task, goal, scope), limit)


def _preview_from_hits(hits: list[dict], limit: int = 8) -> str:
    lines: list[str] = []
    for item in hits[:limit]:
        title = (item.get("title") or "").strip() or item["url"]
        snippet = re.sub(r"\s+", " ", item.get("snippet") or "").strip()[:240]
        lines.append(f"- {title}: {snippet}" if snippet else f"- {title}")
    return "\n".join(lines)


def claims_from_analysis(
    reply: AnalysisReply | AnalysisClaim | None, source_text: str
) -> list[AnalysisClaim]:
    """The reply's claims that the source actually supports.

    The caller binds to AnalysisReply first and falls back to a bare
    AnalysisClaim, so either type can arrive here.
    """
    items = list(reply.claims) if isinstance(reply, AnalysisReply) and reply.claims else []
    if not items and isinstance(reply, AnalysisClaim):
        items = [reply]
    supported: list[AnalysisClaim] = []
    for item in items[:3]:
        if claim_is_supported(item.claim.strip(), item.quote.strip(), source_text):
            supported.append(item)
    return supported


def _normalized(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().lower()


_PRICE_RE = re.compile(r"\$\s*(\d+(?:\.\d+)?)")
_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_YEAR_RE = re.compile(r"\b(20\d{2})\b")
_GENERIC_TERMS = {
    "demand", "estimate", "estimates", "forecast", "forecasts", "global",
    "growth", "industry", "market", "markets", "overall", "sector", "size",
    "total",
}
_PER_MARKET = (
    "size", "growth", "cagr", "tam", "regulat", "residen", "licens",
    "forecast", "momentum", "demand", "spend",
)
_NAMED_RETRY = (
    "adopt", "competitor", "rival", "technolog", "announc",
)
_FORECAST_WORDS = ("forecast", "forecasts", "projection", "projected", "cagr")
_STAGE_WORDS = ("announced", "preview", "available", "deployed", "launched")
_STAGE_TASKS = ("adopt", "customer", "announc")
_LINK_MARKERS = ("adopt", "technolog", "customer", "deployment")
_CANNOT_LINK = "A link between market size and adoption or technology cannot be made."
_CANNOT_COMPARE = "The named markets cannot be compared."
_CANNOT_RE = re.compile(r"\bcan ?not be (?:compared|made)\b|\bcan't be (?:compared|made)\b", re.I)
_CLOSE_KINDS = ("comparison", "momentum", "implication")
_CLOSE_LIMITS = {"momentum": "projection", "implication": "analysis"}


def _normalise_numbers(text: str) -> str:
    lowered = (text or "").lower().replace(",", "")
    lowered = re.sub(r"(\d)\s+(\d{3})\b", r"\1\2", lowered)
    lowered = re.sub(
        r"(\d+(?:\.\d+)?)\s*k\b",
        lambda match: str(int(float(match.group(1)) * 1000)),
        lowered,
    )
    lowered = re.sub(
        r"(\d+(?:\.\d+)?)\s*m\b",
        lambda match: str(int(float(match.group(1)) * 1_000_000)),
        lowered,
    )
    return lowered


def _quantity_token(match: str) -> str:
    return match.rstrip("0").rstrip(".") if "." in match else match


def _hard_quantities(text: str) -> set[str]:
    """Prices, percents, and years. A claim may not introduce one the quote lacks."""
    lowered = _normalise_numbers(text)
    found: set[str] = set()
    for match in _PRICE_RE.findall(lowered):
        found.add("$" + _quantity_token(match))
    for match in _PERCENT_RE.findall(lowered):
        found.add(_quantity_token(match) + "%")
    for match in _YEAR_RE.findall(lowered):
        found.add(match)
    return found


def _percent_values(text: str) -> set[str]:
    lowered = _normalise_numbers(text)
    return {_quantity_token(match) for match in _PERCENT_RE.findall(lowered)}


def claim_is_supported(claim: str, quote: str, source: str) -> bool:
    """The quote is copied from the source, and the claim says only what it says.

    Every content word in the claim appears in the quote. Every price, percent,
    and year in the claim appears in the quote. A quote that states two percents
    is not reduced to one of them.
    """
    statement = (claim or "").strip()
    if len(statement) < 40 or statement.lower().startswith("data retrieved for"):
        return False
    copied = _normalized(quote)
    if len(copied) < 40 or copied not in _normalized(source):
        return False
    terms = content_terms(statement)
    quote_l = quote.lower()
    if not terms or not all(term in quote_l for term in terms):
        return False
    if not _hard_quantities(statement) <= _hard_quantities(quote):
        return False
    quote_percents = _percent_values(quote)
    if len(quote_percents) >= 2 and not quote_percents <= _percent_values(statement):
        return False
    if _PRICE_RE.search(_normalise_numbers(statement)) or _PERCENT_RE.search(_normalise_numbers(statement)):
        quote_years = set(_YEAR_RE.findall(_normalise_numbers(quote)))
        claim_years = set(_YEAR_RE.findall(_normalise_numbers(statement)))
        if not quote_years <= claim_years:
            return False
        if any(word in quote_l and word not in statement.lower() for word in _FORECAST_WORDS):
            return False
    return True


def stand_in_limitation(task: str, claim: str, quote: str) -> str:
    """Keep a wider-market figure, and name the subject the page does not measure."""
    quote_l = (quote or "").lower()
    claim_l = (claim or "").lower()
    missing = [
        term for term in content_terms(task)
        if term not in _GENERIC_TERMS and term not in quote_l
    ]
    if not missing or any(term in claim_l for term in missing):
        return ""
    listed = ", ".join(missing[:4])
    return f"Source measures the broader market named in the quote, not: {listed}."


def adoption_stage_gap(task: str, quote: str) -> str:
    """A customer or adoption page that never says how far use has gone."""
    lowered = (task or "").lower()
    if not any(marker in lowered for marker in _STAGE_TASKS):
        return ""
    quote_l = (quote or "").lower()
    if any(word in quote_l for word in _STAGE_WORDS):
        return ""
    return "Source does not say whether this is an announcement or actual use."


def claim_confidence(claim: str, quote: str) -> float:
    """Score specificity. A bare page scrape does not get a high score."""
    score = 0.4
    if any(char.isdigit() for char in claim):
        score += 0.25
    if len(quote) >= 100:
        score += 0.1
    names = re.findall(r"\b[A-Z][A-Za-z]{2,}\b", claim)
    if any(name.lower() in quote.lower() for name in names):
        score += 0.15
    if not any(char.isdigit() for char in claim) and not names:
        score = min(score, 0.5)
    return round(min(score, 0.9), 2)


def tasks_from_plan_reply(plan: TaskPlan | None) -> list[dict]:
    """The task list from a validated plan, or empty when the reply did not fit.

    The reply is bound to TaskPlan by the caller, so this only flattens it.
    The hand-walked fallbacks it used to have — a bare array of strings, a dict
    keyed by task, goal or tool — are gone; those shapes no longer reach here
    because the schema rejects them first.
    """
    if plan is None:
        return []
    return [
        {
            "description": task.description,
            "tool_hint": task.tool_hint,
            "queries": [item.model_dump() for item in task.queries if item.q or item.query],
        }
        for task in plan.tasks
    ]


@observe(type="tool", name="market_intelligence.search_tool")
@json_trace("search_tool", span_type="tool", input_builder=_search_tool_trace_input)
def invoke_search_tool(tool_obj, tool_args: dict) -> str:
    """MCP search tools take List[str]. Send each query object as a JSON string.

    The scraper decodes a string that starts with '{' so gl, hl, and recency
    reach the search engine. A plain keyword string is left as-is.
    """
    encoded: list[str] = []
    for item in tool_args.get("queries") or []:
        if isinstance(item, dict):
            text = str(item.get("q") or item.get("query") or "").strip()
            if text:
                encoded.append(json.dumps({**item, "q": text}, ensure_ascii=False))
        else:
            text = str(item).strip()
            if text:
                encoded.append(text)
    result = tool_obj.invoke({"queries": encoded})
    return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)


def _is_per_market(description: str) -> bool:
    lowered = (description or "").lower()
    return any(marker in lowered for marker in _PER_MARKET)


def _retarget_queries(queries, description: str, scope: SearchScope) -> list[dict]:
    retargeted: list[dict] = []
    seen: set[str] = set()
    if not isinstance(queries, list):
        return retargeted
    for item in queries:
        text, language, domains = _query_fields(item)
        if not text:
            continue
        spec = query_spec(
            _strip_place_from_query(text, description, scope),
            scope,
            language,
            domains,
        )
        key = spec["q"].lower()
        if spec["q"] and key not in seen:
            seen.add(key)
            retargeted.append(spec)
    return retargeted


def assign_market_scopes(tasks: list[dict], markets: list[SearchScope]) -> list[dict]:
    """Search each named market. Size, growth, and regulation tasks are duplicated."""
    if not markets:
        return tasks
    if len(markets) == 1:
        scope = markets[0]
        stamped: list[dict] = []
        for task in tasks:
            copy = dict(task)
            description = copy["description"]
            label = market_label(scope)
            if scope.place and label.lower() not in description.lower():
                description = f"{description} ({label})"
                copy["description"] = description
            copy["search"] = scope.as_dict()
            copy["queries"] = _retarget_queries(copy.get("queries") or [], description, scope)
            stamped.append(copy)
        return stamped

    # A task that is not split per market covers all of them, so it gets no
    # region. It used to keep the planner's scope, which was whichever market
    # scope_from_brief matched first.
    unscoped = SearchScope(recency=markets[0].recency)
    expanded: list[dict] = []
    number = 1
    for task in tasks:
        if not _is_per_market(task["description"]):
            copy = dict(task)
            copy["id"] = number
            copy["search"] = {**unscoped.as_dict(), "all_markets": True}
            copy["queries"] = _retarget_queries(task.get("queries") or [], task["description"], unscoped)
            expanded.append(copy)
            number += 1
            continue
        for market in markets:
            copy = dict(task)
            label = market_label(market)
            description = task["description"]
            if label.lower() not in description.lower():
                description = f"{description} ({label})"
            copy["id"] = number
            copy["description"] = description
            copy["search"] = market.as_dict()
            copy["queries"] = _retarget_queries(task.get("queries") or [], description, market)
            expanded.append(copy)
            number += 1
    return expanded


def task_scope(task: dict, goal: str, context: str) -> SearchScope:
    """The scope stored on the task, else the brief's.

    A task marked all_markets keeps its empty region rather than falling back
    to the brief, which would pick one of the named markets.
    """
    search = task.get("search")
    if isinstance(search, dict) and search.get("all_markets"):
        return SearchScope(recency=str(search.get("recency") or ""))
    return scope_from_mapping(search) or scope_from_brief(goal, context)


def _named_retry_queries(description: str, search: dict | None) -> list[dict]:
    """One recency=month query built from the names and content words already in the task."""
    base = scope_from_mapping(search) or SearchScope(recency="month")
    scope = SearchScope(
        gl=base.gl,
        language=base.language,
        hl=base.hl,
        local_name=base.local_name,
        place=base.place,
        recency="month",
        tavily_country=base.tavily_country,
    )
    names: list[str] = []
    for name in re.findall(r"\b[A-Z][A-Za-z0-9]{2,}\b", description or ""):
        if name not in names:
            names.append(name)
    words = list(names[:4])
    lowered = {word.lower() for word in words}
    for term in content_terms(description):
        if term not in lowered:
            words.append(term)
            lowered.add(term)
        if len(words) >= 8:
            break
    text = " ".join(words).strip()
    if not text:
        return []
    return [query_spec(text, scope, "en")]


@observe(type="agent", name="market_intelligence.task_planner")
@json_trace("task_planner", input_builder=_planner_trace_input, reset_run=True)
def task_planner(state: MarketAgentState) -> dict:
    _banner("NODE: TASK PLANNER")
    goal = state["goal"]
    context = state["business_context"]
    log_block("market_intelligence", "GOAL", goal)
    log_block("market_intelligence", "BUSINESS CONTEXT", context)

    scope = scope_from_brief(goal, context)
    search_tools = [tool for tool in ALL_SCRAPER_TOOLS if tool.name in SEARCH_TOOLS]
    prompt = task_planner_prompt(goal, context, tool_catalog_lines(search_tools), scope.note())
    print(f"  Scope: {scope.note()}")

    print("\n  Calling LLM to generate research task list...")
    raw_tasks = tasks_from_plan_reply(call_structured(TaskPlan, prompt, method="json_mode"))
    if len(raw_tasks) < 4:
        print(f"  Planner reply had {len(raw_tasks)} task(s). Asking again for 4 to 7.")
        retried = tasks_from_plan_reply(
            call_structured(
                TaskPlan,
                prompt
                + "\nThe previous reply was not a list of 4 to 7 tasks. "
                "Return only the JSON object.",
                method="json_mode",
            )
        )
        if len(retried) > len(raw_tasks):
            raw_tasks = retried
    if len(raw_tasks) > MAX_PLANNED_TASKS:
        print(f"  Planner reply had {len(raw_tasks)} tasks. Keeping the first {MAX_PLANNED_TASKS}.")
        raw_tasks = raw_tasks[:MAX_PLANNED_TASKS]

    task_list = []
    for i, item in enumerate(raw_tasks):
        description = item["description"].strip()
        tool_hint = route_tool(description, item["tool_hint"])
        queries = _specs_from_queries(item.get("queries") or [], description, scope, set())
        task_list.append({
            "id": i + 1,
            "description": description,
            "tool_hint": tool_hint,
            "status": "pending",
            "search": scope.as_dict(),
            "queries": queries,
        })

    if not task_list:
        task_list = [
            {
                "id": 1,
                "description": f"Research: {goal[:120]}",
                "tool_hint": "tool_serper",
                "status": "pending",
                "search": scope.as_dict(),
                "queries": [],
            },
        ]

    markets = markets_from_brief(goal, context)
    task_list = assign_market_scopes(task_list, markets)
    if markets:
        print(f"  Markets: {', '.join(market_label(item) for item in markets)}")
    if len(task_list) > MAX_TOTAL_TASKS:
        # Tasks arrive most important first, so the tail is what gets dropped.
        print(f"  {len(task_list)} tasks after per-market copies. Keeping the first {MAX_TOTAL_TASKS}.")
        task_list = task_list[:MAX_TOTAL_TASKS]

    _section("RESEARCH TO-DO LIST")
    for task in task_list:
        print(f"  [{task['id']}] {task['description']}")
        print(f"       Tool hint: {task['tool_hint']}")
        if task.get("queries"):
            print(f"       Queries  : {len(task['queries'])}")
        log_action("market_intelligence", f"planned task {task['id']}: {task['description']} ({task['tool_hint']})")

    return {
        "task_list": task_list,
        "current_task_idx": 0,
        "market_findings": [],
    }


class _PageStore:
    """Raw page text for this run. A URL is downloaded once and reused."""

    def __init__(self, store: dict[str, str]) -> None:
        self.store = store
        self._lock = threading.Lock()
        self._gates: dict[str, threading.Lock] = {}

    def text(self, url: str) -> str:
        with self._lock:
            cached = self.store.get(url)
            if cached is not None:
                return cached
            gate = self._gates.setdefault(url, threading.Lock())
        with gate:
            with self._lock:
                cached = self.store.get(url)
                if cached is not None:
                    return cached
            downloaded = _download_page(url)
            with self._lock:
                self.store[url] = downloaded
            return downloaded


def _download_page(url: str) -> str:
    """The page body, or an empty string when the fetch fails.

    scrape_url_content already retries a dropped connection, so this calls it once.
    Lines that read as instructions to the model are removed. The page is dropped
    whole only when those lines are a real share of it: two stray matches in a
    long page used to throw away the entire page.
    """
    try:
        text = invoke_scrape_tool(url)
    except Exception as exc:
        print(f"    FAILED: {type(exc).__name__}: {exc}")
        return ""
    if not isinstance(text, str) or not text:
        return ""
    from edrak.guardrails.content import sanitize

    clean, removed = sanitize(text)
    lines = clean.count("\n") + 1
    if removed >= 2 and removed * 20 >= lines:
        print(f"    -> dropped: {removed} of {lines} lines read as instructions")
        return ""
    return clean


def _load_pages(urls: list[str], pages: _PageStore) -> list[str]:
    """Page text in the same order as `urls`. Different pages are fetched together."""
    return map_in_context(pages.text, urls, len(urls))


def _usable_tools(primary: str) -> list[str]:
    """The primary tool and its fallbacks, without tools whose API key is missing.

    A test double stands in for a real tool and is always kept.
    """
    fallback_pool = TOOL_FALLBACK_CHAIN.get(primary, DEFAULT_FALLBACK)
    names = [primary] + [name for name in fallback_pool if name != primary]
    usable: list[str] = []
    for name in names:
        tool_obj = TOOL_MAP.get(name)
        if tool_obj is None:
            continue
        if isinstance(tool_obj, BaseTool) and not tool_is_configured(name):
            print(f"  {name} has no API key -- not used")
            continue
        usable.append(name)
    return usable[:MAX_TOOL_FALLBACK]


def _search_once(tool_name: str, tool_obj, tool_args: dict) -> str | None:
    """The tool's reply, or None when the tool could not be reached."""
    import requests as _requests

    for conn_attempt in range(MAX_RETRIES):
        try:
            return invoke_search_tool(tool_obj, tool_args)
        except (_requests.ConnectionError, _requests.Timeout, ConnectionError) as exc:
            if conn_attempt < MAX_RETRIES - 1:
                wait = 2 ** conn_attempt
                print(f"    [CONN ERROR] {exc}. Retry in {wait}s... ({conn_attempt + 1}/{MAX_RETRIES})")
                time.sleep(wait)
        except Exception as exc:
            print(f"    [TOOL ERROR] {tool_name}: {exc}")
            return None
    return None


def _readable_pages(
    urls: list[str],
    task: dict,
    goal: str,
    pages: _PageStore,
    hit_index: dict[str, dict],
) -> list[dict]:
    """Pages long enough to read, as evidence items, in rank order."""
    readable: list[dict] = []
    for url, text in zip(urls, _load_pages(urls, pages)):
        print(f"  Scraping: {url[:80]}")
        if not isinstance(text, str) or len(text) < 100:
            print("    -> too short or error")
            log_block("market_intelligence", f"SCRAPED URL  {url}", "skipped: too short or error")
            continue
        excerpt = relevant_excerpt(text, task["description"], goal, settings.SCRAPE_TEXT_CHARS)
        local_reason = _local_reject(excerpt)
        if local_reason:
            print(f"    -> skipped page ({local_reason})")
            log_block("market_intelligence", f"SCRAPED URL  {url}", f"skipped: {local_reason}")
            continue
        hit = hit_index.get(url) or {}
        print(f"    -> read {len(excerpt):,} chars")
        log_block("market_intelligence", f"SCRAPED URL  {url}", f"read {len(excerpt)} chars")
        readable.append({
            "type": "url",
            "source": url,
            "text": excerpt,
            "title": str(hit.get("title") or "").strip(),
            "snippet": str(hit.get("snippet") or "").strip(),
        })
    return readable


def _execute_task(
    task: dict,
    goal: str,
    context: str,
    prior_gaps: list[str],
    pages: _PageStore,
) -> dict:
    """One research task. It does not read or write another task's result.

    The task keeps what it tried: tried_queries and rejected_urls let a gap-fill
    retry search differently instead of repeating the first pass, and gaps lets
    fill_gaps clear only the gaps of the tasks it retries.
    """
    task = dict(task)
    task["status"] = "running"
    added_gaps: list[str] = []

    def remember_gap(reason: str) -> None:
        if reason and reason not in prior_gaps and reason not in added_gaps:
            added_gaps.append(reason)

    _banner(f"TASK [{task['id']}]: {task['description'][:80]}")
    _kv("tool_hint", task["tool_hint"])

    scope = task_scope(task, goal, context)
    vendor_domains = domains_in_text(f"{goal}\n{context}")
    tools_to_try = _usable_tools(task["tool_hint"])

    tried_queries = [str(query) for query in task.get("tried_queries") or []]
    rejected_queries = list(tried_queries)
    seen_queries: set[str] = {query.lower() for query in tried_queries}
    rejected_urls: set[str] = set(task.get("rejected_urls") or [])
    planned = task.get("queries") or []

    raw_result = ""
    used_tool = ""
    urls_found: list = []
    hits: list[dict] = []
    fetch_success = False

    for tool_name in tools_to_try:
        _section(f"DATA FETCH  --  {tool_name}")
        tool_obj = TOOL_MAP[tool_name]

        for attempt in range(MAX_RETRIES):
            print(f"  Attempt {attempt + 1}/{MAX_RETRIES}")

            if attempt == 0 and planned:
                tool_args = {"queries": planned}
                for spec in planned:
                    if isinstance(spec, dict) and spec.get("q"):
                        seen_queries.add(str(spec["q"]).lower())
            else:
                # The model writes the queries and sees the ones that already failed,
                # here and in the first pass when this is a gap-fill retry.
                arg_prompt = tool_arg_prompt(
                    tool_name=tool_name,
                    tool_description=(tool_obj.description or "").split(chr(10))[0].strip(),
                    task_description=task["description"],
                    context=context,
                    goal=goal,
                    attempt=attempt,
                    scope_note=scope.note(),
                    rejected_queries=rejected_queries,
                )
                tool_args = search_arguments(
                    call_structured(QueryArgs, arg_prompt, method="json_mode"),
                    task["description"],
                    goal,
                    attempt,
                    seen_queries,
                    context,
                    scope,
                )

            shown = json.dumps(tool_args, ensure_ascii=False)
            print(f"  Arguments: {shown}")
            log_action("market_intelligence", f"call {tool_name} {shown[:300]}")
            sent = [
                str(spec.get("q") if isinstance(spec, dict) else spec)
                for spec in tool_args.get("queries") or []
            ]
            for query in sent:
                if query and query not in tried_queries:
                    tried_queries.append(query)

            result_str = _search_once(tool_name, tool_obj, tool_args)
            if result_str is None:
                print(f"  {tool_name} unreachable -- trying next fallback tool")
                break

            hits = _scored_hits(
                result_str,
                task["description"],
                goal,
                scope,
                vendor_domains=vendor_domains,
            )
            new_urls = [item["url"] for item in hits]
            if not new_urls:
                new_urls = extract_urls_from_tool_result(tool_name, result_str)
            new_urls = [url for url in new_urls if url not in rejected_urls]
            if new_urls:
                print(f"  URLs extracted: {len(new_urls)}")

            reason = _local_reject(_preview_from_hits(hits) or result_str)
            if not new_urls:
                reason = reason or "no page links"
            if not reason:
                print("  Evaluated: USEFUL")
                log_action("market_intelligence", f"{tool_name} useful")
                raw_result = result_str
                used_tool = tool_name
                urls_found = list(new_urls)
                fetch_success = True
                break
            print("  Not useful.")
            print(f"  Arguments used: {shown}")
            print(f"  Why: {reason}")
            log_action(
                "market_intelligence",
                f"{tool_name} not useful. arguments={shown[:240]} why={reason}",
            )
            for query in sent:
                if query and query not in rejected_queries:
                    rejected_queries.append(query)
            print("  Retrying with different arguments...")

        if fetch_success:
            break
        print(f"  {tool_name} exhausted. Trying next fallback tool...")

    task["tried_queries"] = tried_queries[-12:]

    def finish(findings: list[dict]) -> dict:
        task["gaps"] = list(added_gaps)
        return {"task": task, "findings": findings, "gaps": added_gaps}

    def skipped(reason: str) -> dict:
        print(f"  Gap: {reason}")
        log_action("market_intelligence", f"gap: {reason}")
        task["status"] = "skipped"
        remember_gap(reason)
        return finish([])

    if not fetch_success:
        print(f"  All tools exhausted for task [{task['id']}] -- skipping")
        return skipped(f"No relevant source for: {task['description']}")

    evidence_items: list = []
    if used_tool in URL_BEARING_TOOLS and urls_found:
        hit_index = {item["url"]: item for item in hits}
        candidates = urls_found[:MAX_URL_CANDIDATES]
        _section(f"URL SCRAPER  --  up to {MAX_URLS_PER_TASK} readable of {len(candidates)} ranked")
        # Fetch the best-ranked pages first. Lower-ranked ones only replace
        # pages that could not be read.
        first, rest = candidates[:MAX_URLS_PER_TASK], candidates[MAX_URLS_PER_TASK:]
        evidence_items = _readable_pages(first, task, goal, pages, hit_index)
        if len(evidence_items) < MAX_URLS_PER_TASK and rest:
            more = _readable_pages(rest, task, goal, pages, hit_index)
            evidence_items.extend(more[:MAX_URLS_PER_TASK - len(evidence_items)])
    else:
        excerpt = relevant_excerpt(raw_result, task["description"], goal, 2000)
        evidence_items.append({"type": "endpoint", "source": f"[{used_tool}]", "text": excerpt})

    source_text = "\n".join(item.get("text") or "" for item in evidence_items)
    if not source_text.strip():
        return skipped(f"No page stated a relevant fact for: {task['description']}")

    # One call reads the pages and writes the claims. A page that is not about
    # the task yields no claim, and claim_is_supported checks every quote, so
    # the separate relevance call that used to run first is not needed.
    _section("LLM ANALYSIS")
    page_blocks = "\n\n".join(
        f"PAGE {index}:\n{item.get('text') or ''}"
        for index, item in enumerate(evidence_items, start=1)
    )
    prompt = analysis_prompt(
        task_description=task["description"],
        goal=goal,
        context=context,
        context_note="Source pages:",
        context_block=page_blocks,
    )
    reply = call_structured(AnalysisReply, prompt, method="json_mode")
    if reply is None:
        # A single claim often comes back bare rather than wrapped, which the
        # wrapper schema rejects. One extra call, only on that failure.
        reply = call_structured(AnalysisClaim, prompt, method="json_mode")
    parsed_claims = claims_from_analysis(reply, source_text)
    if not parsed_claims:
        if reply is not None:
            # The model read these pages and found nothing. A retry should not
            # read them again. A failed call says nothing about the pages.
            read = {item["source"] for item in evidence_items if item.get("type") == "url"}
            task["rejected_urls"] = sorted(rejected_urls | read)
        print("  Claim rejected: no supported fact")
        return skipped(f"No supported fact for: {task['description']}")

    new_findings = []
    for item in parsed_claims:
        claim = item.claim.strip()
        quote = item.quote.strip()
        cited = [
            evidence for evidence in evidence_items
            if quote and _normalized(quote) in _normalized(evidence.get("text") or "")
        ] or evidence_items
        confidence = claim_confidence(claim, quote)
        limitations = []
        note = stand_in_limitation(task["description"], claim, quote)
        if note:
            limitations.append(note)
        stage = adoption_stage_gap(task["description"], quote)
        if stage:
            remember_gap(stage)
        print(f"\n  Claim      : {claim[:200]}")
        print(f"  Quote      : {quote[:160]}")
        print(f"  Confidence : {confidence}")
        log_action("market_intelligence", f"claim: {claim[:240]}")
        new_findings.append({
            "task": task["description"],
            "claim": claim,
            "claim_ar": (item.claim_ar or "").strip(),
            "quote": quote,
            "confidence": confidence,
            "evidence": cited,
            "limitations": limitations,
        })

    task["status"] = "done"
    return finish(new_findings)


@observe(type="agent", name="market_intelligence.task_executor")
@json_trace("task_executor", input_builder=_executor_trace_input)
def task_executor(state: MarketAgentState) -> dict:
    """Run every open task, TASK_BATCH at a time, then merge findings in task order.

    The first pass and the gap retries use this same step. Finished tasks are
    left as they are. A slot is refilled as soon as its task ends: tasks used to
    run in fixed groups, so each group waited for its slowest task. The tasks
    share the page cache, so a URL is fetched once per run.
    """
    task_list = [dict(task) for task in state["task_list"]]
    idx = state["current_task_idx"]
    if idx >= len(task_list):
        return {}

    slots = [
        index
        for index, task in enumerate(task_list)
        if index >= idx and task.get("status") in ("pending", "running")
    ]
    if not slots:
        return {"current_task_idx": len(task_list)}

    goal = state["goal"]
    context = state["business_context"]
    prior_gaps = [gap for gap in (state.get("market_gaps") or []) if gap]
    cache = state.get("page_cache")
    if not isinstance(cache, dict):
        cache = {}
    pages = _PageStore(cache)

    def run_slot(index: int) -> dict:
        return _execute_task(task_list[index], goal, context, prior_gaps, pages)

    results = map_in_context(run_slot, slots, TASK_BATCH)

    new_findings: list = []
    new_gaps: list[str] = []
    for index, result in zip(slots, results):
        task_list[index] = result["task"]
        new_findings.extend(result["findings"])
        for gap in result["gaps"]:
            if gap not in prior_gaps and gap not in new_gaps:
                new_gaps.append(gap)

    update: dict = {
        "task_list": task_list,
        "current_task_idx": slots[-1] + 1,
        "market_gaps": prior_gaps + new_gaps,
        "page_cache": cache,
    }
    if new_findings:
        update["market_findings"] = list(state.get("market_findings") or []) + new_findings
    return update


@observe(type="agent", name="market_intelligence.fill_gaps")
@json_trace("fill_gaps", input_builder=_gap_fill_trace_input)
def fill_gaps(state: MarketAgentState) -> dict:
    """Retry skipped tasks in place. Keep first-pass findings, task IDs, and other gaps.

    Only the retried tasks' own gaps are cleared; the retry writes them again if
    it fails. Gaps from finished tasks, such as an adoption page that never
    states a stage, used to be wiped here.
    """
    _banner("GAP FILL  --  RETRY SKIPPED TASKS")
    task_list = [dict(task) for task in (state.get("task_list") or [])]
    current_gaps = [gap for gap in (state.get("market_gaps") or []) if gap]
    retried_gaps: set[str] = set()
    for task in task_list:
        if task.get("status") != "skipped":
            continue
        description = task.get("description") or ""
        retried_gaps.update(task.get("gaps") or [])
        retried_gaps.update(gap for gap in current_gaps if gap.endswith(f": {description}"))
        task["status"] = "pending"
        task["gaps"] = []
        if any(marker in description.lower() for marker in _NAMED_RETRY):
            task["queries"] = _named_retry_queries(
                description,
                task.get("search") if isinstance(task.get("search"), dict) else None,
            ) or task.get("queries") or []
        else:
            # No fixed queries: the model writes new ones and sees tried_queries.
            task["queries"] = []
        print(f"  [{task.get('id')}] {description}")
        print(f"       Tool hint: {task.get('tool_hint')}")
        log_action(
            "market_intelligence",
            f"gap retry {task.get('id')}: {description} ({task.get('tool_hint')})",
        )

    pending_at = next(
        (index for index, task in enumerate(task_list) if task.get("status") == "pending"),
        len(task_list),
    )
    return {
        "task_list": task_list,
        "current_task_idx": pending_at,
        "market_gaps": [gap for gap in current_gaps if gap not in retried_gaps],
        "gap_fill_done": True,
    }


def _accepted_text(findings: list[dict]) -> str:
    return "\n".join(
        (item.get("claim") or "").strip()
        for item in findings
        if (item.get("claim") or "").strip()
        and (item.get("task") or "") not in _CLOSE_KINDS
    )


def missing_market_gaps(goal: str, context: str, findings: list[dict]) -> list[str]:
    """A named market with no accepted estimate gets an explicit gap.

    The analysis prompt tells the model to name the subject the quote names, so
    a claim from an Egypt size task often does not say "Egypt". A finding from a
    per-market task labelled with the market counts as well as the claim text.
    """
    claims = _accepted_text(findings).lower()
    tasks = "\n".join(
        (item.get("task") or "")
        for item in findings
        if (item.get("claim") or "").strip()
        and (item.get("task") or "") not in _CLOSE_KINDS
        and _is_per_market(item.get("task") or "")
    ).lower()
    gaps: list[str] = []
    for market in markets_from_brief(goal, context):
        label = market_label(market).lower()
        place = (market.place or "").lower()
        if label in claims or (place and place in claims):
            continue
        if f"({label})" in tasks or (place and f"({place})" in tasks):
            continue
        gaps.append(f"No supported market estimate for: {market_label(market)}")
    return gaps


def _unlike_measures(text: str) -> bool:
    lowered = _normalise_numbers(text)
    return bool(_PRICE_RE.search(lowered)) and bool(_PERCENT_RE.search(lowered))


def _company_named(context: str) -> bool:
    return bool(re.search(r"(?im)^\s*company:\s*\S+", context or ""))


def _claims_support_link(findings: list[dict]) -> bool:
    claims = _accepted_text(findings).lower()
    has_size = "$" in claims or any(word in claims for word in ("size", "revenue", "billion", "million"))
    has_usage = any(marker in claims for marker in _LINK_MARKERS)
    return has_size and has_usage


def _close_finding(kind: str, sentence: str, arabic: str = "") -> dict:
    limitations = []
    tag = _CLOSE_LIMITS.get(kind)
    if tag:
        limitations.append(tag)
    return {
        "task": kind,
        "claim": sentence,
        "claim_ar": (arabic or "").strip(),
        "quote": "",
        "confidence": 0.55,
        "evidence": [],
        "limitations": limitations,
    }


@observe(type="agent", name="market_intelligence.conclude")
@json_trace("conclude", input_builder=_output_trace_input)
def conclude(state: MarketAgentState) -> dict:
    """Compare regions, label projections, and state implications from accepted claims."""
    _banner("NODE: CONCLUDE")
    findings = list(state.get("market_findings") or [])
    gaps = [gap for gap in (state.get("market_gaps") or []) if gap]
    for line in missing_market_gaps(state.get("goal") or "", state.get("business_context") or "", findings):
        if line not in gaps:
            gaps.append(line)

    accepted = _accepted_text(findings)
    context = state.get("business_context") or ""
    reply = None
    if accepted:
        reply = call_structured(
            Conclusion,
            conclude_prompt(state.get("goal") or "", context, accepted, gaps),
            method="json_mode",
        )
    else:
        # Every sentence must reuse a figure from an accepted claim. With none,
        # nothing the model writes could pass, so the call is skipped.
        print("  No accepted claims -- no closing sentences")

    def add_gap(line: str) -> None:
        if line not in gaps:
            gaps.append(line)
            print(f"  gap: {line}")

    # "Cannot compare" and "cannot link" say what is missing. They are gaps, not
    # market findings: as findings they carried no evidence and raised the
    # worker's average confidence.
    extras: list[dict] = []
    if reply is not None:
        for kind in _CLOSE_KINDS:
            sentence = (getattr(reply, kind, "") or "").strip()
            if not sentence:
                continue
            if kind == "implication" and not _company_named(context):
                print("  Dropped implication: brief names no company")
                continue
            if not _hard_quantities(sentence) <= _hard_quantities(accepted):
                print(f"  Dropped {kind}: figure not in an accepted claim")
                continue
            if kind == "comparison" and _unlike_measures(accepted) and _unlike_measures(sentence):
                if "different" not in sentence.lower():
                    print("  Dropped comparison: size and growth are different measures")
                    continue
            if kind == "momentum" and any(marker in sentence.lower() for marker in _LINK_MARKERS):
                if not _claims_support_link(findings):
                    add_gap(_CANNOT_LINK)
                    continue
            if _CANNOT_RE.search(sentence):
                # The prompt asks for this wording when a side is missing.
                add_gap(sentence)
                continue
            extras.append(_close_finding(kind, sentence, getattr(reply, f"{kind}_ar", "")))
            print(f"  {kind}: {sentence[:160]}")

    missing = any(gap.startswith("No supported market estimate for:") for gap in gaps)
    if missing and not any(item.get("task") == "comparison" for item in extras):
        add_gap(_CANNOT_COMPARE)

    raw_ar = list(getattr(reply, "gaps_ar", None) or []) if reply is not None else []
    gaps_ar = [item.strip() if isinstance(item, str) else "" for item in raw_ar]
    if len(gaps_ar) < len(gaps):
        gaps_ar.extend([""] * (len(gaps) - len(gaps_ar)))
    gaps_ar = gaps_ar[: len(gaps)]

    return {
        "market_findings": findings + extras,
        "market_gaps": gaps,
        "market_gaps_ar": gaps_ar,
    }


@observe(type="agent", name="market_intelligence.output_node")
@json_trace("output_node", input_builder=_output_trace_input)
def output_node(state: MarketAgentState) -> dict:
    _banner("NODE: OUTPUT  --  MARKET FINDINGS")

    findings = state.get("market_findings", [])
    task_list = state.get("task_list", [])
    gaps = list(state.get("market_gaps", []))
    gaps_ar = [item.strip() if isinstance(item, str) else "" for item in (state.get("market_gaps_ar") or [])]
    if len(gaps_ar) < len(gaps):
        gaps_ar.extend([""] * (len(gaps) - len(gaps_ar)))
    gaps_ar = gaps_ar[: len(gaps)]

    done = sum(1 for task in task_list if task["status"] == "done")
    skipped = sum(1 for task in task_list if task["status"] == "skipped")
    print(f"\n  Tasks completed : {done}")
    print(f"  Tasks skipped   : {skipped}")
    print(f"  Findings        : {len(findings)}")
    print(f"  Gaps            : {len(gaps)}")
    for gap in gaps:
        print(f"    - {gap}")

    _section("MARKET FINDINGS SUMMARY")
    for i, finding in enumerate(findings, 1):
        print(f"\n  [{i}] Task   : {finding['task'][:70]}")
        print(f"       Claim  : {finding['claim'][:200]}")
        for evidence in finding.get("evidence", []):
            print(f"       Source : [{evidence['type']}] {evidence['source'][:80]}")

    report = {
        "run_id": state["run_id"],
        "timestamp": datetime.now().strftime("%Y-%m-%d_%H-%M"),
        "goal": state["goal"],
        "business_context": state["business_context"],
        "task_summary": {
            "total": len(task_list),
            "done": done,
            "skipped": skipped,
        },
        "task_list": task_list,
        "market_findings": findings,
        "gaps": gaps,
        "gaps_ar": gaps_ar,
    }

    return {"final_report": report}
