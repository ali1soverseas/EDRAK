"""Arabic for brief prose, remembered once.

English stays the stored brief. The model returns the Arabic in the same JSON.
A background task stores those pairs. An Arabic read substitutes the cache
and does not load a translator. Chat, alerts, and plans stay English.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import logging
import re
from typing import Any

import aiosqlite
from fastapi import Request

from edrak.db.util import fetch_all, loads
from edrak.i18n.fixed_ar import fixed_arabic

logger = logging.getLogger(__name__)

_TASKS: set[asyncio.Task[None]] = set()
_PAIRS: list[tuple[str, str]] = []
# Lines already handed to a background translation, so a poll every second does not start another.
_LINE_INFLIGHT: set[str] = set()
_TITLE_INFLIGHT: set[str] = set()

# Generated prose. A key that is not in this set is never sent to the model.
PROSE_KEYS = frozenset({
    "title", "headline", "summary", "why_visual", "statement", "text",
     "signal", "interpretation",
    "caveat", "focus", "rationale", "description", "why", "why_not",
    "objective", "explanation", "highlight", "supported_by",
    "executive_summary", "would_change_if", "how_to_capture", "early_warning",
    "mitigation", "deliverable", "success_measure", "value_text", "message",
    "reason", "gap", "proposal", "content", "next_steps", "resources",
    # Brief / deck fields that the UI shows as generated prose.
    "what_we_would_do", "trade_offs", "cost_of_waiting", "why_it_matters",
    "definition", "collapsed_reason", "subtitle", "framing", "analysis_title",
    "limitations", "decision_question", "evidence_gaps",     "support",
    "themes", "impacts",
    # Shown on brief cards and missed by the earlier key list.
    "label", "guardrail", "missing_information", "conflicts",
})

# Unused PROSE_KEYS:
# extracted_fact: a generated sentence that is not a quote. Quoted text next to an excerpt or a URL is left in English.

# Workstream names are generated labels. Other names (people, companies) are not.
ACTION_KEYS = PROSE_KEYS | {"name", "validation", "go_criteria", "kill_criteria", "owner_role"}
FACT_KEYS = PROSE_KEYS | {"value"}

# Quoted source text and anything the person typed.
SKIP_KEYS = frozenset({
    "excerpt", "quote", "page_text", "source_span", "question", "goal", "url",
    "source_url", "email", "note",
})

# Full run dumps embedded in the brief. The visible finding list is walked once.
# The raw result stays skipped so those sentences are not walked again.
SKIP_BRANCHES = frozenset({
    "request", "orchestration", "verification", "cross_signal", "decision_analysis", "result",
    "key_findings",
})

# Parameters of a fixed sentence that are themselves generated.
PROSE_PARAMS = frozenset({"gap", "reason", "summary", "statement", "title"})

_ARABIC = re.compile(r"[\u0600-\u06FF]")
_LATIN = re.compile(r"[A-Za-z]")
_ENUM = re.compile(r"[a-z0-9_.:/-]+")
_NUMBER = re.compile(r"[\d\s.,%+\-/:]+")
_URL = re.compile(r"https?://\S+")
_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+")
_ID = re.compile(r"[0-9a-fA-F-]{16,}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# English field beside the Arabic the model wrote in the same object.
_AR_TWINS = {
    "title_ar": "title",
    "signal_ar": "signal",
    "interpretation_ar": "interpretation",
    "decision_question_ar": "decision_question",
    "headline_ar": "headline",
    "why_visual_ar": "why_visual",
    "why_it_matters_ar": "why_it_matters",
    "statement_ar": "statement",
    "text_ar": "text",
}
# Invisible Arabic letter. dir="auto" takes direction from the first strong character,
# so a translation that starts with NVIDIA or GPU would otherwise run left to right.
_RTL = "\u061c"
_AR_MARK = "ع:"
_NOTE_LISTS = ("missing_information", "conflicts")

_PROFILE = frozenset({"offerings", "target_customers", "aliases"})


def ui_language(request: Request) -> str:
    """The language the page is showing. English unless the client says Arabic."""
    raw = request.headers.get("x-edrak-lang") or request.query_params.get("lang") or "en"
    return "ar" if str(raw).lower().startswith("ar") else "en"


def skip_string(text: str) -> bool:
    """True when a string is not a sentence a model should translate."""
    value = text.strip()
    if len(value) < 2:
        return True
    if _URL.fullmatch(value) or _EMAIL.fullmatch(value) or _ID.fullmatch(value) or _DATE.match(value):
        return True
    if _NUMBER.fullmatch(value) or _ENUM.fullmatch(value):
        return True
    arabic = _ARABIC.findall(value)
    latin = _LATIN.findall(value)
    return bool(arabic) and len(arabic) >= len(latin)


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _cache_hash(text: str, *, option: bool = False) -> str:
    """The v3 cache key. An option is hashed apart from the same words in a sentence."""
    marker = "\noption" if option else ""
    return _hash(text + marker + "\nv3")


def remember_translation(english: str, arabic: str) -> None:
    """Keep one model pair until the next brief fill stores it."""
    source = (english or "").strip()
    value = (arabic or "").strip()
    if not source or not value:
        return
    _PAIRS.append((source, value))


def _harvest_pairs(value: Any) -> None:
    """Remember Arabic the model already wrote beside an English field, including saved briefs."""
    if isinstance(value, list):
        for item in value:
            _harvest_pairs(item)
        return
    if not isinstance(value, dict):
        return
    for arabic_key, english_key in _AR_TWINS.items():
        english = value.get(english_key)
        arabic = value.get(arabic_key)
        if isinstance(english, str) and isinstance(arabic, str):
            remember_translation(english, arabic)
    for english_key, arabic_key in (
        ("evidence_gaps", "evidence_gaps_ar"),
        ("gaps", "gaps_ar"),
    ):
        gaps = value.get(english_key)
        gaps_ar = value.get(arabic_key)
        if isinstance(gaps, list) and isinstance(gaps_ar, list):
            for english, arabic in zip(gaps, gaps_ar):
                if isinstance(english, str) and isinstance(arabic, str):
                    remember_translation(english, arabic)
    for item in value.values():
        if isinstance(item, (dict, list)):
            _harvest_pairs(item)


def drain_translations() -> list[tuple[str, str]]:
    """The pairs remembered since the last drain."""
    pairs = list(_PAIRS)
    _PAIRS.clear()
    return pairs


def _strip_marks(arabic: str) -> str:
    """Drop a leading ع: or invisible RTL mark left on translations stored earlier."""
    text = (arabic or "").strip()
    while text.startswith(_RTL) or text.startswith(_AR_MARK):
        if text.startswith(_RTL):
            text = text[len(_RTL):]
        else:
            text = text[len(_AR_MARK):]
        text = text.strip()
    return text



def _strip_repeated_arabic(text: str) -> str:
    """Drop a repeated word, a run of the same Arabic letter, and tatweel.

    A doubled Arabic letter stays, so a real word is left intact. The same English
    or Arabic word written twice in a row is kept once.
    """
    if not text:
        return text
    collapsed = text
    if _ARABIC.search(collapsed):
        collapsed = re.sub(r"\u0640+", "", collapsed)
        collapsed = re.sub(r"([\u0600-\u06FF])\1{2,}", r"\1", collapsed)
    kept: list[str] = []
    for word in collapsed.split():
        if kept and word.casefold() == kept[-1].casefold():
            continue
        kept.append(word)
    return re.sub(r"[ \t]{2,}", " ", " ".join(kept)).strip()


async def _load_cached(db: aiosqlite.Connection, hashes: dict[str, str]) -> dict[str, str]:
    """Stored Arabic for these exact strings."""
    found: dict[str, str] = {}
    pending = list(hashes.values())
    for start in range(0, len(pending), 80):
        chunk = pending[start:start + 80]
        marks = ",".join("?" for _ in chunk)
        rows = await fetch_all(
            db,
            f"SELECT source_hash, source_text, translated_text FROM text_translations "
            f"WHERE target_lang = 'ar' AND source_hash IN ({marks})",
            chunk,
        )
        for row in rows:
            source = str(row["source_text"] or "")
            arabic = _strip_marks(_strip_repeated_arabic(str(row["translated_text"] or "").strip()))
            if arabic and hashes.get(source) == row["source_hash"]:
                found[source] = arabic
    return found


async def _store(db: aiosqlite.Connection, source: str, arabic: str, cache_key: str | None = None) -> None:
    text = _strip_marks(arabic)
    if not text:
        return
    await db.execute(
        "INSERT INTO text_translations (source_hash, target_lang, source_text, translated_text) "
        "VALUES (?, 'ar', ?, ?) "
        "ON CONFLICT(source_hash, target_lang) DO UPDATE SET translated_text = excluded.translated_text",
        (cache_key or _hash(source), source, text),
    )


async def _store_remembered(db: aiosqlite.Connection, fold: set[str]) -> None:
    """Write the model's Arabic into the same cache an Arabic read already uses."""
    pairs = drain_translations()
    if not pairs:
        return
    for source, arabic in pairs:
        await _store(db, source, arabic, _cache_hash(source, option=source in fold))
    await db.commit()


