"""Arabic for a brief is stored in the background. A read only uses that cache."""

from __future__ import annotations

import asyncio
import re

from edrak.db.connection import get_db
from edrak.exports.brief import to_markdown
from edrak.i18n.localize import (
    drain_translations,
    fill_arabic,
    localize_display,
    localize_generated,
    remember_translation,
    schedule_brief_translation,
    search_sources,
    template_title,
)
from edrak.i18n.phrases import annotate_run, classify_alert, classify_message, classify_review_summary, classify_warning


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
    return f"ترجمة {text}"


def test_hardcoded_worker_lines_use_the_dictionary():
    view = annotate_run({
        "tasks": [{
            "activity": "summarizing findings from retrieved evidence",
            "log": [
                {"text": "planning search queries"},
                {"text": "6 research requirement(s) for 3 competitor(s)"},
                {"text": "skipped: too short or error"},
                {"text": "Connecting to data sources for internal intelligence"},
            ],
        }],
        "events": [],
    })
    task = view["tasks"][0]

    assert task["activity_key"] == "run.log.summarizingEvidence"
    assert task["log"][0]["text_key"] == "run.log.planningSearchQueries"
    assert classify_message(task["log"][1]["text"]) == ("run.log.requirementsFor", {"n": 6, "competitors": 3})
    assert task["log"][2]["text_key"] == "run.log.skippedShort"
    assert task["log"][3]["text_key"] == "run.connecting"
    assert task["log"][3]["params"]["worker_id"] == "internal_intelligence"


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

    assert first["title"] == _model_arabic("Market is opening")
    assert first["messages"][0]["content"] == "What should we do next?"
    assert first["messages"][1]["content"] == _model_arabic("The market is opening.")
    assert first["decision"]["rationale"] == "I chose this myself."
    assert first["claim"]["statement"] == _model_arabic("A verified claim about pricing.")
    assert first["alert"]["title"] == _model_arabic("Competitor cut prices")
    assert first["alert"]["why_key"] == "alert.sinceLastRun"
    assert first["alert"]["what_key"] == "alert.before"
    assert first["alert"]["why_it_matters"].startswith("A competitor")
    assert first["run"]["events"][0]["message_key"] == "run.briefReady"
    assert first["run"]["events"][0]["message"] == "The brief is ready."
    assert first["run"]["events"][1]["message_key"] == "run.noEvidenceNone"
    assert first["run"]["events"][2]["message_params"]["reason"] == _model_arabic("Prices were not published.")
    assert first["run"]["events"][3]["generated"] is True
    assert first["run"]["events"][3]["message"] == _model_arabic("Workers should look at pricing again.")
    assert second == first

    async def rows(db):
        cursor = await db.execute("SELECT count(*) FROM text_translations")
        return (await cursor.fetchone())[0]

    assert _run(research_db_path, rows) == len(prose)


def test_a_changed_sentence_is_a_new_cache_row(research_db_path):
    drain_translations()
    remember_translation("Market is opening", _model_arabic("Market is opening"))
    remember_translation("Market is opening now", _model_arabic("Market is opening now"))

    async def story(db):
        await fill_arabic(db, {"title": "Market is opening now"})
        return await localize_generated(db, {"title": "Market is opening now"}, "ar")

    out = _run(research_db_path, story)

    assert out["title"] == _model_arabic("Market is opening now")

    async def rows(db):
        cursor = await db.execute("SELECT translated_text FROM text_translations")
        return [row[0] for row in await cursor.fetchall()]

    stored = _run(research_db_path, rows)
    assert stored == [_model_arabic("Market is opening"), _model_arabic("Market is opening now")]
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
    remember_translation("Market is opening", _model_arabic("Market is opening"))
    _run(research_db_path, lambda db: fill_arabic(db, {"title": "Market is opening"}))

    async def found(db):
        return await search_sources(db, "%ترجمة Market%")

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

    assert out["analysis_title"] == _model_arabic("Entry into Riyadh")
    assert out["why_it_matters"] == _model_arabic("Pricing pressure is rising.")
    assert out["trade_offs"] == [_model_arabic("Less coverage"), _model_arabic("More cost")]
    assert out["what_we_would_do"] == [_model_arabic("Pilot in one city")]
    assert out["cost_of_waiting"] == _model_arabic("Share erodes.")
    assert out["definition"] == _model_arabic("List price for the mid tier.")
    assert out["subtitle"].startswith("ترجمة ")
    assert out["framing"].startswith("ترجمة ")
    assert out["collapsed_reason"] == "No figure could be found and checked for this question."
    assert out["orchestration"]["results"][0]["findings"][0]["statement"] == "Buried worker prose."
    assert "NVIDIA" in out["signal"]
    assert "Fawry" in out["signal"]
    assert out["signal"].startswith("ترجمة ")


