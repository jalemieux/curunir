"""python -m eval models: search OpenRouter's list, filter it, and save a pick."""
from argparse import Namespace
from pathlib import Path

import pytest

import eval.models as em

DATA = [
    {"id": "anthropic/claude-opus-4.7", "name": "Anthropic: Claude Opus 4.7", "context_length": 1000000,
     "pricing": {"prompt": "0.000005", "completion": "0.000025"},
     "architecture": {"input_modalities": ["text", "image"]}, "supported_parameters": ["tools", "temperature"]},
    {"id": "z-ai/glm-5.2", "name": "Z.ai: GLM 5.2", "context_length": 200000,
     "pricing": {"prompt": "0.0000006", "completion": "0.000002"},
     "architecture": {"input_modalities": ["text"]}, "supported_parameters": ["tools"]},
    {"id": "meta/free-one:free", "name": "Free \x1b[31mOne\x07", "context_length": 8000,
     "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]},
     "supported_parameters": []},
    {"id": "odd/no-price", "name": "No price", "context_length": 0, "pricing": {}, "architecture": {}},
]


def ids(rows):
    return [r["id"] for r in rows]


def test_words_must_all_match_the_id_or_name():
    assert ids(em.select(DATA, ["claude", "opus"])) == ["anthropic/claude-opus-4.7"]
    assert ids(em.select(DATA, ["GLM"])) == ["z-ai/glm-5.2"]
    assert em.select(DATA, ["claude", "glm"]) == []


def test_filters_for_tools_vision_context_and_price():
    assert ids(em.select(DATA, [], tools=True)) == ["anthropic/claude-opus-4.7", "z-ai/glm-5.2"]
    assert ids(em.select(DATA, [], vision=True)) == ["anthropic/claude-opus-4.7"]
    assert ids(em.select(DATA, [], min_context=500000)) == ["anthropic/claude-opus-4.7"]
    assert ids(em.select(DATA, [], max_price=1)) == ["meta/free-one:free", "z-ai/glm-5.2"]  # unpriced is out


def test_price_is_per_million_tokens():
    assert em.describe(DATA[0])["in"] == pytest.approx(5.0)
    assert em.describe(DATA[3])["in"] is None


def test_names_from_outside_lose_their_control_characters():
    out = em.table(em.select(DATA, ["free"]))
    assert "\x1b" not in out and "\x07" not in out and "free-one:free" in out


@pytest.mark.parametrize("text,count,want", [("1,3", 5, [0, 2]), ("2-4", 5, [1, 2, 3]), ("1, 1,2", 5, [0, 1])])
def test_parse_pick(text, count, want):
    assert em.parse_pick(text, count) == want


@pytest.mark.parametrize("text", ["0", "6", "3-9", "x"])
def test_parse_pick_rejects_a_bad_entry(text):
    with pytest.raises(ValueError):
        em.parse_pick(text, 5)


def test_save_replaces_the_models_and_keeps_the_header(tmp_path):
    f = tmp_path / "models.txt"
    f.write_text("# header\n# more\n\nopenrouter/old/one   prov\nopenrouter/old/two\n")
    em.save(["a/b", "c/d"], f)
    assert f.read_text() == "# header\n# more\n\nopenrouter/a/b\nopenrouter/c/d\n"


def _args(**kw):
    base = dict(words=[], tools=False, vision=False, min_context=0, max_price=None, limit=40,
                save=False, pick=None)
    return Namespace(**{**base, **kw})


def test_run_saves_the_picked_rows(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(em, "SAVED", tmp_path / "m.txt")
    assert em.run(_args(words=["claude"], save=True, pick="1"), models=DATA) == 0
    assert (tmp_path / "m.txt").read_text().strip().endswith("openrouter/anthropic/claude-opus-4.7")


def test_run_without_save_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(em, "SAVED", tmp_path / "m.txt")
    assert em.run(_args(), models=DATA) == 0
    assert not (tmp_path / "m.txt").exists()


def test_run_reports_no_match_and_a_bad_pick(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(em, "SAVED", tmp_path / "m.txt")
    assert em.run(_args(words=["zzz"]), models=DATA) == 1
    assert em.run(_args(save=True, pick="99"), models=DATA) == 2


def test_run_reports_a_failed_fetch(monkeypatch, capsys):
    import httpx

    def boom():
        raise httpx.ConnectError("no network")
    monkeypatch.setattr(em, "fetch", boom)
    assert em.run(_args()) == 1 and "Could not read" in capsys.readouterr().out


def test_a_saved_list_reads_back_through_the_run_parser(tmp_path):
    from eval.__main__ import parse_models
    f = tmp_path / "m.txt"
    f.write_text("# header\n")
    em.save(["a/b", "c/d:free"], f)
    assert parse_models(f.read_text().splitlines()) == [("openrouter/a/b", ""), ("openrouter/c/d:free", "")]


@pytest.mark.parametrize("bad", ["a b", "a#b", "a@b", "a\u202eb", "a\nb", ""])
def test_save_refuses_an_id_the_reader_would_misread(tmp_path, bad):
    with pytest.raises(ValueError):
        em.save([bad], tmp_path / "m.txt")


def test_pick_alone_saves(tmp_path, monkeypatch):
    monkeypatch.setattr(em, "SAVED", tmp_path / "m.txt")
    assert em.run(_args(words=["glm"], pick="1"), models=DATA) == 0
    assert "openrouter/z-ai/glm-5.2" in (tmp_path / "m.txt").read_text()


def test_names_lose_invisible_direction_overrides():
    assert em.clean("ab\u202ecd\u200b") == "abcd"
