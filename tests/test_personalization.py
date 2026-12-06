"""Decision tags and the emphasis they produce. No model calls."""

import json

from edrak.DecisionAnalysis.nodes import build_decision_analysis_user_prompt
from edrak.DecisionAnalysis.options import _prompt, problems, DraftOption, DraftOpportunity, DraftRisk
from edrak.DecisionAnalysis.personalization import CRITERIA, emphasis_text, infer_preference, note_text, tag_decision

NEW_ASPECTS = ("scale", "differentiation", "reversibility", "compliance", "revenue", "customer", "partnership", "talent")


def _option(key, title, thesis="", trade_offs=(), opportunities=()):
    return {"key": key, "title": title, "description": thesis, "trade_offs": list(trade_offs),
            "opportunities": [{"text": item} for item in opportunities]}


def _row(criterion, *, reason=False, title="Buy the tool"):
    tags = {"version": 1, "option": [] if reason else [criterion], "reason": [criterion] if reason else []}
    return {"id": f"{criterion}-{reason}-{title}", "title": title, "option_label": "A", "preference_tags": json.dumps(tags)}


def test_the_chosen_option_is_tagged_only_where_it_differs():
    options = [
        _option("A", "Launch fast", "Ship with a partner this quarter", opportunities=["Reach the market sooner"]),
        _option("B", "Build in-house", "Staff a team and keep ownership", opportunities=["Long-term control"]),
        _option("C", "Wait", "Close the evidence gap before committing"),
    ]
    tags = tag_decision(options, "A", None)
    assert tags["option"] == ["speed"] and tags["reason"] == []

    # A cost line in a trade-off is what the option gives up, not a preference.
    costly = _option("A", "Launch fast", trade_offs=["Higher upfront cost"])
    assert "cost" not in tag_decision([costly, options[1]], "A", None)["option"]

    # Every option mentions speed, so choosing one does not reveal a speed preference.
    shared = [_option(key, "Fast launch", "Ship quickly") for key in ("A", "B")]
    assert tag_decision(shared, "A", None)["option"] == []


def test_a_typed_reason_is_stronger_and_an_empty_reason_adds_nothing():
    options = [_option("A", "Hold position"), _option("B", "Match price")]
    assert tag_decision(options, "A", "We need this live before the deadline")["reason"] == ["speed"]
    assert tag_decision(options, "A", None)["reason"] == []
    assert tag_decision(options, "A", "   ")["reason"] == []


def test_inference_needs_two_decisions_and_names_a_split():
    assert infer_preference([])["status"] == "none"
    assert infer_preference([_row("speed")])["status"] == "none"
    applied = infer_preference([_row("speed", title="Portal"), _row("speed", title="Billing"), _row("cost", title="Once")])
    assert applied["status"] == "applied" and applied["criteria"] == ["speed"]
    assert applied["scores"]["speed"] == 2 and applied["scores"]["cost"] == 1
    assert [item["title"] for item in applied["decisions"]] == ["Portal", "Billing"]

    split = infer_preference([_row("speed"), _row("speed", title="Other"), _row("cost"), _row("cost", title="Again")])
    assert split["status"] == "applied" and split["criteria"] == ["speed", "cost"]

    # One stated reason outweighs one option tag, but still needs a second decision.
    weighted = infer_preference([_row("speed", reason=True), _row("cost"), _row("speed", title="Second")])
    assert weighted["status"] == "applied" and weighted["criteria"] == ["speed"]