def test_a_saved_brief_translates_after_the_caller_returns(research_db_path):
    drain_translations()
    remember_translation("Market is opening", _model_arabic("Market is opening"))

    async def story(db):
        task = schedule_brief_translation({"title": "Market is opening"})
        await task
        return await localize_generated(db, {"title": "Market is opening"}, "ar")

    out = _run(research_db_path, story)

    assert out["title"] == _model_arabic("Market is opening")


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

    assert out["slots"]["rows"][0]["label"].startswith("ترجمة ")
    assert "H100" in out["slots"]["rows"][0]["label"]
    assert out["options"][0]["guardrail"].startswith("ترجمة ")
    assert out["verification"]["control_summary"]["missing_information"][0].startswith("ترجمة ")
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
    assert out == arabic


def test_a_translation_is_stored_even_when_it_drops_an_english_token(research_db_path):
    source = "Buy a GPU this quarter."
    arabic = "اشتر هذا الربع."
    drain_translations()
    remember_translation(source, arabic)

    async def story(db):
        await fill_arabic(db, {"signal": source})
        return await localize_generated(db, {"signal": source}, "ar", fill=False)

    out = _run(research_db_path, story)["signal"]

    assert out == arabic


def test_a_place_name_may_be_written_in_arabic(research_db_path):
    source = "NVIDIA's Saudi sovereign deal aligns with GCC sovereign AI investment wave"
    arabic = "صفقة NVIDIA السيادية في السعودية تتماشى مع موجة الاستثمار في الذكاء الاصطناعي السيادي بدول مجلس التعاون الخليجي"
    drain_translations()

    async def story(db):
        await localize_generated(db, {"headline": source, "headline_ar": arabic}, "ar")
        return await localize_generated(db, {"headline": source}, "ar", fill=False)

    out = _run(research_db_path, story)["headline"]

    assert out == arabic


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

    assert out["signals_view"][0]["title"] == "NVIDIA تتصدر الإيثرنت"
    assert "NVIDIA" in out["signals_view"][0]["signal"]


def test_list_titles_keep_the_typed_name():
    assert template_title("Expansion into Saudi Arabia") == "التوسع في Saudi Arabia"
    assert template_title("Competitors: NVIDIA, Fawry") == "المنافسون: NVIDIA, Fawry"
    assert template_title("Untitled analysis") == "تحليل بدون عنوان"
    assert template_title("Kanz Pay", "product_launch") == "Kanz Pay"
    assert template_title("Enter the GCC market") is None


def test_a_lens_finding_and_a_gap_use_the_stored_arabic(research_db_path):
    payload = {
        "lenses": [{
            "findings": [{
                "finding": {
                    "statement": "NVIDIA holds 40% share.",
                    "statement_ar": "NVIDIA تحتفظ بحصة 40%.",
                },
            }],
            "result": {
                "findings": [{
                    "statement": "Do not walk this dump.",
                    "statement_ar": "لا تمش هذا التفريغ.",
                }],
            },
        }],
        "gaps": [{
            "text": "No public price for the H100.",
            "text_ar": "لا يوجد سعر علني لجهاز H100.",
        }],
        "old_finding": {"statement": "This finding was saved before Arabic."},
    }

    async def story(db):
        shown = await localize_generated(db, payload, "ar")
        again = await localize_generated(db, {
            "statement": "NVIDIA holds 40% share.",
            "text": "No public price for the H100.",
        }, "ar", fill=False)
        return shown, again

    shown, again = _run(research_db_path, story)
    finding = shown["lenses"][0]["findings"][0]["finding"]["statement"]
    assert finding == "NVIDIA تحتفظ بحصة 40%."
    assert "NVIDIA" in finding
    assert "40%" in finding
    assert shown["lenses"][0]["result"]["findings"][0]["statement"] == "Do not walk this dump."
    assert shown["gaps"][0]["text"] == "لا يوجد سعر علني لجهاز H100."
    assert "H100" in shown["gaps"][0]["text"]
    assert shown["old_finding"]["statement"] == "This finding was saved before Arabic."
    assert again["statement"] == "NVIDIA تحتفظ بحصة 40%."
    assert again["text"] == "لا يوجد سعر علني لجهاز H100."


def test_code_gaps_use_the_dictionary(research_db_path):
    payload = {
        "gaps": [
            {"text": "[AMD] List price of each paid plan, per seat per month unless stated. (price_per_tier)"},
            {"text": "Claim quantity 1.2 is not in the saved source."},
            {"text": "Claim includes details that are not in the saved source: $1.20 per chip-hour for TPU v5e"},
            {"text": "Some evidence comes from synthetic or adapted internal documents, not authentic company records."},
        ],
        "evidence": [{"excerpt": "The H100 costs $2 an hour.", "extracted_fact": "H100 costs $2 an hour."}],
    }

    out = _run(research_db_path, lambda db: localize_generated(db, payload, "ar", fill=False))
    gaps = [item["text"] for item in out["gaps"]]

    assert gaps[0].startswith("[AMD] ")
    assert "price_per_tier" in gaps[0]
    assert "السعر المعلن" in gaps[0]
    assert gaps[1] == "الكمية 1.2 في الادعاء غير موجودة في المصدر المحفوظ."
    assert "$1.20 per chip-hour for TPU v5e" in gaps[2]
    assert gaps[2].startswith("يتضمن الادعاء")
    assert "اصطناعية" in gaps[3]
    assert out["evidence"][0]["excerpt"] == "The H100 costs $2 an hour."
    assert out["evidence"][0]["extracted_fact"] == "H100 costs $2 an hour."


