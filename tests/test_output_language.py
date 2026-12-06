"""The run language: prose writers follow it, Arabic twins are skipped on English runs,
and a read in the other language translates missing prose once, quotes included."""

from __future__ import annotations

import asyncio

import aiosqlite
import pytest

from edrak.core import llm
from edrak.core.llm import ARABIC_PROSE, SKIP_TWINS, OUTPUT_LANG, _with_language, _with_twin_rule, set_output_language
from edrak.i18n import localize as L


def _texts(messages):
    return [m["content"] if isinstance(m, dict) else getattr(m, "content", m[1] if isinstance(m, tuple) else m) for m in messages]


def test_prose_line_only_on_arabic_runs():
    token = set_output_language("en")
    try:
        assert _with_language([("user", "hi")]) == [("user", "hi")]
        set_output_language("ar-EG")
        out = _with_language([("system", "S"), ("user", "Q")])
        assert out[0] == {"role": "system", "content": ARABIC_PROSE}
        assert out[1:] == [("system", "S"), ("user", "Q")]
        assert _with_language("plain")[1] == {"role": "user", "content": "plain"}
    finally:
        OUTPUT_LANG.reset(token)


def test_twin_fields_are_left_empty_on_english_runs_only():
    token = set_output_language("en")
    try:
        prompt = [{"role": "user", "content": '{"statement": "...", "statement_ar": "..."}'}]
        assert _texts(_with_twin_rule(prompt))[-1] == SKIP_TWINS
        assert _with_twin_rule([{"role": "user", "content": "no twins here"}])[-1]["content"] == "no twins here"
        set_output_language("ar")
        assert _with_twin_rule(prompt) == prompt
    finally:
        OUTPUT_LANG.reset(token)


def test_chat_model_carries_the_prose_flag(monkeypatch):
    for name in ("nvidia_key", "provider_api_key"):
        if hasattr(llm, name):
            monkeypatch.setattr(llm, name, lambda *a, **k: "k")
    assert llm.get_chat_model(prose=True).edrak_prose is True
    assert llm.get_chat_model().edrak_prose is False


async def _db(path):
    db = await aiosqlite.connect(path)
    db.row_factory = aiosqlite.Row
    await db.execute(
        "CREATE TABLE text_translations (source_hash text NOT NULL, target_lang text NOT NULL DEFAULT 'ar', "
        "source_text text NOT NULL, translated_text text NOT NULL, created_at text, PRIMARY KEY (source_hash, target_lang))"
    )
    return db


@pytest.fixture
def fake_model(monkeypatch):
    calls: list[tuple[str, list[str]]] = []

    async def fake(lines, target="ar"):
        calls.append((target, list(lines)))
        return {line: (f"ع {line}" if target == "ar" else f"EN {line}") for line in lines}

    monkeypatch.setattr(L, "_translate_lines", fake)
    return calls


def test_missing_arabic_is_translated_once_then_cached(tmp_path, fake_model):
    brief = {"options": [{"thesis": "Cut the entry price for SMEs"}], "takeaway": "AMD leads on memory per GPU"}

    async def story():
        db = await _db(tmp_path / "t.db")
        first = await L.localize_generated(db, brief, "ar", await_model=True)
        second = await L.localize_generated(db, brief, "ar", await_model=True)
        await db.close()
        return first, second

    first, second = asyncio.run(story())
    assert first["takeaway"] == "ع AMD leads on memory per GPU"
    assert first == second
    assert len(fake_model) == 1  # the second read came from the cache


def test_arabic_brief_read_in_english_is_translated_and_english_is_untouched(tmp_path, fake_model):
    brief = {"summary": "الشركة تتصدر السوق", "takeaway": "Already English"}

    async def story():
        db = await _db(tmp_path / "t.db")
        out = await L.localize_generated(db, brief, "en", await_model=True)
        await db.close()
        return out

    out = asyncio.run(story())
    assert out["summary"] == "EN الشركة تتصدر السوق"
    assert out["takeaway"] == "Already English"
    assert fake_model == [("en", ["الشركة تتصدر السوق"])]


def test_excerpts_are_translated_and_the_original_is_kept(tmp_path, fake_model):
    rows = [{"evidence": {"excerpt": "Revenue grew 59% year over year.", "source_url": "https://x.test"}}]

    async def story():
        db = await _db(tmp_path / "t.db")
        out = await L.localize_excerpts(db, rows, "ar")
        same = await L.localize_excerpts(db, rows, "en")
        await db.close()
        return out, same

    out, same = asyncio.run(story())
    ev = out[0]["evidence"]
    assert ev["excerpt"] == "ع Revenue grew 59% year over year."
    assert ev["excerpt_original"] == "Revenue grew 59% year over year."
    assert same is rows


def test_translate_lines_maps_by_position_and_rejects_a_short_reply(monkeypatch):
    class Reply:
        def __init__(self, items):
            self.items = items

    class Model:
        def __init__(self, items):
            self._items = items

        async def ainvoke(self, _messages):
            from pydantic import BaseModel

            return {"items": self._items}

    monkeypatch.setattr(llm, "get_structured", lambda *a, **k: Model(["أ", "ب"]))
    assert asyncio.run(L._translate_lines(["a", "b"])) == {"a": "أ", "b": "ب"}
    # A miscounted reply is never mapped by guesswork; the chunk is retried one line at a time.
    monkeypatch.setattr(llm, "get_structured", lambda *a, **k: Model(["أ"]))
    assert asyncio.run(L._translate_lines(["c", "d"])) == {"c": "أ", "d": "أ"}
    monkeypatch.setattr(llm, "get_structured", lambda *a, **k: Model([]))
    assert asyncio.run(L._translate_lines(["e", "f"])) == {}
    assert ("ar", "e") in L._FAILED  # not retried on the next read


def test_a_slow_translation_does_not_hold_the_page(tmp_path, monkeypatch):
    stored: list[dict] = []

    async def slow(lines, target="ar"):
        await asyncio.sleep(0.3)
        return {line: f"ع {line}" for line in lines}

    async def late_store(_db, translated, _keys, _target):
        stored.append(translated)

    monkeypatch.setattr(L, "_translate_lines", slow)
    monkeypatch.setattr(L, "READ_DEADLINE_S", 0.05)

    async def story():
        db = await _db(tmp_path / "t.db")
        monkeypatch.setattr(L, "_store_all", late_store)
        import contextlib

        @contextlib.asynccontextmanager
        async def fake_get_db():
            yield db

        monkeypatch.setattr("edrak.db.connection.get_db", fake_get_db)
        out = await L.localize_generated(db, {"takeaway": "AMD leads on memory"}, "ar", await_model=True)
        await asyncio.sleep(0.5)  # the batch finishes after the response
        await db.close()
        return out

    out = asyncio.run(story())
    assert out["takeaway"] == "AMD leads on memory"
    assert stored == [{"AMD leads on memory": "ع AMD leads on memory"}]