async def translate_cached(
    db: aiosqlite.Connection,
    texts: list[str],
    *,
    fill: bool = False,
    fold: set[str] | None = None,
) -> dict[str, str]:
    """Arabic already stored for each string. A fill writes model pairs. Missing strings stay English."""
    unique = list(dict.fromkeys(
        text for text in texts if text and (not skip_string(text) or fixed_arabic(text) is not None)
    ))
    folded = set(fold or ())
    if fill:
        await _store_remembered(db, folded)
    if not unique:
        return {}
    fixed_now: dict[str, str] = {}
    rest: list[str] = []
    for text in unique:
        hit = fixed_arabic(text)
        if hit:
            fixed_now[text] = hit
        else:
            rest.append(text)
    found = await _load_cached(db, {text: _cache_hash(text, option=text in folded) for text in rest}) if rest else {}
    found.update(fixed_now)
    return _present(found, fixed_now)


def _present(found: dict[str, str], fixed: dict[str, str]) -> dict[str, str]:
    """Return the Arabic sentence without the old ع: prefix or RTL mark."""
    return {source: _strip_marks(arabic) for source, arabic in found.items()}


def _bilingual(value: dict[str, Any]) -> bool:
    return isinstance(value.get("en"), str) and isinstance(value.get("ar"), str)