def test_fallback_plan_goals_translate_and_keep_the_question(research_db_path):
    async def story(db):
        return await localize_display(
            db,
            {
                "tasks": [
                    {
                        "goal": "What are the competitors doing? What will NVIDIA launch?",
                        "focus": "Compare competitors' offerings, pricing and positioning from public sources. Focus on the key signals for this decision.",
                    },
                    {"goal": "What is happening in this market?", "focus": "Summarise market trends, demand signals and regulation from news and open data. Focus on demand."},
                    {"goal": "What do customers say and search for?", "focus": ""},
                    {"goal": "What do our own documents say about this? كيف سيبدو إطلاق NVIDIA لهذا العرض، وبماذا سيختلف عما هو موجود؟", "focus": "Read internal documents for capabilities, constraints and prior decisions. Focus on pricing."},
                ]
            },
            "ar",
            keys={"goal", "focus"},
        )

    tasks = _run(research_db_path, story)["tasks"]

    assert tasks[0]["goal"] == "ماذا يفعل المنافسون؟ What will NVIDIA launch?"
    assert tasks[0]["focus"].startswith("قارن عروض المنافسين")
    assert tasks[0]["focus"].endswith("الإشارات الأساسية لهذا القرار.")
    assert tasks[1]["goal"] == "ماذا يحدث في هذا السوق؟"
    assert "demand." in tasks[1]["focus"]
    assert tasks[2]["goal"] == "ماذا يقول العملاء وماذا يبحثون عنه؟"
    assert tasks[3]["goal"].startswith("ماذا تقول وثائقنا عن هذا؟")
    assert "كيف سيبدو إطلاق NVIDIA" in tasks[3]["goal"]
    assert "What do our own documents" not in tasks[3]["goal"]
    assert tasks[3]["focus"].startswith("اقرأ الوثائق الداخلية")
    assert tasks[3]["focus"].endswith("pricing.")


def test_a_live_run_returns_before_the_model_translates(research_db_path, monkeypatch):
    scheduled: list[str] = []
    monkeypatch.setattr("edrak.i18n.localize._schedule_lines", lambda lines, *a, **k: scheduled.extend(lines))

    async def story(db):
        return await localize_display(
            db,
            {"log": [{"text": "Reading a page that has no stored Arabic."}]},
            "ar",
            keys={"text"},
            await_model=False,
        )

    out = _run(research_db_path, story)

    assert out["log"][0]["text"] == "Reading a page that has no stored Arabic."
    assert scheduled == ["Reading a page that has no stored Arabic."]


def test_a_progress_line_uses_the_cache_and_a_keyed_line_stays_english(research_db_path):
    drain_translations()
    remember_translation("Reading the pricing page.", "يقرأ صفحة الأسعار.")

    async def story(db):
        await fill_arabic(db, {"text": "Reading the pricing page."})
        return await localize_display(
            db,
            {
                "activity": "Task queued",
                "activity_key": "run.taskQueued",
                "log": [{"text": "Reading the pricing page."}],
                "goal": "What are the competitors doing?",
            },
            "ar",
            keys={"activity", "text"},
        )

    out = _run(research_db_path, story)

    assert out["activity"] == "Task queued"
    assert out["log"][0]["text"] == "يقرأ صفحة الأسعار."
    assert out["goal"] == "What are the competitors doing?"


def test_a_source_title_uses_a_stored_pair(research_db_path):
    drain_translations()
    remember_translation("NVIDIA pricing page", "صفحة أسعار NVIDIA")

    async def story(db):
        await fill_arabic(db, {"source_title": "NVIDIA pricing page"})
        return await localize_display(
            db,
            {"evidence": [{"source_title": "NVIDIA pricing page", "excerpt": "The H100 costs $2."}]},
            "ar",
            keys={"source_title"},
        )

    out = _run(research_db_path, story)["evidence"][0]

    assert out["source_title"] == "صفحة أسعار NVIDIA"
    assert "ع:" not in out["source_title"]
    assert out["excerpt"] == "The H100 costs $2."


def test_review_summaries_keep_the_numbers():
    key, params = classify_review_summary(
        "12 of 40 findings are evidence-backed; 3 were insufficient and recorded for follow-up."
    )
    assert key == "run.review.partial"
    assert params == {"verified": 12, "total": 40, "insufficient": 3}
    key, params = classify_review_summary("All 6 findings are evidence-backed with no unresolved conflicts.")
    assert key == "run.review.all"
    assert params == {"n": 6}


def test_export_heading_follows_the_page_language():
    doc = {"title": "Market is opening", "brief_no": 4, "summary": {"found": [{"t": "text", "text": "Demand is growing."}]}}
    english = to_markdown(doc).decode()
    arabic = to_markdown(doc, lang="ar").decode()
    assert "## Summary" in english
    assert "Evidence status:" in english
    assert "## الملخص" in arabic
    assert "حالة الأدلة:" in arabic
    assert "الموجز 0004:" in arabic
