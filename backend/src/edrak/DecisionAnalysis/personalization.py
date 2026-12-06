"""Turn saved decision tags into one analysis emphasis.

Every tag that appears is scored. The emphasis names the highest-scoring
criteria, up to a configurable count, and tells the analysis to focus on them.
It does not rank options, remove options, or choose one.
"""

from __future__ import annotations

import logging
import math
import re
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Callable

from edrak.db.util import fetch_all, loads

logger = logging.getLogger(__name__)

# 3: whole-word matching, negation, density against the other options, emphasized tags.
TAGS_VERSION = 3
# Past decisions read from the database before the similarity check. Their
# embeddings are cached, so a larger pool costs little after the first run.
HISTORY_POOL = 200
CRITERIA: dict[str, dict[str, Any]] = {
    "speed": {
        "label": "implementation time",
        "focus": "time to market, implementation time and integration effort",
        "keywords": ("fast", "quick", "speed", "time to market", "sooner", "deadline", "urgent", "immediately"),
    },
    "cost": {
        "label": "total cost",
        "focus": "total cost of ownership, operating cost and return on investment",
        "keywords": ("cost", "cheap", "budget", "price", "saving", "roi", "affordable", "lower spend"),
    },
    "control": {
        "label": "in-house control",
        "focus": "in-house feasibility, staffing, control and long-term maintenance",
        "keywords": ("in-house", "internal", "own team", "control", "ownership", "build ourselves"),
    },
    "quality": {
        "label": "quality",
        "focus": "product quality, customer experience and fit with requirements",
        "keywords": ("quality", "customer experience", "premium", "polish", "satisfaction"),
    },
    "risk": {
        "label": "reliability and risk",
        "focus": "reliability evidence, failure risks and mitigation",
        "keywords": ("risk", "safe", "reliable", "proven", "stable", "compliance", "secure", "wait"),
    },
    "scale": {
        "label": "scale",
        "focus": "reach, capacity, volume and market share",
        "keywords": ("scale", "capacity", "volume", "market share"),
    },
    "differentiation": {
        "label": "differentiation",
        "focus": "positioning, switching and standing apart",
        "keywords": ("differentiation", "positioning", "switching", "stand apart"),
    },
    "reversibility": {
        "label": "reversibility",
        "focus": "whether the path can be piloted, undone or exited",
        "keywords": ("pilot", "lock-in", "reversible", "undo", "exit"),
    },
    "compliance": {
        "label": "compliance",
        "focus": "regulation, privacy, data residency and audit",
        "keywords": ("regulation", "privacy", "data residency", "audit", "compliant"),
    },
    "revenue": {
        "label": "revenue",
        "focus": "pricing power, margin, monetization and upside",
        "keywords": ("pricing power", "margin", "monetization", "upside"),
    },
    "customer": {
        "label": "customers",
        "focus": "adoption, retention, loyalty and demand",
        "keywords": ("adoption", "retention", "loyalty", "demand"),
    },
    "partnership": {
        "label": "partnership",
        "focus": "alliances, channels, ecosystem and joint go-to-market",
        "keywords": ("partnership", "alliance", "ecosystem", "joint go-to-market"),
    },
    "talent": {
        "label": "talent",
        "focus": "hiring, skills and expertise",
        "keywords": ("hiring", "skills", "expertise"),
    },
}
RELATIONS: dict[frozenset[str], dict[str, str]] = {
    frozenset(("speed", "cost")): {"id": "time_to_value", "label": "time to value", "focus": "how quickly the spend is recovered, and the cost of waiting"},
    frozenset(("speed", "quality")): {"id": "quality_at_speed", "label": "quality at speed", "focus": "whether the faster path still meets the quality bar"},
    frozenset(("speed", "risk")): {"id": "timing_risk", "label": "timing risk", "focus": "the risk of moving early against the risk of waiting"},
    frozenset(("speed", "control")): {"id": "in_house_timeline", "label": "in-house timeline", "focus": "whether building internally can still hit the date"},
    frozenset(("cost", "risk")): {"id": "cost_of_failure", "label": "cost of failure", "focus": "downside exposure, not average cost"},
    frozenset(("cost", "control")): {"id": "cost_of_ownership", "label": "cost of ownership", "focus": "the cost of staffing and keeping it in-house"},
    frozenset(("cost", "quality")): {"id": "spend_and_outcome", "label": "where spend changes the outcome", "focus": "where spend changes the customer outcome"},
    frozenset(("cost", "scale")): {"id": "unit_economics", "label": "unit economics as volume grows", "focus": "unit economics as volume grows"},
    frozenset(("control", "risk")): {"id": "who_carries_failure", "label": "who carries the failure", "focus": "who carries the failure"},
    frozenset(("control", "quality")): {"id": "in_house_quality", "label": "in-house quality", "focus": "whether the in-house team can hold the quality bar"},
    frozenset(("quality", "risk")): {"id": "reliable_outcome", "label": "how reliable the customer outcome is", "focus": "how reliable the customer outcome is"},
    frozenset(("scale", "risk")): {"id": "capacity_risk", "label": "capacity and concentration risk", "focus": "capacity and concentration risk"},
    frozenset(("differentiation", "quality")): {"id": "switch_for", "label": "what a customer would switch for", "focus": "what a customer would switch for"},
    frozenset(("reversibility", "risk")): {"id": "undo_downside", "label": "how much of the downside can be undone", "focus": "how much of the downside can be undone"},
    frozenset(("reversibility", "cost")): {"id": "reversible_cost", "label": "the cost of a reversible path versus a commitment", "focus": "the cost of a reversible path versus a commitment"},
    frozenset(("compliance", "risk")): {"id": "regulatory_downside", "label": "regulatory downside", "focus": "regulatory downside"},
    frozenset(("compliance", "control")): {"id": "compliant_owner", "label": "who must own the compliant path", "focus": "who must own the compliant path"},
    frozenset(("revenue", "cost")): {"id": "margin", "label": "margin", "focus": "what is kept after the cost of delivering it"},
    frozenset(("revenue", "speed")): {"id": "revenue_speed", "label": "how soon the revenue arrives", "focus": "how soon the revenue arrives"},
    frozenset(("revenue", "scale")): {"id": "revenue_scale", "label": "how revenue changes as volume grows", "focus": "how revenue changes as volume grows"},
    frozenset(("revenue", "differentiation")): {"id": "price_hold", "label": "whether a distinct offer can hold its price", "focus": "whether a distinct offer can hold its price"},
    frozenset(("customer", "quality")): {"id": "keep_customers", "label": "whether the experience keeps customers", "focus": "whether the experience keeps customers"},
    frozenset(("customer", "risk")): {"id": "lose_customers", "label": "the risk of losing customers", "focus": "the risk of losing customers"},
    frozenset(("customer", "speed")): {"id": "customers_wait", "label": "whether customers will wait", "focus": "whether customers will wait"},
    frozenset(("customer", "differentiation")): {"id": "switch_and_stay", "label": "what would make a customer switch and stay", "focus": "what would make a customer switch and stay"},
    frozenset(("partnership", "control")): {"id": "partner_control", "label": "what ownership is given up to a partner", "focus": "what ownership is given up to a partner"},
    frozenset(("partnership", "speed")): {"id": "partner_speed", "label": "whether a partner reaches the market sooner", "focus": "whether a partner reaches the market sooner"},
    frozenset(("partnership", "cost")): {"id": "partner_cost", "label": "the cost of the partner path", "focus": "the cost of the partner path, including what is shared"},
    frozenset(("partnership", "compliance")): {"id": "partner_compliance", "label": "whether the partner can carry the regulatory burden", "focus": "whether the partner can carry the regulatory burden"},
    frozenset(("talent", "control")): {"id": "talent_control", "label": "whether the people exist to own it", "focus": "whether the people exist to own it"},
    frozenset(("talent", "speed")): {"id": "talent_speed", "label": "whether hiring can still hit the date", "focus": "whether hiring can still hit the date"},
    frozenset(("talent", "quality")): {"id": "talent_quality", "label": "whether the team can hold the quality bar", "focus": "whether the team can hold the quality bar"},
    frozenset(("talent", "scale")): {"id": "talent_scale", "label": "whether the team can support the volume", "focus": "whether the team can support the volume"},
}
RELATION_BY_ID = {spec["id"]: spec for spec in RELATIONS.values()}
REASON_WEIGHT = 2.0
OPTION_WEIGHT = 1.0
# An option tag the brief was already told to focus on counts this much. The
# analysis wrote more about that criterion because it was asked to, so the text
# alone is weak evidence that the user still prefers it.
EMPHASIZED_OPTION_WEIGHT = 0.5
# How many of the highest-scoring criteria the focus prompt names.
FOCUS_K = 3
# Earlier decisions named in the note under the options; the rest are counted.
NOTE_TITLES = 3
NONE: dict[str, Any] = {"status": "none"}
_ARABIC = re.compile(r"[\u0600-\u06FF]")
Embedder = Callable[[list[str]], list[list[float]]]