def _shell(obj: dict[str, Any], key: str) -> bool:
    """A fixed sentence already has a dictionary key, so its stored English stays put."""
    return bool(
        (key == "message" and obj.get("message_key"))
        or (key == "text" and obj.get("text_key"))
        or (key == "note" and obj.get("note_key"))
        or (key == "activity" and obj.get("activity_key"))
        or (key == "why_it_matters" and obj.get("why_key"))
        or (key == "what_changed" and obj.get("what_key"))
        or (key == "title" and obj.get("title_key"))
        or (key == "body" and obj.get("body_key"))
        or (key == "limits" and obj.get("limits_key"))
        or (key == "content" and obj.get("content_key"))
        or (key == "collapsed_reason" and obj.get("collapsed_reason_key"))
        or (key == "explanation" and obj.get("explanation_key"))
        or (key == "subtitle" and obj.get("subtitle_key"))
        or (key == "framing" and obj.get("framing_key"))
        or (key == "caveat" and obj.get("caveat_key"))
        or (key == "why_visual" and obj.get("why_visual_key"))
        or (key == "signal" and obj.get("signal_key"))
        or (key == "support" and obj.get("support_key"))
        or (key == "statement" and obj.get("statement_key"))
        or (key == "headline" and obj.get("headline_key"))
        or (key == "label" and obj.get("label_key"))
        or (key == "message" and not obj.get("generated") and "message_key" in obj)
    )


def _translate_key(obj: dict[str, Any], key: str, keys: frozenset[str]) -> bool:
    if key in SKIP_KEYS or key not in keys:
        return False
    if _shell(obj, key):
        return False
    if key == "message" and not obj.get("generated"):
        return False
    if key == "content" and obj.get("role") not in (None, "assistant"):
        return False
    if key == "rationale" and ({"decision_id", "recorded_at", "option_label"} & obj.keys()):
        return False
    if key == "description" and (_PROFILE & obj.keys()):
        return False
    if key == "text" and ({"excerpt", "source_url", "page_text"} & obj.keys()):
        return False
    if key == "value" and "metric_id" in obj:
        return False
    if key == "name" and "actions" not in obj:
        return False
    return True