def test_emphasis_reaches_both_prompts_only_when_history_applies():
    assert emphasis_text({"status": "none"}) is None
    assert emphasis_text(None) is None
    speed = emphasis_text({"status": "applied", "criterion": "speed"})
    assert speed == "Focus on implementation time."
    context = {"business_goal": "Choose a billing approach", "business_request": {}, "decision_questions": ["Build or buy?"],
               "signals": [], "cross_signal": {}}
    assert "analysis_emphasis" not in build_decision_analysis_user_prompt(context)
    assert "Focus on" in build_decision_analysis_user_prompt({**context, "analysis_emphasis": speed})
    bare = {"business_goal": "Choose a billing approach", "business_request": {}, "signals": []}
    assert "ANALYSIS EMPHASIS" not in _prompt(bare)
    assert "ANALYSIS EMPHASIS" in _prompt({**bare, "analysis_emphasis": speed})
    assert note_text({"status": "applied", "criterion": "speed", "decisions": [{"title": "Portal"}]}) == (
        "This analysis looks more closely at implementation time, based on earlier decisions: Portal."
    )


def test_one_decision_keeps_every_aspect_it_matches():
    options = [
        _option("A", "Launch fast and cheap", "Ship sooner on a lower budget", opportunities=["A cheaper operating cost"]),
        _option("B", "Hold", "Keep the current offer"),
    ]
    tags = tag_decision(options, "A", "We need this before the deadline and it has to stay compliant")
    assert tags["option"] == ["speed", "cost"]
    assert tags["reason"] == ["speed", "compliance"]


def test_an_arabic_reason_is_translated_and_the_option_stays_english():
    seen = []

    def translate(text):
        seen.append(text)
        return "We need this before the deadline and it has to stay compliant"

    options = [_option("A", "Hold position"), _option("B", "Match price")]
    tags = tag_decision(options, "A", "نحتاج هذا قبل الموعد ويجب أن يبقى متوافقاً", translate=translate)
    assert seen == ["نحتاج هذا قبل الموعد ويجب أن يبقى متوافقاً"]
    assert tags["reason"] == ["speed", "compliance"]
    assert tag_decision(options, "A", "We need this live before the deadline", translate=lambda text: seen.append(text))["reason"] == ["speed"]
    assert seen == ["نحتاج هذا قبل الموعد ويجب أن يبقى متوافقاً"]


def _tagged(option, reason=(), title="Buy the tool"):
    tags = {"version": 2, "option": list(option), "reason": list(reason)}
    return {"id": title, "title": title, "option_label": "A", "preference_tags": json.dumps(tags), "recorded_at": title}


def test_the_same_decisions_name_both_tags_with_the_stronger_one_first():
    rows = [
        _tagged(["speed", "cost"], ["speed"], "Portal"),
        _tagged(["speed", "cost"], ["speed"], "Billing"),
    ]
    applied = infer_preference(rows)
    assert applied["status"] == "applied" and applied["criteria"] == ["speed", "cost"]
    assert applied["scores"]["speed"] == 4 and applied["scores"]["cost"] == 2
    sentence = emphasis_text(applied)
    assert sentence == "Focus on implementation time, total cost."
    context = {"business_goal": "Choose a billing approach", "business_request": {}, "decision_questions": ["Build or buy?"],
               "signals": [], "cross_signal": {}}
    assert "Focus on" in build_decision_analysis_user_prompt({**context, "analysis_emphasis": sentence})
    assert "ANALYSIS EMPHASIS" in _prompt({"business_goal": "Choose a billing approach", "business_request": {}, "signals": [], "analysis_emphasis": sentence})
    assert note_text(applied) == (
        "This analysis looks more closely at implementation time and total cost, based on earlier decisions: Portal, Billing."
    )


def test_a_split_across_decisions_focuses_on_both():
    split = infer_preference([_row("speed"), _row("speed", title="Other"), _row("cost"), _row("cost", title="Again")])
    assert split["status"] == "applied" and split["criteria"] == ["speed", "cost"]
    assert emphasis_text(split) == "Focus on implementation time, total cost."


def test_a_weaker_aspect_on_other_decisions_leaves_the_leader():
    applied = infer_preference([
        _row("speed"), _row("speed", title="Second"), _row("speed", title="Third"), _row("cost", title="Once"),
    ])
    assert applied["status"] == "applied" and applied["criteria"] == ["speed"]
    assert applied["scores"]["cost"] == 1