def _keyword_pattern(keywords: tuple[str, ...]) -> re.Pattern[str]:
    # Whole words only, with a plural, verb or comparison ending: "costs", "cheapest"
    # and "faster" count, "costume" does not.
    words = "|".join(re.escape(word) for word in sorted(keywords, key=len, reverse=True))
    return re.compile(rf"(?<!\w)(?:{words})(?:s|es|d|ed|ing|er|est|ly)?(?!\w)")


_PATTERNS = {criterion: _keyword_pattern(spec["keywords"]) for criterion, spec in CRITERIA.items()}
# "not urgent", "wasn't about cost", "never cared about speed". "no" and "without"
# are left out on purpose: "no lock-in" and "without risk" state the criterion.
_NEGATION = re.compile(r"\b(?:not|never|nor|hardly)\b|n't\b")
_NEGATION_WORDS = 4
_CLAUSE_BREAK = re.compile(r"[.;:!?,]|\b(?:but|however|although|though)\b")


def _negated(lowered: str, start: int) -> bool:
    """True when a negation sits in the few words before ``start``, in the same clause."""
    before = lowered[max(0, start - 60):start]
    clause = _CLAUSE_BREAK.split(before)[-1]
    window = " ".join(clause.split()[-_NEGATION_WORDS:])
    return bool(_NEGATION.search(window))