def _collect(value: Any, keys: frozenset[str], found: list[str], fold: set[str] | None = None, *, lower: bool = False) -> None:
    if isinstance(value, str):
        return
    if isinstance(value, list):
        for item in value:
            _collect(item, keys, found, fold, lower=lower)
        return
    if not isinstance(value, dict) or _bilingual(value):
        return
    if _PROFILE & value.keys() and "statement" not in value:
        # Company profile fields stay as the person saved them. Nested prose still walks.
        for name, item in value.items():
            if name in _PROFILE or name in {"description", "name", "notes"}:
                continue
            _collect(item, keys, found, fold, lower=lower)
        return
    for name, item in value.items():
        if name in SKIP_BRANCHES:
            _collect_verifier_notes(name, item, found)
            continue
        option_branch = name == "options" and _option_list(item)
        if isinstance(item, str) and _translate_key(value, name, keys):
            found.append(item)
            if lower and fold is not None:
                fold.add(item)
        elif isinstance(item, list) and name in keys and name != "notes" and all(isinstance(x, str) for x in item):
            if not (name == "content" and value.get("role") not in (None, "assistant")):
                found.extend(item)
                if lower and fold is not None:
                    fold.update(item)
        elif option_branch:
            _collect(item, keys, found, fold, lower=True)
        else:
            _collect(item, keys, found, fold, lower=lower)


def _option_list(item: Any) -> bool:
    """The three decision options. Their wording is lowercased before translation."""
    return isinstance(item, list) and any(
        isinstance(entry, dict) and ("option_id" in entry or (entry.get("key") in {"A", "B", "C"} and "title" in entry))
        for entry in item
    )


def _note_lists(summary: Any) -> dict[str, list[str]]:
    if not isinstance(summary, dict):
        return {}
    found: dict[str, list[str]] = {}
    for key in _NOTE_LISTS:
        values = summary.get(key)
        if isinstance(values, list) and all(isinstance(item, str) for item in values):
            found[key] = values
    return found


def _collect_verifier_notes(name: str, item: Any, found: list[str]) -> None:
    """The card drawer shows these two lists. The rest of the run tree stays untranslated."""
    if name != "verification" or not isinstance(item, dict):
        return
    for values in _note_lists(item.get("control_summary")).values():
        found.extend(values)


def _apply(value: Any, keys: frozenset[str], mapped: dict[str, str]) -> Any:
    if isinstance(value, list):
        return [_apply(item, keys, mapped) for item in value]
    if not isinstance(value, dict) or _bilingual(value):
        return value
    if _PROFILE & value.keys() and "statement" not in value:
        out = dict(value)
        for name, item in value.items():
            if name in _PROFILE or name in {"description", "name", "notes"}:
                continue
            out[name] = _apply(item, keys, mapped)
        return out
    out: dict[str, Any] = {}
    for name, item in value.items():
        if name in SKIP_BRANCHES:
            out[name] = _apply_verifier_notes(name, item, mapped)
            continue
        if isinstance(item, str) and _translate_key(value, name, keys):
            out[name] = mapped.get(item, item)
        elif isinstance(item, list) and name in keys and name != "notes" and all(isinstance(x, str) for x in item):
            if name == "content" and value.get("role") not in (None, "assistant"):
                out[name] = item
            else:
                out[name] = [mapped.get(x, x) for x in item]
        else:
            out[name] = _apply(item, keys, mapped)
    return out


def _apply_verifier_notes(name: str, item: Any, mapped: dict[str, str]) -> Any:
    if name != "verification" or not isinstance(item, dict):
        return item
    summary = item.get("control_summary")
    lists = _note_lists(summary)
    if not lists:
        return item
    out = dict(item)
    copied = dict(summary)
    for key, values in lists.items():
        copied[key] = [mapped.get(value, value) for value in values]
    out["control_summary"] = copied
    return out