def test_the_focus_keeps_the_top_k_scored_tags():
    rows = [
        _row("speed", reason=True, title="S1"),
        _row("speed", reason=True, title="S2"),
        _row("cost", title="C1"),
        _row("cost", title="C2"),
        _row("quality", title="Q1"),
        _row("quality", title="Q2"),
        _row("risk", title="R1"),
        _row("risk", title="R2"),
        _row("scale", title="Once"),
    ]
    preference = infer_preference(rows)
    assert preference["criteria"] == ["speed", "cost", "quality"]
    assert preference["scores"]["scale"] == 1
    assert emphasis_text(preference) == "Focus on implementation time, total cost, quality."
    assert note_text(preference).startswith(
        "This analysis looks more closely at implementation time, total cost, and quality"
    )
    assert infer_preference(rows, focus_k=2)["criteria"] == ["speed", "cost"]
    assert infer_preference(rows, focus_k=1)["criteria"] == ["speed"]


def test_an_aspect_must_clear_the_bar_by_score_or_count():
    assert infer_preference([_row("speed")], aspect_bar=2)["status"] == "none"
    assert infer_preference([_row("speed", reason=True)], aspect_bar=2)["criteria"] == ["speed"]
    assert infer_preference([_row("speed"), _row("speed", title="Billing")], aspect_bar=2)["criteria"] == ["speed"]


def test_select_relevant_keeps_the_closest_and_stops_when_too_few_pass():
    from edrak.DecisionAnalysis.personalization import select_relevant

    vectors = {
        "uae": [1.0, 0.0],
        "close": [0.95, 0.05],
        "mid": [0.8, 0.6],
        "far": [0.0, 1.0],
    }

    def embed(texts):
        out = []
        for text in texts:
            key = next((name for name in vectors if name in text), "uae")
            out.append(vectors[key])
        return out

    request = {"goal": "uae market entry", "business_context": {"markets": ["uae"]}}
    rows = [
        {"id": "1", "title": "far billing", "question": "far", "recorded_at": "2026-03-01", "preference_tags": "{}"},
        {"id": "2", "title": "close entry", "question": "close", "recorded_at": "2026-01-01", "preference_tags": "{}"},
        {"id": "3", "title": "mid entry", "question": "mid", "recorded_at": "2026-02-01", "preference_tags": "{}"},
        {"id": "4", "title": "closer entry", "question": "close", "recorded_at": "2026-04-01", "preference_tags": "{}"},
    ]
    kept = select_relevant(rows, request, k=2, threshold=0.7, min_matches=2, embed=embed)
    assert [row["id"] for row in kept] == ["4", "2"]
    assert select_relevant(rows[:1], request, k=2, threshold=0.7, min_matches=2, embed=embed) == []
    assert infer_preference(select_relevant(rows[:1], request, k=2, threshold=0.7, min_matches=2, embed=embed))["status"] == "none"


def test_each_new_aspect_is_examined_on_its_own():
    for criterion in NEW_ASPECTS:
        rows = [
            _row(criterion, title=f"{criterion} first"),
            _row(criterion, title=f"{criterion} second"),
        ]
        preference = infer_preference(rows)
        assert preference["status"] == "applied" and preference["criteria"] == [criterion]
        assert emphasis_text(preference) == f"Focus on {CRITERIA[criterion]['label']}."


def test_an_option_that_mentions_the_preference_is_rejected():
    left = DraftOption(title="Hold price", thesis="Lead on integrations", supporting_signal_ids=["s1"],
                       opportunities=[DraftOpportunity(text="Win mid-market")], risks=[DraftRisk(text="A slow start")],
                       would_change_if="Fawry price per tier turns out lower")
    right = DraftOption(title="Wait", thesis="Your preference is to wait", supporting_signal_ids=["s1"],
                        opportunities=[DraftOpportunity(text="Avoid a wrong bet")], risks=[DraftRisk(text="A rival moves first")],
                        would_change_if="A verified integration cost appears")
    assert any("ranks" in item for item in problems([left, right], {"s1"}, set()))


