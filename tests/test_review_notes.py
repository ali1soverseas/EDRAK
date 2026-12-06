"""The review checkpoint's plain-language "still missing" notes."""

from types import SimpleNamespace

from edrak.orchestration.review_notes import claim_note, gap_note, readable_missing


def _verdict(statement, notes, status="insufficient", worker="competitor_intelligence"):
    return SimpleNamespace(
        statement=statement,
        missing_information=notes,
        verification_status=SimpleNamespace(value=status),
        worker=SimpleNamespace(value=worker),
    )


def test_figures_and_details_become_one_sentence_per_claim():
    assert claim_note("x", [
        "Claim quantity 4.99 is not in the saved source.",
        "Claim includes details that are not in the saved source: $4.99 a month",
    ]) == "Not confirmed: the saved source does not mention $4.99 a month."
    assert claim_note("x", [
        "Claim quantity 2027 is not in the saved source.",
        "Claim quantity 2026 is not in the saved source.",
        "Claim includes details that are not in the saved source: 2027",
    ]) == "Not confirmed: the saved source does not mention 2026 or 2027."
    assert claim_note("x", ["No evidence was attached to the claim.", "Claim quantity 240 is not in the saved source."]) == (
        "No source is attached to this claim, so it cannot be checked."
    )


def test_notes_are_grouped_by_claim_and_gaps_keep_their_worker():
    verdicts = [
        _verdict(
            "Google Cloud: Google AI Pro costs $19.99 a month in the US; AI Plus costs $4.99 a month.",
            [
                "Claim quantity 4.99 is not in the saved source.",
                "Claim includes details that are not in the saved source: $4.99 a month",
            ],
        ),
        _verdict("A verified claim.", ["Worker confidence below 40%."], status="verified"),
    ]
    results = [SimpleNamespace(worker=SimpleNamespace(value="customer_trends"),
                               gaps=["4 item(s) in 'ar'; at least 10 are needed"])]
    raw = [
        "Claim quantity 4.99 is not in the saved source.",
        "Claim includes details that are not in the saved source: $4.99 a month",
        "Worker confidence below 40%.",
        "4 item(s) in 'ar'; at least 10 are needed",
        "[AMD] List price of each paid plan, per seat per month unless stated. (price_per_tier)",
        "No supported fact for: Identify data-residency rules for AI assistants. (Middle East)",
    ]
    notes = readable_missing(verdicts, results, raw)
    assert [(n["subject"], n["text"]) for n in notes] == [
        ("Google Cloud: Google AI Pro costs $19.99 a month in the US; AI Plus costs $4.99 a month.",
         "Not confirmed: the saved source does not mention $4.99 a month."),
        ("Customer trends", "Only 4 Arabic posts were found; at least 10 are needed for a reliable read."),
        ("AMD", "Not found: list price of each paid plan, per seat per month unless stated."),
        ("Middle East", "No reliable source was found to identify data-residency rules for AI assistants."),
    ]
    assert notes[0]["worker"] == "competitor_intelligence"
    assert notes[1]["worker"] == "customer_trends"


def test_unknown_gap_wording_passes_through_as_a_sentence():
    assert gap_note("pricing for a potential AI assistant offering is not stated") == {
        "subject": "",
        "text": "Pricing for a potential AI assistant offering is not stated.",
    }
    assert gap_note(
        "the demand branch reported an error: the branch did not finish in 72.5 s; providers: x",
        "customer_trends",
    )["text"] == "The demand search timed out after 72.5 seconds."
