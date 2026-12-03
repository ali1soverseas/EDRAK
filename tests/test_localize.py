"""Arabic for a brief is stored in the background. A read only uses that cache."""

from __future__ import annotations

import asyncio
import hashlib
import re

from edrak.db.connection import get_db
from edrak.exports.brief import to_markdown
from edrak.i18n.localize import (
    _mark_rtl,
    drain_translations,
    fill_arabic,
    localize_generated,
    remember_translation,
    schedule_brief_translation,
    search_sources,
)
from edrak.i18n.phrases import annotate_run, classify_alert, classify_warning


def _run(research_db_path, story):
    async def go():
        async with get_db() as db:
            return await story(db)

    return asyncio.run(go())


def test_english_stays_english_until_a_pair_is_stored(research_db_path):
    payload = {"title": "Market is opening", "summary": "Demand is growing in the region."}

    out = _run(research_db_path, lambda db: localize_generated(db, payload, "en"))
    arabic = _run(research_db_path, lambda db: localize_generated(db, payload, "ar"))

    assert out == payload
    assert arabic == payload


def _model_arabic(text: str) -> str:
    return f"ع:{text}"


def test_arabic_translates_prose_once_and_skips_the_rest(research_db_path):
    alert = {
        "title": "Competitor cut prices",
        "statement": "Competitor cut prices",
        "why_it_matters": "A competitor intelligence finding added since the last run.",
        "what_changed": "Before: Competitor cut prices",
    }
    classify_alert(alert)
    view = annotate_run({
        "events": [
            {"message": "The brief is ready.", "kind": "status"},
            {"message": "No evidence found. No matching evidence was found.", "kind": "gap"},
            {"message": "No evidence found. Prices were not published.", "kind": "gap"},
            {"message": "Workers should look at pricing again.", "kind": "replan"},
        ],
        "tasks": [],
    })
    payload = {
        "title": "Market is opening",
        "summary": "Demand is growing in the region.",
        "excerpt": "Leave this quote in English.",
        "codes": [{"title": "abcdef0123456789abcdef"}],
        "messages": [
            {"role": "user", "content": "What should we do next?"},
            {"role": "assistant", "content": "The market is opening."},
        ],
        "decision": {
            "decision_id": "d1",
            "recorded_at": "2026-01-01T00:00:00Z",
            "option_label": "Wait",
            "rationale": "I chose this myself.",
        },
        "source": {"text": "A quoted passage.", "excerpt": "A quoted passage.", "source_url": "https://example.com/a"},
        "claim": {"statement": "A verified claim about pricing."},
        "alert": alert,
        "run": view,
    }

    prose = [
        "Market is opening",
        "Demand is growing in the region.",
        "The market is opening.",
        "A verified claim about pricing.",
        "Competitor cut prices",
        "Prices were not published.",
        "Workers should look at pricing again.",
    ]
    drain_translations()
    for text in prose:
        remember_translation(text, _model_arabic(text))

    async def once(db):
        await fill_arabic(db, payload)
        return await localize_generated(db, payload, "ar")

    first = _run(research_db_path, once)
    second = _run(research_db_path, once)

    assert first["run"]["events"][0]["message"] == "The brief is ready."
    assert first["run"]["events"][1]["message"] == "No evidence found. No matching evidence was found."

    assert first["title"] == _mark_rtl("ع:Market is opening")
    assert first["messages"][0]["content"] == "What should we do next?"
    assert first["messages"][1]["content"] == _mark_rtl("ع:The market is opening.")
    assert first["decision"]["rationale"] == "I chose this myself."
    assert first["claim"]["statement"] == _mark_rtl("ع:A verified claim about pricing.")
    assert first["alert"]["title"] == _mark_rtl("ع:Competitor cut prices")
    assert first["alert"]["why_key"] == "alert.sinceLastRun"
    assert first["alert"]["what_key"] == "alert.before"
    assert first["alert"]["why_it_matters"].startswith("A competitor")
    assert first["run"]["events"][0]["message_key"] == "run.briefReady"
    assert first["run"]["events"][0]["message"] == "The brief is ready."
    assert first["run"]["events"][1]["message_key"] == "run.noEvidenceNone"
    assert first["run"]["events"][2]["message_params"]["reason"] == _mark_rtl("ع:Prices were not published.")
    assert first["run"]["events"][3]["generated"] is True
    assert first["run"]["events"][3]["message"] == _mark_rtl("ع:Workers should look at pricing again.")
    assert second == first

    async def rows(db):
        cursor = await db.execute("SELECT count(*) FROM text_translations")
        return (await cursor.fetchone())[0]

    assert _run(research_db_path, rows) == len(prose)