def test_keywords_match_whole_words_and_skip_negation():
    from edrak.DecisionAnalysis.personalization import _hits

    def found(text):
        return {criterion for criterion, count in _hits(text).items() if count}

    assert found("android breakfast costume undoubtedly") == set()
    assert found("a low-cost path with lower costs") == {"cost"}
    assert found("the cheapest route") == {"cost"} and found("a faster launch") == {"speed"}
    assert found("this was not urgent") == set()
    assert found("we didn't pick it for cost") == set()
    # Negation stops at the clause: "not cheap, but fast" still says speed.
    assert found("not cheap, but fast") == {"speed"}
    # "no lock-in" states the criterion; it is not a negation.
    assert found("no lock-in") == {"reversibility"}


def test_option_tags_compare_density_and_need_an_alternative():
    short = _option("A", "Ship fast")
    long_other = _option("B", "Plan", " ".join(["steady work"] * 20) + " then move fast and quickly")
    # A mentions speed once in 2 words; B twice in 46: A stresses speed more.
    assert tag_decision([short, long_other], "A", None)["option"] == ["speed"]
    assert tag_decision([long_other, short], "B", None)["option"] == []
    # With no alternative there is nothing to compare against.
    assert tag_decision([short], "A", None)["option"] == []


def test_a_criterion_the_brief_already_focused_on_counts_for_less():
    options = [_option("A", "Launch fast"), _option("B", "Build in-house")]
    tags = tag_decision(options, "A", None, emphasized=["speed", "unknown"])
    assert tags["option"] == ["speed"] and tags["emphasized"] == ["speed"]
    rows = [
        {"id": "1", "title": "One", "option_label": "A", "preference_tags": json.dumps(tags)},
        {"id": "2", "title": "Two", "option_label": "A", "preference_tags": json.dumps({"version": 3, "option": ["cost"], "reason": []})},
    ]
    preference = infer_preference(rows, aspect_bar=1)
    assert preference["scores"] == {"cost": 1.0, "speed": 0.5}
    # Both are carried by one decision; the emphasized one ranks second.
    assert preference["criteria"] == ["cost", "speed"]


def test_older_decisions_fade_and_ties_go_to_more_decisions():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 6, tzinfo=timezone.utc)

    def dated(criterion, when, title):
        return {**_row(criterion, title=title), "recorded_at": when}

    rows = [
        dated("speed", "2026-12-01T00:00:00Z", "Recent"),
        dated("speed", "2026-11-30T00:00:00Z", "Recent too"),
        dated("cost", "2025-12-06T00:00:00Z", "Old"),
        dated("cost", "2025-12-01T00:00:00Z", "Old too"),
    ]
    faded = infer_preference(rows, half_life_days=180, now=now)
    assert faded["criteria"][0] == "speed"
    assert faded["scores"]["cost"] < 0.5 < faded["scores"]["speed"]
    # Without decay both score 2; ties fall to the more recent criterion.
    assert infer_preference(rows, now=now)["criteria"] == ["speed", "cost"]


def test_the_note_names_three_decisions_and_counts_the_rest():
    rows = [_row("speed", title=f"D{i}") for i in range(5)]
    assert note_text(infer_preference(rows)).endswith("based on earlier decisions: D0, D1, D2 and 2 more.")


def test_embeddings_are_cached_by_text(monkeypatch):
    from edrak.DecisionAnalysis import personalization

    calls = []

    def fake(texts):
        calls.append(list(texts))
        return [[float(len(text)), 1.0] for text in texts]

    monkeypatch.setattr(personalization, "_EMBEDDER", fake)
    monkeypatch.setattr(personalization, "_EMBED_CACHE", personalization.OrderedDict())
    assert personalization.embed_texts(["aa", "b"]) == [[2.0, 1.0], [1.0, 1.0]]
    assert personalization.embed_texts(["b", "ccc", "aa"]) == [[1.0, 1.0], [3.0, 1.0], [2.0, 1.0]]
    assert calls == [["aa", "b"], ["ccc"]]