def _prepared(payload: Any, keys: frozenset[str] | set[str] | None) -> tuple[frozenset[str], list[str], set[str]]:
    chosen = frozenset(keys) if keys is not None else PROSE_KEYS
    texts: list[str] = []
    fold: set[str] = set()
    _collect(payload, chosen, texts, fold)
    return chosen, texts, fold


async def fill_arabic(
    db: aiosqlite.Connection,
    payload: Any,
    *,
    keys: frozenset[str] | set[str] | None = None,
) -> None:
    """Store the model's Arabic for a brief. The caller does not wait on a page request."""
    _harvest_pairs(payload)
    _chosen, texts, fold = _prepared(payload, keys)
    await translate_cached(db, texts, fill=True, fold=fold)


async def localize_generated(
    db: aiosqlite.Connection,
    payload: Any,
    lang: str,
    *,
    keys: frozenset[str] | set[str] | None = None,
    fill: bool = True,
) -> Any:
    """A copy of `payload` with cached Arabic when `lang` is ar.

    `fill` stores model pairs that are still waiting. Lists and notices pass fill=False
    so a title already stored for the report is reused.
    """
    if lang != "ar":
        return payload
    if fill:
        _harvest_pairs(payload)
    chosen, texts, fold = _prepared(payload, keys)
    mapped = await translate_cached(db, texts, fill=fill, fold=fold)
    return _apply(payload, chosen, mapped)


def template_title(title: str, use_case: str | None = None) -> str | None:
    """Arabic for a code-built list name. The typed market, competitor, or offering stays as entered.

    None means the title is the person's goal and still needs a stored translation.
    """
    text = (title or "").strip()
    if not text:
        return text
    if text == "Untitled analysis":
        return "تحليل بدون عنوان"
    if text.startswith("Expansion into "):
        return "التوسع في " + text[len("Expansion into "):]
    if text.startswith("Competitors: "):
        return "المنافسون: " + text[len("Competitors: "):]
    if use_case == "product_launch":
        return text
    return None


def _already_shown_arabic(text: str) -> bool:
    value = (text or "").strip()
    if not value or value.startswith(_AR_MARK) or value.startswith(_RTL):
        return True
    arabic = _ARABIC.findall(value)
    latin = _LATIN.findall(value)
    return bool(arabic) and len(arabic) >= len(latin)


async def _translate_goal_titles(titles: list[str]) -> dict[str, str]:
    """One short call for goal titles that have no stored Arabic. A failure leaves them in English."""
    from pydantic import BaseModel, Field

    class _GoalTitle(BaseModel):
        english: str
        arabic: str = Field(description="Arabic translation. Keep company names, product codes, numbers, and URLs in English.")

    class _GoalTitles(BaseModel):
        items: list[_GoalTitle]

    from edrak.core.llm import get_structured, schema_instruction

    unique = list(dict.fromkeys(title for title in titles if title))
    if not unique:
        return {}
    prompt = (
        "Translate each analysis title into Arabic. Keep company names, product codes, numbers, and URLs in English. "
        "Return one item per title, with english copied exactly.\n"
        + "\n".join(f"- {title}" for title in unique)
    )
    try:
        model = get_structured(_GoalTitles, agent="orchestrator", temperature=0, timeout=45)
        result = await model.ainvoke([prompt, schema_instruction(_GoalTitles)])
        parsed = result if isinstance(result, _GoalTitles) else _GoalTitles.model_validate(result)
    except Exception:
        logger.exception("Could not translate analysis titles")
        return {}
    return {item.english: item.arabic for item in parsed.items if item.english in unique and item.arabic.strip()}


def _track(task: asyncio.Task[None]) -> None:
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def _schedule_titles(titles: list[str]) -> None:
    """Translate list names after the response is sent. The next read uses the cache."""
    pending = [title for title in dict.fromkeys(titles) if title and title not in _TITLE_INFLIGHT]
    if not pending:
        return
    _TITLE_INFLIGHT.update(pending)

    async def go() -> None:
        try:
            translated = await _translate_goal_titles(pending)
            for english, arabic in translated.items():
                remember_translation(english, arabic)
            if translated:
                from edrak.db.connection import get_db

                async with get_db() as db:
                    await fill_arabic(db, {"title": pending[0]})
        except Exception:
            logger.exception("Could not store an analysis title")
        finally:
            _TITLE_INFLIGHT.difference_update(pending)

    _track(asyncio.get_running_loop().create_task(go()))