def test_a_changed_sentence_is_a_new_cache_row(research_db_path):
    drain_translations()
    remember_translation("Market is opening", "ع:Market is opening")
    remember_translation("Market is opening now", "ع:Market is opening now")

    async def story(db):
        await fill_arabic(db, {"title": "Market is opening now"})
        return await localize_generated(db, {"title": "Market is opening now"}, "ar")

    out = _run(research_db_path, story)

    assert out["title"] == _mark_rtl("ع:Market is opening now")

    async def rows(db):
        cursor = await db.execute("SELECT translated_text FROM text_translations")
        return [row[0] for row in await cursor.fetchall()]

    stored = _run(research_db_path, rows)
    assert stored == ["ع:Market is opening", "ع:Market is opening now"]
    assert all(not text.startswith("\u061c") for text in stored)


def test_a_blank_translation_keeps_the_english(research_db_path):
    drain_translations()
    remember_translation("Market is opening", "")

    async def story(db):
        await fill_arabic(db, {"title": "Market is opening"})
        return await localize_generated(db, {"title": "Market is opening"}, "ar")

    out = _run(research_db_path, story)

    assert out["title"] == "Market is opening"

    async def rows(db):
        cursor = await db.execute("SELECT count(*) FROM text_translations")
        return (await cursor.fetchone())[0]

    assert _run(research_db_path, rows) == 0


def test_fixed_warning_and_search_use_the_dictionary_and_the_cache(research_db_path):
    warning = classify_warning("2 link(s) were ignored because they were not valid.")
    assert warning["key"] == "import.linksIgnored"
    assert warning["params"] == {"n": "2"}

    drain_translations()
    remember_translation("Market is opening", "ع:Market is opening")
    _run(research_db_path, lambda db: fill_arabic(db, {"title": "Market is opening"}))

    async def found(db):
        return await search_sources(db, "%ع:Market%")

    assert _run(research_db_path, found) == ["Market is opening"]


def test_brief_fields_and_heavy_trees(research_db_path):
    payload = {
        "analysis_title": "Entry into Riyadh",
        "title": "Market is opening",
        "why_it_matters": "Pricing pressure is rising.",
        "trade_offs": ["Less coverage", "More cost"],
        "what_we_would_do": ["Pilot in one city"],
        "cost_of_waiting": "Share erodes.",
        "definition": "List price for the mid tier.",
        "subtitle": "Our figures next to each competitor.",
        "framing": "Frame each option as a response.",
        "collapsed_reason": "No figure could be found and checked for this question.",
        "collapsed_reason_key": "brief.metricsEmpty",
        "orchestration": {"results": [{"findings": [{"statement": "Buried worker prose."}]}]},
        "request": {"company_profile": {"name": "NVIDIA", "competitors": ["Fawry"]}},
        "signal": "NVIDIA and Fawry both cut mid-tier prices.",
    }

    prose = [
        "Entry into Riyadh",
        "Market is opening",
        "Pricing pressure is rising.",
        "Less coverage",
        "More cost",
        "Pilot in one city",
        "Share erodes.",
        "List price for the mid tier.",
        "Our figures next to each competitor.",
        "Frame each option as a response.",
        "NVIDIA and Fawry both cut mid-tier prices.",
    ]
    drain_translations()
    for text in prose:
        remember_translation(text, _model_arabic(text))

    async def story(db):
        await fill_arabic(db, payload)
        return await localize_generated(db, payload, "ar")

    out = _run(research_db_path, story)

    assert out["analysis_title"] == _mark_rtl("ع:Entry into Riyadh")
    assert out["why_it_matters"] == _mark_rtl("ع:Pricing pressure is rising.")
    assert out["trade_offs"] == [_mark_rtl("ع:Less coverage"), _mark_rtl("ع:More cost")]
    assert out["what_we_would_do"] == [_mark_rtl("ع:Pilot in one city")]
    assert out["cost_of_waiting"] == _mark_rtl("ع:Share erodes.")
    assert out["definition"] == _mark_rtl("ع:List price for the mid tier.")
    assert out["subtitle"].startswith(_mark_rtl("ع:"))
    assert out["framing"].startswith(_mark_rtl("ع:"))
    assert out["collapsed_reason"] == "No figure could be found and checked for this question."
    assert out["orchestration"]["results"][0]["findings"][0]["statement"] == "Buried worker prose."
    assert "NVIDIA" in out["signal"]
    assert "Fawry" in out["signal"]
    assert out["signal"].startswith(_mark_rtl("ع:"))


def test_a_saved_brief_translates_after_the_caller_returns(research_db_path):
    drain_translations()
    remember_translation("Market is opening", "ع:Market is opening")

    async def story(db):
        task = schedule_brief_translation({"title": "Market is opening"})
        await task
        return await localize_generated(db, {"title": "Market is opening"}, "ar")

    out = _run(research_db_path, story)

    assert out["title"] == _mark_rtl("ع:Market is opening")


