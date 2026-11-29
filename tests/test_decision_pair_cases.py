"""Every criteria pair produces the emphasis the decision agent should be given.

These cases do not call a model. The runner in scripts/run_decision_pair_cases.py
sends the same saved cross-signal through the decision agent once per case.
"""

from edrak.DecisionAnalysis.nodes import build_decision_analysis_user_prompt
from edrak.DecisionAnalysis.options import _prompt
from edrak.DecisionAnalysis.pair_cases import KINDS, build_cases, pairs
from edrak.DecisionAnalysis.personalization import CRITERIA, RELATION_BY_ID, RELATIONS


def _context(emphasis: str) -> dict:
    return {
        "business_goal": "determine if entering the UAE AI compute market is advisable",
        "business_request": {
            "company_profile": {"name": "NVIDIA"},
            "business_context": {"use_case": "competitive_intelligence"},
        },
        "decision_questions": ["How should NVIDIA time its entry?"],
        "signals": [],
        "cross_signal": {},
        "analysis_emphasis": emphasis,
    }


def test_every_defined_pair_has_three_cases():
    cases = build_cases()
    assert len(pairs()) == len(RELATIONS)
    assert len(cases) == len(RELATIONS) * len(KINDS)
    assert len({case["id"] for case in cases}) == len(cases)


def test_each_pair_focuses_on_both_criteria_with_the_stronger_one_first():
    by_kind = {}
    for case in build_cases():
        by_kind.setdefault(case["relation"], {})[case["kind"]] = case
    for relation, kinds in by_kind.items():
        spec = RELATION_BY_ID[relation]
        left, right = kinds["together"]["pair"]
        sentence = f"Focus on {CRITERIA[left]['label']}, {CRITERIA[right]['label']}."
        assert kinds["together"]["label"] == spec["label"]
        for kind in KINDS:
            preference = kinds[kind]["preference"]
            assert preference["status"] == "applied"
            assert preference["criteria"] == [left, right]
            assert kinds[kind]["emphasis"] == sentence
            assert preference["scores"][left] >= preference["scores"][right]


def test_each_emphasis_is_what_both_decision_prompts_receive():
    for case in build_cases():
        context = _context(case["emphasis"])
        assert case["emphasis"] in build_decision_analysis_user_prompt(context)
        assert case["emphasis"] in _prompt(context)
        assert "past decisions" not in case["emphasis"].lower()