def _hits(text: str) -> dict[str, int]:
    lowered = (text or "").lower()
    return {
        criterion: sum(1 for match in pattern.finditer(lowered) if not _negated(lowered, match.start()))
        for criterion, pattern in _PATTERNS.items()
    }


def _density(text: str) -> dict[str, float]:
    """Keyword hits per 100 words, so a longer write-up does not win more tags."""
    words = max(len(text.split()), 1)
    return {criterion: count * 100.0 / words for criterion, count in _hits(text).items()}


def _option_text(option: dict[str, Any]) -> str:
    opportunities = []
    for item in option.get("opportunities") or []:
        opportunities.append(item.get("text") if isinstance(item, dict) else str(item))
    return " ".join([
        option.get("title") or "",
        option.get("description") or "",
        *(option.get("what_we_would_do") or []),
        *opportunities,
    ])


def tag_decision(
    options: list[dict[str, Any]],
    chosen_key: str | None,
    user_reason: str | None,
    translate: Callable[[str], str] | None = None,
    emphasized: list[str] | None = None,
) -> dict[str, Any]:
    """Every aspect the chosen option stresses more than the alternatives, and every aspect the reason names.

    Trade-offs and risks are left out: they describe what the option gives up, not what the user preferred.
    A criterion mentioned equally by every option is not a preference, and with no alternative there is
    nothing to compare, so a single option gives no option tags. Mentions are compared per 100 words.
    ``emphasized`` is the brief's own focus; it is stored so those option tags can count for less.
    An Arabic reason is translated before the English keywords are counted. The stored reason is unchanged.
    """
    valid = [option for option in options if isinstance(option, dict)]
    chosen = next((option for option in valid if option.get("key") == chosen_key), None)
    option_tags: list[str] = []
    others = [option for option in valid if option is not chosen]
    if chosen and others:
        mine = _density(_option_text(chosen))
        theirs = [_density(_option_text(option)) for option in others]
        for criterion, density in mine.items():
            baseline = sum(item[criterion] for item in theirs) / len(theirs)
            if density > 0 and density > baseline:
                option_tags.append(criterion)
    reason_text = user_reason or ""
    if _ARABIC.search(reason_text):
        if translate is None:
            reason_text = ""
        else:
            try:
                reason_text = translate(reason_text) or ""
            except Exception:
                logger.exception("Arabic rationale could not be translated")
                reason_text = ""
    reason_tags = [criterion for criterion, count in _hits(reason_text).items() if count > 0]
    tags: dict[str, Any] = {"version": TAGS_VERSION, "option": option_tags, "reason": reason_tags}
    focus = [criterion for criterion in emphasized or [] if criterion in CRITERIA]
    if focus:
        tags["emphasized"] = focus
    return tags