async def localize_named_titles(
    db: aiosqlite.Connection,
    rows: list[dict[str, Any]],
    lang: str,
    *,
    await_model: bool = True,
    schedule: bool = True,
) -> list[dict[str, Any]]:
    """Arabic for the names on the analyses and reports lists.

    A template is rewritten here. A goal title uses a stored pair, and the first Arabic load asks the model once.
    A live run passes await_model=False so the page is not held while the agents are using the model.
    schedule=False leaves an uncached title in English and does not call the model.
    """
    if lang != "ar":
        return rows
    shown = await localize_generated(db, rows, lang, keys={"title"}, fill=False)
    if not isinstance(shown, list):
        return rows
    pending: list[str] = []
    for row in shown:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or "")
        if _already_shown_arabic(title):
            continue
        templated = template_title(title, str(row.get("use_case") or "") or None)
        if templated is not None:
            row["title"] = templated
        elif title:
            pending.append(title)
    if not pending:
        return shown
    if not await_model:
        if schedule:
            _schedule_titles(pending)
        return shown
    translated = await _translate_goal_titles(pending)
    if not translated:
        return shown
    for english, arabic in translated.items():
        remember_translation(english, arabic)
    await fill_arabic(db, {"title": pending[0]})
    stored = await translate_cached(db, list(translated), fill=False)
    for row in shown:
        if isinstance(row, dict):
            title = str(row.get("title") or "")
            if title in stored:
                row["title"] = stored[title]
    return shown


_PHRASE_LOCK = {
    "activity": "activity_key",
    "verification_activity": "verification_activity_key",
    "message": "message_key",
    "summary": "summary_key",
}


def _phrase_locked(obj: dict[str, Any], key: str) -> bool:
    """A line the phrase dictionary already covers stays as the English the key matches."""
    if key == "text" and (obj.get("text_key") or obj.get("key")):
        return True
    lock = _PHRASE_LOCK.get(key)
    return bool(lock and obj.get(lock))


def _shown(text: str) -> bool:
    """A line the page should rewrite. A known English prefix still counts when the rest is Arabic."""
    return not skip_string(text) or fixed_arabic(text) is not None


def _collect_display(value: Any, keys: frozenset[str], found: list[str]) -> None:
    if isinstance(value, list):
        for item in value:
            _collect_display(item, keys, found)
        return
    if not isinstance(value, dict):
        return
    for name, item in value.items():
        if isinstance(item, str) and name in keys and not _phrase_locked(value, name) and _shown(item):
            found.append(item)
        elif isinstance(item, (dict, list)):
            _collect_display(item, keys, found)


def _apply_display(value: Any, keys: frozenset[str], mapped: dict[str, str]) -> Any:
    if isinstance(value, list):
        return [_apply_display(item, keys, mapped) for item in value]
    if not isinstance(value, dict):
        return value
    out: dict[str, Any] = {}
    for name, item in value.items():
        if isinstance(item, str) and name in keys and not _phrase_locked(value, name):
            out[name] = mapped.get(item, item)
        elif isinstance(item, (dict, list)):
            out[name] = _apply_display(item, keys, mapped)
        else:
            out[name] = item
    return out


async def _translate_lines(lines: list[str]) -> dict[str, str]:
    """One call per batch for sentences that have no stored Arabic. A failure leaves them in English."""
    from pydantic import BaseModel, Field

    class _Line(BaseModel):
        english: str
        arabic: str = Field(
            description="Arabic translation. Keep company names, product codes, numbers, and URLs in English. Do not add numbers."
        )

    class _Lines(BaseModel):
        items: list[_Line]

    from edrak.core.llm import get_structured, schema_instruction

    unique = list(dict.fromkeys(line for line in lines if line))
    if not unique:
        return {}
    found: dict[str, str] = {}
    for start in range(0, len(unique), 30):
        chunk = unique[start:start + 30]
        prompt = (
            "Translate each line into Arabic. Keep company names, product codes, numbers, and URLs in English. "
            "Do not add numbers. Return one item per line, with english copied exactly.\n"
            + "\n".join(f"- {line}" for line in chunk)
        )
        try:
            model = get_structured(_Lines, agent="orchestrator", temperature=0, timeout=45)
            result = await model.ainvoke([prompt, schema_instruction(_Lines)])
            parsed = result if isinstance(result, _Lines) else _Lines.model_validate(result)
        except Exception:
            logger.exception("Could not translate displayed lines")
            continue
        for item in parsed.items:
            if item.english in chunk and item.arabic.strip():
                found[item.english] = item.arabic.strip()
    return found


