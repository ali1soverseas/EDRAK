"""Plain-language "still missing" notes for the review checkpoint.

Verification writes its notes for machines: "Claim quantity 4.99 is not in the
saved source." They feed re-planning, the database, and evaluation, so they stay
as they are. A person reviewing the run needs to know which claim a note is
about and what it means. This module turns the same notes into one sentence per
claim and one per research gap, each with a short subject.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

_QUANTITY = re.compile(r"^Claim quantity (.+) is not in the saved source\.$")
_INVENTED = re.compile(r"^Claim includes details that are not in the saved source: (.+)$")
_LOW_CONFIDENCE = re.compile(r"^Worker confidence below (\d+%)\.$")
_BARE_FIGURE = re.compile(r"^\$?\d+(?:\.\d+)?%?$")
# Planner tasks start with a verb, so "No reliable source was found to <task>" reads.
_TASK_VERBS = (
    "identify", "measure", "map", "estimate", "assess", "find", "compare", "review",
    "determine", "analyze", "analyse", "evaluate", "quantify", "track", "list", "collect",
)

_WORKER_LABELS = {
    "market_intelligence": "Market research",
    "competitor_intelligence": "Competitor research",
    "customer_trends": "Customer trends",
    "internal_intelligence": "Company data",
}

_LANGUAGES = {
    "ar": "Arabic", "en": "English", "zh": "Chinese", "fr": "French", "de": "German",
    "es": "Spanish", "pt": "Portuguese", "ja": "Japanese", "ko": "Korean",
}

_SUBJECT_LIMIT = 90


def _sentence(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return ""
    text = text[0].upper() + text[1:]
    return text if text[-1] in ".!?" else text + "."


def _lower_first(text: str) -> str:
    text = text.strip()
    if len(text) > 1 and text[1].islower():
        return text[0].lower() + text[1:]
    return text


def _short(text: str, limit: int = _SUBJECT_LIMIT) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(",;:")
    return cut + "…"


def _join(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " or " + items[-1]


def _worker_value(worker: Any) -> str:
    return str(getattr(worker, "value", worker) or "")


def claim_note(statement: str, notes: Iterable[str]) -> str:
    """One sentence on why a claim could not be confirmed, from its verifier notes."""
    figures: list[str] = []
    details: list[str] = []
    reasons: list[str] = []
    no_evidence = False
    for note in notes:
        note = note.strip()
        if match := _QUANTITY.match(note):
            figures.append(match.group(1))
        elif match := _INVENTED.match(note):
            details.extend(part.strip() for part in match.group(1).split(";") if part.strip())
        elif note == "No evidence was attached to the claim.":
            no_evidence = True
        elif note == "Saved source does not contain the claim.":
            reasons.append("the saved source does not say this")
        elif note.startswith("Source overlap is too weak"):
            reasons.append("the saved source only partly matches it and needs a closer read")
        elif match := _LOW_CONFIDENCE.match(note):
            reasons.append(f"the research agent rated it below {match.group(1)} confidence")
        elif note:
            reasons.append(_lower_first(note.rstrip(".")))

    if no_evidence:
        return "No source is attached to this claim, so it cannot be checked."
    # "$4.99 a month" says more than the bare token "4.99"; keep a bare figure
    # only when no detail already names it.
    shown = list(dict.fromkeys(details))
    shown += [fig for fig in dict.fromkeys(figures) if not any(fig in detail for detail in shown)]
    if shown and all(_BARE_FIGURE.match(item) for item in shown):
        shown.sort(key=lambda item: float(re.sub(r"[^\d.]", "", item) or 0))
    parts: list[str] = []
    if shown:
        parts.append(f"the saved source does not mention {_join(shown)}")
    parts.extend(reason for reason in reasons if reason not in parts)
    if not parts:
        return "This claim could not be confirmed from the saved source."
    return _sentence("Not confirmed: " + "; ".join(parts))


def gap_note(text: str, worker: str = "") -> dict[str, str]:
    """A research gap as {subject, text}. Unknown wording passes through as a sentence."""
    raw = re.sub(r"\s+", " ", text).strip()
    label = _WORKER_LABELS.get(worker, "")

    if match := re.match(r"^\[(.+?)\] (.+?)\s*\((\w+)\)$", raw):
        return {"subject": match.group(1), "text": _sentence("Not found: " + _lower_first(match.group(2)))}
    if match := re.match(r"^No supported market estimate for: (.+?)\.?$", raw):
        return {"subject": match.group(1), "text": "No market size or growth figure was found."}
    if match := re.match(
        r"^No (?:supported fact|relevant source|page stated a relevant fact) for: (.+?)(?: \(([^()]+)\))?\.?$",
        raw,
    ):
        subject = match.group(2) or label or "Research task"
        task = _lower_first(match.group(1))
        if task.split(" ", 1)[0].lower() in _TASK_VERBS:
            text = f"No reliable source was found to {task[0].lower() + task[1:]}"
        else:
            text = f"No reliable source was found for: {task}"
        return {"subject": subject, "text": _sentence(text)}
    if match := re.match(r"^(\d+) item\(s\) in '(\w+)'; at least (\d+) are needed$", raw):
        language = _LANGUAGES.get(match.group(2), match.group(2))
        return {
            "subject": label or "Customer trends",
            "text": f"Only {match.group(1)} {language} posts were found; at least {match.group(3)} are needed for a reliable read.",
        }
    if match := re.match(r"^the run stopped at its time limit of (\d+) s$", raw, re.I):
        return {
            "subject": label or "Run",
            "text": f"Research stopped at its {match.group(1)}-second time limit, so some of it did not finish.",
        }
    if match := re.match(r"^the (\w+) branch reported an error: (.+)$", raw, re.I):
        reason = match.group(2).split(";")[0].strip()
        if timeout := re.match(r"^the branch did not finish in ([\d.]+) s$", reason, re.I):
            return {
                "subject": label or "Research",
                "text": f"The {match.group(1)} search timed out after {timeout.group(1)} seconds.",
            }
        return {
            "subject": label or "Research",
            "text": _sentence(f"The {match.group(1)} search did not finish ({reason})"),
        }
    if raw == "Source does not say whether this is an announcement or actual use.":
        return {"subject": label or "Adoption", "text": "A source mentions adoption but not whether it is announced or actually in use."}
    return {"subject": label, "text": _sentence(raw)}


def readable_missing(
    verdicts: list[Any],
    results: list[Any],
    missing_information: list[str],
    limit: int = 20,
) -> list[dict[str, str]]:
    """User-facing notes: unconfirmed claims first, then research gaps.

    Each item is {"subject", "text", "worker"}. The input list is verification's
    control summary; per-claim notes in it are regrouped by claim.
    """
    notes: list[dict[str, str]] = []
    claim_lines: set[str] = set()
    for verdict in verdicts:
        lines = [line for line in (getattr(verdict, "missing_information", None) or []) if line]
        claim_lines.update(lines)
        if not lines or _worker_value(getattr(verdict, "verification_status", "")) == "verified":
            continue
        notes.append({
            "subject": _short(getattr(verdict, "statement", "") or "Claim"),
            "text": claim_note(getattr(verdict, "statement", ""), lines),
            "worker": _worker_value(getattr(verdict, "worker", "")),
        })

    gap_owner: dict[str, str] = {}
    for result in results or []:
        for gap in getattr(result, "gaps", None) or []:
            gap_owner.setdefault(gap, _worker_value(getattr(result, "worker", "")))

    for line in missing_information or []:
        if not line or line in claim_lines:
            continue
        worker = gap_owner.get(line, "")
        notes.append({**gap_note(line, worker), "worker": worker})

    seen: set[tuple[str, str]] = set()
    unique: list[dict[str, str]] = []
    for note in notes:
        key = (note["subject"], note["text"])
        if note["text"] and key not in seen:
            seen.add(key)
            unique.append(note)
    return unique[:limit]