def brief_focus(document: dict[str, Any] | None) -> list[str]:
    """The criteria a brief was told to focus on, from its stored personalization."""
    return _focus_names((document or {}).get("personalization"))


async def load_history(db, workspace_id: str, use_case: str, limit: int = HISTORY_POOL) -> list[dict[str, Any]]:
    """Tagged, active decisions of the same kind. Undone and replaced decisions are superseded."""
    return await fetch_all(db, """
        SELECT d.id, d.title, d.option_label, d.preference_tags, d.recorded_at,
               json_extract(b.document, '$.question') AS question,
               json_extract(b.document, '$.request.business_context.markets') AS markets,
               json_extract(b.document, '$.request.business_context.targets') AS targets,
               json_extract(b.document, '$.request.business_context.offering') AS offering,
               json_extract(b.document, '$.request.business_context.competitors') AS competitors
        FROM decisions d JOIN briefs b ON b.id = d.brief_id
        WHERE d.workspace_id = ? AND b.use_case = ? AND d.status = 'decided'
          AND d.preference_tags IS NOT NULL
        ORDER BY d.recorded_at DESC LIMIT ?""", (workspace_id, use_case, limit))


def _names(value: Any) -> list[str]:
    parsed = loads(value, value) if isinstance(value, str) else value
    if isinstance(parsed, str):
        return [parsed] if parsed else []
    names: list[str] = []
    for item in parsed or []:
        if isinstance(item, dict):
            names.append(str(item.get("name") or ""))
        elif item:
            names.append(str(item))
    return [name for name in names if name]


def _request_data(request: Any) -> dict[str, Any]:
    if hasattr(request, "model_dump"):
        return request.model_dump(mode="json")
    return request if isinstance(request, dict) else {}


def request_text(request: Any) -> str:
    """The current question, plus the market, competitor and offering names."""
    data = _request_data(request)
    context = data.get("business_context") or {}
    competitors = _names(context.get("competitors")) + _names(context.get("targets"))
    parts = [data.get("goal") or "", context.get("offering") or "", " ".join(_names(context.get("markets"))), " ".join(competitors)]
    return " ".join(part for part in parts if part)


def past_text(row: dict[str, Any]) -> str:
    """The past brief question and decision title, plus the market, competitor and offering names.

    The stored rationale is left out. It is often generated plan text.
    """
    competitors = _names(row.get("competitors")) + _names(row.get("targets"))
    parts = [row.get("question") or "", row.get("title") or "", row.get("offering") or "", " ".join(_names(row.get("markets"))), " ".join(competitors)]
    return " ".join(part for part in parts if part)


