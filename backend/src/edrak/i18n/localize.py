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

# Full run dumps embedded in the brief, and the finding sentences. The findings stay
# in English. Walking them re-translates every worker finding and blocks Arabic brief loads.
SKIP_BRANCHES = frozenset({
    "request", "orchestration", "verification", "cross_signal", "decision_analysis", "result",
    "findings", "key_findings",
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
_PROTECT = re.compile(
    r"\b(?:[A-Z]{2,}[A-Za-z0-9+./-]{0,24}|[A-Z][a-z]+(?:[A-Z][a-z0-9]+)+|"
    r"[A-Z][a-zA-Z0-9&+./-]{1,}(?:\s+[A-Z][a-zA-Z0-9&+./-]{1,}){1,4}|"
    r"[A-Z][a-zA-Z0-9&+./-]{1,})\b"
)
_ACRONYM = re.compile(r"\b[A-Z]{2,}s?\b")
# Product codes stay in English: CoWoS, CoWoS-L, HBM3e, GB200, B200, Q1, FY2026.
_PRODUCT = re.compile(
    r"\b(?:"
    r"[A-Z][a-z]+(?:[A-Z][a-z0-9]+)+"
    r"|[A-Z][A-Za-z]*\d[A-Za-z0-9]*"
    r"|[A-Z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)+"
    r")\b"
)
# Title-case English that is not a company or product name.
_ORDINARY = frozenset(
    """
    list price number annual revenue release total potential current future however recent
    supply chain loss growth delay offer build partner expand implement negotiate engage
    maintain hold watch lead accelerate differentiate launch managed service cloud partners
    availability rack sales buffer inventory enterprise prioritize capacity demand market
    share software hardware platform using focus create commit what which when where while
    with from into over after before under their this that these those have been were was
    are not but for and the per via its our may can will also new more most some any all
    one two key net raw end top out use used using both each such other than then them you
    your high low paid plan seat month customers subscribers billed unit publicly reported
    quarter slower direct native upcoming limited strong rapid quantitative strategic
    """.split()
)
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
    """Keep one model pair until the next brief fill stores it. A bad Arabic twin is dropped."""
    source = (english or "").strip()
    value = (arabic or "").strip()
    if not source or not _usable_arabic(source, value):
        return
    _PAIRS.append((source, value))


def drain_translations() -> list[tuple[str, str]]:
    """The pairs remembered since the last drain."""
    pairs = list(_PAIRS)
    _PAIRS.clear()
    return pairs


def _opens_sentence(text: str, start: int, span: str) -> bool:
    """A short title-case word that opens a sentence is ordinary English, not a name."""
    if " " in span or not span.istitle() or len(span) >= 12:
        return False
    before = text[:start].rstrip(" \t\n\r\"'“”‘’(")
    return not before or before[-1] in ".!?"


def _name_span(text: str, start: int, end: int, span: str) -> tuple[int, str] | None:
    """Where a capital-word match should stay in English. Drops a word that only opens a sentence."""
    opener = span.split()[0]
    if not _opens_sentence(text, start, opener):
        return start, span
    if " " not in span:
        return None
    rest = start + len(opener)
    while rest < end and text[rest] == " ":
        rest += 1
    if rest >= end:
        return None
    return rest, text[rest:end]


def _kept_words(text: str, *, titles: bool = True) -> list[str]:
    """Tokens that must stay in English: all-caps, and, outside options, a capitalised word."""
    found: list[str] = []
    seen: set[str] = set()

    def add(span: str) -> None:
        if span and span not in seen:
            seen.add(span)
            found.append(span)

    for match in _ACRONYM.finditer(text):
        add(match.group(0))
    for match in _PRODUCT.finditer(text):
        add(match.group(0))
    if not titles:
        return found
    for match in _PROTECT.finditer(text):
        kept = _name_span(text, match.start(), match.end(), match.group(0))
        if kept:
            add(kept[1])
    return found



def _keeps_acronyms(source: str, arabic: str, *, titles: bool = True) -> bool:
    """A token like GPU stays as written. A translation that drops one is not stored."""
    return all(
        token in arabic
        for token in _kept_words(source, titles=titles)
        if token.casefold() not in _ORDINARY
    )


def _with_ar_mark(arabic: str) -> str:
    """Put ع: in front of a translation before it is stored."""
    text = (arabic or "").strip()
    if not text or text.startswith(_AR_MARK):
        return text
    return _AR_MARK + text


def _mark_rtl(arabic: str) -> str:
    """Put an invisible Arabic letter in front so a leading English word keeps the line right to left."""
    text = arabic or ""
    if not text or text.startswith(_RTL):
        return text
    return _RTL + text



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


_NUM = re.compile(r"\d+")
_CURRENCY = re.compile(r"دولار|يورو|جنيه")
_MONEY = re.compile(r"\$|\bdollars?\b|\bUSD\b|\beuros?\b|\bpounds?\b", re.IGNORECASE)


def _invented_number(source: str, arabic: str) -> bool:
    """A digit run the English sentence does not contain. Placeholder debris looks like one."""
    allowed = set(_NUM.findall(source))
    return any(number not in allowed for number in _NUM.findall(arabic))


def _invented_currency(source: str, arabic: str) -> bool:
    """The model turns a price sentence into a dollar amount the English never stated."""
    return bool(_CURRENCY.search(arabic)) and _MONEY.search(source) is None


def _usable_arabic(source: str, arabic: str, *, titles: bool = True) -> bool:
    """Reject blank, unchanged, Latin-only, invented figures, or a dropped English token."""
    value = (arabic or "").strip()
    if not value or value == source.strip():
        return False
    if re.search(r"[<>＜＞]|ZQK|\(زك|(?<![A-Za-z])a\d+\b|(?<!\d)810\d{3}(?!\d)", value, re.IGNORECASE):
        return False
    if _invented_number(source, value) or _invented_currency(source, value):
        return False
    if not _ARABIC.findall(value) or not _keeps_acronyms(source, value, titles=titles):
        return False
    return True



async def _load_cached(db: aiosqlite.Connection, hashes: dict[str, str], folded: set[str] | None = None) -> dict[str, str]:
    """Stored Arabic for these exact strings. A row that dropped an acronym is ignored."""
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
            arabic = _strip_repeated_arabic(str(row["translated_text"] or "").strip())
            option = source in (folded or ())
            if hashes.get(source) == row["source_hash"] and _usable_arabic(source, arabic, titles=not option):
                found[source] = arabic
    return found


async def _store(db: aiosqlite.Connection, source: str, arabic: str, cache_key: str | None = None) -> None:
    text = _with_ar_mark(arabic)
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
        if not _usable_arabic(source, arabic, titles=source not in fold):
            continue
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
    unique = list(dict.fromkeys(text for text in texts if text and not skip_string(text)))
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
    found = await _load_cached(db, {text: _cache_hash(text, option=text in folded) for text in rest}, folded) if rest else {}
    found.update(fixed_now)
    return _present(found, fixed_now)


def _present(found: dict[str, str], fixed: dict[str, str]) -> dict[str, str]:
    """Model Arabic is marked. A hardcoded sentence is already Arabic, so it is returned as written."""
    return {source: arabic if source in fixed else _mark_rtl(_with_ar_mark(arabic)) for source, arabic in found.items()}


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
    chosen, texts, fold = _prepared(payload, keys)
    mapped = await translate_cached(db, texts, fill=fill, fold=fold)
    return _apply(payload, chosen, mapped)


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