def _schedule_lines(lines: list[str]) -> None:
    """Translate progress lines after the response is sent. The next poll reads the cache."""
    pending = [line for line in dict.fromkeys(lines) if line and line not in _LINE_INFLIGHT]
    if not pending:
        return
    _LINE_INFLIGHT.update(pending)

    async def go() -> None:
        try:
            translated = await _translate_lines(pending)
            for english, arabic in translated.items():
                remember_translation(english, arabic)
            if translated:
                from edrak.db.connection import get_db

                async with get_db() as db:
                    await fill_arabic(db, {"title": next(iter(translated))})
        except Exception:
            logger.exception("Could not store displayed Arabic")
        finally:
            _LINE_INFLIGHT.difference_update(pending)

    _track(asyncio.get_running_loop().create_task(go()))


async def localize_display(
    db: aiosqlite.Connection,
    payload: Any,
    lang: str,
    *,
    keys: frozenset[str] | set[str],
    await_model: bool = True,
) -> Any:
    """Arabic for the named fields on a response copy. The stored English is left as it is.

    A line that already has a phrase key is left in English, because the page shows the dictionary
    sentence for that key. Missing lines are translated once and reused. A live run passes
    await_model=False so the page returns with the cache and the model runs after the response.
    """
    if lang != "ar":
        return payload
    chosen = frozenset(keys)
    texts: list[str] = []
    _collect_display(payload, chosen, texts)
    mapped = await translate_cached(db, texts, fill=False)
    missing = [text for text in dict.fromkeys(texts) if text not in mapped]
    if missing and await_model:
        translated = await _translate_lines(missing)
        for english, arabic in translated.items():
            remember_translation(english, arabic)
        if translated:
            await fill_arabic(db, {"title": next(iter(translated))})
            mapped.update(await translate_cached(db, list(translated), fill=False))
    elif missing:
        _schedule_lines(missing)
    return _apply_display(payload, chosen, mapped)


async def localize_text(db: aiosqlite.Connection, text: str, lang: str) -> str:
    if lang != "ar" or skip_string(text):
        return text
    mapped = await translate_cached(db, [text], fill=False)
    return mapped.get(text, text)


def schedule_brief_translation(document: dict[str, Any]) -> asyncio.Task[None]:
    """Store the model's Arabic for one saved brief without blocking the run that just stored it."""
    payload = copy.deepcopy(document)
    task = asyncio.get_running_loop().create_task(_fill_document(payload))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return task


def schedule_brief_backfill() -> asyncio.Task[None]:
    """Store Arabic for briefs already in the database. Startup does not wait for this."""
    task = asyncio.get_running_loop().create_task(_backfill_briefs())
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return task


async def _fill_document(document: dict[str, Any]) -> None:
    from edrak.db.connection import get_db

    try:
        async with get_db() as db:
            await fill_arabic(db, document)
    except Exception:
        logger.exception("Could not store Arabic for a brief")


async def _backfill_briefs() -> None:
    from edrak.db.connection import get_db

    try:
        async with get_db() as db:
            rows = await fetch_all(db, "SELECT id, document FROM briefs")
    except Exception:
        logger.exception("Could not list briefs for Arabic")
        return
    for row in rows:
        document = loads(row["document"], {})
        if not isinstance(document, dict):
            continue
        await _fill_document(document)


async def search_sources(db: aiosqlite.Connection, like: str) -> list[str]:
    """Stored English sentences whose Arabic translation matches a search."""
    rows = await fetch_all(
        db,
        "SELECT source_text FROM text_translations WHERE target_lang = 'ar' AND translated_text LIKE ? LIMIT 40",
        (like,),
    )
    return [row["source_text"] for row in rows]