def _cosine(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = norm_left = norm_right = 0.0
    for a, b in zip(left, right):
        dot += a * b
        norm_left += a * a
        norm_right += b * b
    if norm_left <= 0 or norm_right <= 0:
        return 0.0
    return dot / (math.sqrt(norm_left) * math.sqrt(norm_right))


_EMBED_CACHE: "OrderedDict[str, list[float]]" = OrderedDict()
_EMBED_CACHE_SIZE = 4096
_EMBED_LOCK = threading.Lock()
_EMBEDDER: Any = None


def _embedder() -> Any:
    global _EMBEDDER
    if _EMBEDDER is None:
        from edrak.rag.embeddings import get_embedding_function

        _EMBEDDER = get_embedding_function()
    return _EMBEDDER


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Vectors from the local embedding model already used for document search.

    Past decisions embed to the same vector every run, so vectors are cached by
    text and only new texts reach the model.
    """
    with _EMBED_LOCK:
        missing = list(dict.fromkeys(text for text in texts if text not in _EMBED_CACHE))
        if missing:
            vectors = _embedder()(missing)
            for text, vector in zip(missing, vectors):
                _EMBED_CACHE[text] = [float(value) for value in vector]
            while len(_EMBED_CACHE) > _EMBED_CACHE_SIZE:
                _EMBED_CACHE.popitem(last=False)
        for text in texts:
            if text in _EMBED_CACHE:
                _EMBED_CACHE.move_to_end(text)
        return [_EMBED_CACHE[text] for text in texts]


def select_relevant(
    rows: list[dict[str, Any]],
    request: Any,
    *,
    k: int,
    threshold: float,
    min_matches: int,
    embed: Embedder,
) -> list[dict[str, Any]]:
    """Past decisions at or above the similarity threshold, highest first, at most k.

    Fewer passes than ``min_matches`` means personalization is not used.
    A failure of the embedder means the same: no rows, and the run continues.
    """
    if not rows or k <= 0:
        return []
    try:
        vectors = embed([request_text(request), *[past_text(row) for row in rows]])
    except Exception:
        logger.exception("Decision history could not be embedded")
        return []
    if len(vectors) != len(rows) + 1:
        logger.error("Embedding returned %s vectors for %s texts", len(vectors), len(rows) + 1)
        return []
    current = vectors[0]
    passed: list[tuple[float, str, dict[str, Any]]] = []
    for row, vector in zip(rows, vectors[1:]):
        score = _cosine(current, vector)
        if score >= threshold:
            passed.append((score, str(row.get("recorded_at") or ""), row))
    if len(passed) < min_matches:
        return []
    passed.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [row for _, _, row in passed[:k]]


def _recorded(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _decay(recorded: datetime | None, half_life_days: float | None, now: datetime) -> float:
    """Halve a decision's weight every ``half_life_days``. No date or no half-life: full weight."""
    if recorded is None or not half_life_days or half_life_days <= 0:
        return 1.0
    age_days = max((now - recorded).total_seconds() / 86400.0, 0.0)
    return 0.5 ** (age_days / half_life_days)


def _parsed(rows: list[dict[str, Any]], half_life_days: float | None = None,
            now: datetime | None = None) -> list[dict[str, Any]]:
    now = now or datetime.now(timezone.utc)
    parsed = []
    for row in rows:
        tags = loads(row.get("preference_tags"), {}) or {}
        if not isinstance(tags, dict):
            continue
        emphasized = set(tags.get("emphasized") or [])
        scored = {
            criterion: EMPHASIZED_OPTION_WEIGHT if criterion in emphasized else OPTION_WEIGHT
            for criterion in tags.get("option") or [] if criterion in CRITERIA
        }
        for criterion in tags.get("reason") or []:
            if criterion in CRITERIA:
                scored[criterion] = REASON_WEIGHT
        recorded = _recorded(row.get("recorded_at"))
        factor = _decay(recorded, half_life_days, now)
        parsed.append({
            "id": row.get("id"),
            "title": row.get("title"),
            "option": row.get("option_label"),
            "aspects": set(scored),
            "scores": {criterion: score * factor for criterion, score in scored.items()},
            "recorded": recorded,
        })
    return parsed


def _criterion_order() -> dict[str, int]:
    return {name: index for index, name in enumerate(CRITERIA)}


def _focus_names(preference: dict[str, Any] | None) -> list[str]:
    """Criteria the focus prompt should name, highest score first."""
    data = preference or {}
    named = [criterion for criterion in data.get("criteria") or [] if criterion in CRITERIA]
    if named:
        return named
    one = data.get("criterion")
    if one in CRITERIA:
        return [one]
    return []


def _joined_labels(names: list[str]) -> str:
    labels = [CRITERIA[criterion]["label"] for criterion in names]
    if len(labels) <= 2:
        return " and ".join(labels)
    return ", ".join(labels[:-1]) + ", and " + labels[-1]


def infer_preference(
    rows: list[dict[str, Any]],
    aspect_bar: int = 2,
    focus_k: int = FOCUS_K,
    half_life_days: float | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Score every tag that appears and keep the highest-scoring ones, at most focus_k.

    A stated reason scores higher than the same tag coming only from the chosen option.
    With ``half_life_days``, a decision's score halves every that many days.
    A tag is eligible once its score, or the number of decisions that carry it, reaches
    the bar. Scores are kept for every tag that appeared. The focus list is the eligible
    tags, highest score first; ties go to the tag more decisions carry, then the more
    recent one, then criteria order.
    """
    parsed = _parsed(rows, half_life_days, now)
    weight: dict[str, float] = {}
    count: dict[str, int] = {}
    latest: dict[str, float] = {}
    for row in parsed:
        stamp = row["recorded"].timestamp() if row["recorded"] else 0.0
        for criterion, score in row["scores"].items():
            weight[criterion] = weight.get(criterion, 0.0) + score
            count[criterion] = count.get(criterion, 0) + 1
            latest[criterion] = max(latest.get(criterion, 0.0), stamp)
    if not weight or focus_k <= 0:
        return dict(NONE)
    order = _criterion_order()

    def rank(criterion: str) -> tuple[float, int, float, int]:
        return (-round(weight[criterion], 6), -count[criterion], -latest[criterion], order[criterion])

    eligible = [
        criterion for criterion in weight
        if weight[criterion] >= aspect_bar or count[criterion] >= aspect_bar
    ]
    if not eligible:
        return dict(NONE)
    ranked = sorted(eligible, key=rank)
    chosen = ranked[:focus_k]
    chosen_set = set(chosen)
    seen: set[Any] = set()
    decisions: list[dict[str, Any]] = []
    for row in parsed:
        if row["id"] in seen or not (row["aspects"] & chosen_set):
            continue
        seen.add(row["id"])
        decisions.append({"id": row["id"], "title": row["title"], "option": row["option"]})
    scored = sorted(weight, key=rank)
    return {
        "status": "applied",
        "criteria": chosen,
        "scores": {criterion: round(weight[criterion], 3) for criterion in scored},
        "decisions": decisions,
    }


def emphasis_text(preference: dict[str, Any] | None) -> str | None:
    """The one sentence the analysis prompts receive. None leaves the prompts unchanged."""
    status = (preference or {}).get("status")
    if status not in ("applied", "uncertain"):
        return None
    named = _focus_names(preference)
    if named:
        labels = ", ".join(CRITERIA[criterion]["label"] for criterion in named)
        return f"Focus on {labels}."
    relation = RELATION_BY_ID.get((preference or {}).get("relation") or "")
    if status == "applied" and relation:
        return f"Examine {relation['focus']} in more depth."
    return None


def note_text(preference: dict[str, Any] | None) -> str | None:
    """The explanation shown with the options. Empty when history was not used."""
    status = (preference or {}).get("status")
    if status not in ("applied", "uncertain"):
        return None
    names = [item.get("title") for item in (preference or {}).get("decisions") or [] if item.get("title")]
    shown = ", ".join(names[:NOTE_TITLES])
    if len(names) > NOTE_TITLES:
        shown += f" and {len(names) - NOTE_TITLES} more"
    basis = f", based on earlier decisions: {shown}" if shown else ""
    named = _focus_names(preference)
    if named:
        return f"This analysis looks more closely at {_joined_labels(named)}{basis}."
    relation = RELATION_BY_ID.get((preference or {}).get("relation") or "")
    if status == "applied" and relation:
        return f"This analysis looks more closely at {relation['label']}{basis}."
    return None