def test_card_fields_are_translated_and_buried_verification_text_is_not(research_db_path):
    payload = {
        "slots": {"rows": [{"label": "H100 list price"}]},
        "options": [{"guardrail": "Stay inside the residency rules."}],
        "verification": {
            "control_summary": {
                "missing_information": ["No GPU supply figure."],
                "conflicts": ["Two prices for the same GPU."],
            },
            "findings": [{"statement": "Do not translate this buried note."}],
        },
    }

    prose = [
        "H100 list price",
        "Stay inside the residency rules.",
        "No GPU supply figure.",
        "Two prices for the same GPU.",
    ]
    drain_translations()
    for text in prose:
        remember_translation(text, _model_arabic(text))

    async def story(db):
        await fill_arabic(db, payload)
        return await localize_generated(db, payload, "ar")

    out = _run(research_db_path, story)

    assert out["slots"]["rows"][0]["label"].startswith(_mark_rtl("ع:"))
    assert "H100" in out["slots"]["rows"][0]["label"]
    assert out["options"][0]["guardrail"].startswith(_mark_rtl("ع:"))
    assert out["verification"]["control_summary"]["missing_information"][0].startswith(_mark_rtl("ع:"))
    assert "GPU" in out["verification"]["control_summary"]["missing_information"][0]
    assert "GPU" in out["verification"]["control_summary"]["conflicts"][0]
    assert out["verification"]["findings"][0]["statement"] == "Do not translate this buried note."


def test_articles_are_not_left_in_english(research_db_path):
    source = "The market is opening. A competitor cut a price."
    arabic = "السوق ينفتح. منافس خفّض سعراً."
    drain_translations()
    remember_translation(source, arabic)

    async def story(db):
        await fill_arabic(db, {"title": source})
        return await localize_generated(db, {"title": source}, "ar")

    out = _run(research_db_path, story)["title"]

    assert "ال" not in out or "ينفتح" in out
    assert not re.search(r"\b(?:the|an|a)\b", out)
    assert "ألف" not in out
    assert out == _mark_rtl("ع:" + arabic)


def test_gpu_stays_untranslated_and_a_bad_cache_row_is_not_reused(research_db_path):
    source = "Buy a GPU this quarter."
    drain_translations()
    remember_translation(source, "اشتر هذا الربع.")

    async def story(db):
        await db.execute(
            "INSERT INTO text_translations (source_hash, target_lang, source_text, translated_text) VALUES (?, 'ar', ?, ?)",
            (hashlib.sha256(source.encode()).hexdigest(), source, "اشتر هذا الربع."),
        )
        await db.commit()
        before = await localize_generated(db, {"signal": source}, "ar")
        remember_translation(source, "ع:" + source)
        await fill_arabic(db, {"signal": source})
        after = await localize_generated(db, {"signal": source}, "ar")
        return before, after

    before, after = _run(research_db_path, story)

    assert before["signal"] == source
    assert after["signal"].startswith(_mark_rtl("ع:"))
    assert "GPU" in after["signal"]
    assert "اشتر هذا الربع" not in after["signal"]


def test_a_word_that_starts_with_a_capital_stays_english(research_db_path):
    source = "Demand from Intel and Blackwell stayed firm."
    drain_translations()
    remember_translation(source, "الطلب ظل ثابتاً.")
    remember_translation(source, "الطلب من Intel و Blackwell ظل ثابتاً.")

    async def story(db):
        await fill_arabic(db, {"signal": source})
        return await localize_generated(db, {"signal": source}, "ar")

    out = _run(research_db_path, story)["signal"]

    assert out.startswith(_mark_rtl("ع:"))
    assert "Intel" in out and "Blackwell" in out


def test_a_cross_signal_pair_is_what_an_arabic_read_returns(research_db_path):
    from edrak.briefing.build import _signals

    drain_translations()
    view = _signals({"signals": [{
        "signal_id": "s1",
        "title": "NVIDIA leads ethernet",
        "title_ar": "NVIDIA تتصدر الإيثرنت",
        "signal": "NVIDIA holds the switch share.",
        "signal_ar": "NVIDIA تحتفظ بحصة المحولات.",
        "interpretation": "Open standards come later.",
        "interpretation_ar": "المعايير المفتوحة تأتي لاحقاً.",
    }]})

    async def story(db):
        await fill_arabic(db, {"signals_view": view})
        return await localize_generated(db, {"signals_view": view}, "ar", fill=False)

    out = _run(research_db_path, story)

    assert out["signals_view"][0]["title"] == _mark_rtl("ع:NVIDIA تتصدر الإيثرنت")
    assert "NVIDIA" in out["signals_view"][0]["signal"]


def test_export_heading_follows_the_page_language():
    doc = {"title": "Market is opening", "brief_no": 4, "summary": {"found": [{"t": "text", "text": "Demand is growing."}]}}
    english = to_markdown(doc).decode()
    arabic = to_markdown(doc, lang="ar").decode()
    assert "## Summary" in english
    assert "Evidence status:" in english
    assert "## الملخص" in arabic
    assert "حالة الأدلة:" in arabic
    assert "الموجز 0004:" in arabic
