"""Tests for the local-web read adapters (src/local_ui/readers.py).

These are pure functions that wrap the *existing* read APIs (UsageStore,
portfolio.engine, scheduler._load_tasks, context/memory file walks) so the
co-located web UI shows the same numbers the CLIs do — and can't drift.
"""
import os
from pathlib import Path
import re
from datetime import datetime, timedelta, timezone

import pytest

from src.config import AgentConfig
from src.crm import db as crm_db
from src.crm import engine as crm_engine
from src.local_ui import readers
from src.portfolio import db as pdb
from src.portfolio import engine
from src.schedule_store import db as sdb
from src.schedule_store import engine as sengine
from src.usage_store import UsageRecord, UsageStore


@pytest.fixture
def config(tmp_path):
    """An AgentConfig whose stores live under a temp dir."""
    ctx = tmp_path / "context"
    (ctx / "memory").mkdir(parents=True)
    return AgentConfig(
        identity_file=ctx / "identity.md",
        context_dir=ctx,
        usage_db=ctx / "usage.db",
        schedules_db=ctx / "schedules.db",
        portfolio_db=str(ctx / "memory" / "portfolio.db"),
        crm_db=str(ctx / "memory" / "crm.db"),
    )


# --- usage_summary ---------------------------------------------------------


def _seed_usage(config):
    store = UsageStore(config.usage_db)
    now = datetime.now(timezone.utc)
    store.record(UsageRecord(
        ts=now, session_id="cli", model="anthropic/claude-x",
        prompt_tokens=100, completion_tokens=20, cost_usd=0.5, elapsed_sec=1.0,
    ))
    store.record(UsageRecord(
        ts=now, session_id="cli", model="anthropic/claude-x",
        prompt_tokens=50, completion_tokens=10, cost_usd=0.25, elapsed_sec=2.0,
    ))
    store.close()
    return store


def test_usage_summary_matches_store(config):
    _seed_usage(config)
    out = readers.usage_summary(config, window="7d", by="model")
    assert out["by"] == "model"
    assert out["window"] == "7d"
    assert len(out["rows"]) == 1
    row = out["rows"][0]
    assert row["model"] == "anthropic/claude-x"
    assert row["calls"] == 2
    assert row["prompt_tokens"] == 150
    assert row["completion_tokens"] == 30
    assert row["cost_usd"] == pytest.approx(0.75)


def test_usage_summary_equals_direct_store_call(config):
    _seed_usage(config)
    out = readers.usage_summary(config, window="7d", by="model")
    direct = UsageStore(config.usage_db).summary(timedelta(days=7), group_by="model")
    assert out["rows"] == direct


def test_usage_summary_missing_db(tmp_path):
    cfg = AgentConfig(usage_db=tmp_path / "nope.db")
    out = readers.usage_summary(cfg, window="7d", by="model")
    assert out["rows"] == []
    assert out.get("available") is False


def test_usage_summary_rejects_bad_window(config):
    _seed_usage(config)
    with pytest.raises(ValueError):
        readers.usage_summary(config, window="banana", by="model")


def test_usage_summary_by_session_labels_conversations(config):
    """``by=session`` rows are enriched with a human title + channel from the
    conversation store, and scheduled jobs are labeled by job id."""
    from src.agent import conversation_store

    store = UsageStore(config.usage_db)
    now = datetime.now(timezone.utc)
    store.record(UsageRecord(ts=now, session_id="conv1", model="m",
                             prompt_tokens=100, completion_tokens=10))
    store.record(UsageRecord(ts=now, session_id="sched:digest:1700000000", model="m",
                             prompt_tokens=50, completion_tokens=5))
    store.close()
    # A saved conversation gives conv1 a real title + channel.
    conversation_store.save(
        config.context_dir, "conv1",
        [{"role": "user", "content": "Help me rebalance my portfolio"}],
        channel="portal",
    )

    out = readers.usage_summary(config, window="7d", by="session")
    rows = {r["session"]: r for r in out["rows"]}
    assert rows["conv1"]["label"].startswith("Help me rebalance")
    assert rows["conv1"]["channel"] == "portal"
    # Scheduled job: collapsed to sched:digest, labeled by job id.
    assert rows["sched:digest"]["label"] == "digest"
    assert rows["sched:digest"]["channel"] == "sched"


def test_usage_summary_session_fallback_labels(config):
    """Sessions without a conversation record fall back to friendly/short labels."""
    store = UsageStore(config.usage_db)
    now = datetime.now(timezone.utc)
    store.record(UsageRecord(ts=now, session_id="cli", model="m",
                             prompt_tokens=100, completion_tokens=10))
    store.record(UsageRecord(ts=now, session_id="deadbeefcafebabe1234", model="m",
                             prompt_tokens=10, completion_tokens=1))
    store.close()

    out = readers.usage_summary(config, window="7d", by="session")
    rows = {r["session"]: r for r in out["rows"]}
    assert rows["cli"]["label"] == "CLI"
    assert rows["cli"]["channel"] == "cli"
    # Unknown chat session: short id prefix, generic channel.
    assert rows["deadbeefcafebabe1234"]["label"] == "deadbeef"
    assert rows["deadbeefcafebabe1234"]["channel"] == "web"


def test_usage_summary_non_session_rows_unchanged(config):
    """``by=model``/``by=day`` rows are not labeled (no session enrichment)."""
    _seed_usage(config)
    out = readers.usage_summary(config, window="7d", by="model")
    assert "label" not in out["rows"][0]
    assert "channel" not in out["rows"][0]


def test_usage_summary_day_session_labeled_with_firing_time(config):
    """``by=day_session`` rows keep raw session ids (no collapse), are labeled by
    normalized job/conversation id, and carry a ``detail`` firing-time so two
    runs of the same job on one day stay distinguishable."""
    store = UsageStore(config.usage_db)
    now = datetime.now(timezone.utc)
    # Two firings of one job + a normal session (no firing time).
    store.record(UsageRecord(ts=now, session_id="sched:digest:1700000000", model="m",
                             prompt_tokens=100, completion_tokens=10))
    store.record(UsageRecord(ts=now, session_id="sched:digest:1700003600", model="m",
                             prompt_tokens=200, completion_tokens=20))
    store.record(UsageRecord(ts=now, session_id="cli", model="m",
                             prompt_tokens=10, completion_tokens=1))
    store.close()

    out = readers.usage_summary(config, window="7d", by="day_session")
    sched = [r for r in out["rows"] if r["session_id"].startswith("sched:")]
    # Not collapsed: both firings survive as separate rows, same job label.
    assert len(sched) == 2
    assert all(r["label"] == "digest" and r["channel"] == "sched" for r in sched)
    # Each firing has a distinct HH:MM detail derived from its epoch suffix
    # (the two epochs are an hour apart; exact value is timezone-local).
    details = {r["detail"] for r in sched}
    assert len(details) == 2
    assert all(re.fullmatch(r"\d{2}:\d{2}", d) for d in details)
    # A non-scheduled row gets a null detail (nothing to disambiguate).
    cli = next(r for r in out["rows"] if r["session_id"] == "cli")
    assert cli["detail"] is None and cli["label"] == "CLI"


# --- portfolio_overview ----------------------------------------------------


def _seed_portfolio(config):
    path = config.portfolio_db
    pdb.init_db(path)
    engine.add_asset(path, {"class": "equity", "label": "Acme",
                            "value": 1000, "cost_basis": 600,
                            "acquired": "2020-01-01"})
    engine.add_asset(path, {"class": "cash", "label": "Checking", "value": 500})
    engine.add_asset(path, {"class": "real_estate", "label": "House",
                            "value": 400000})
    engine.add_liability(path, {"class": "mortgage", "label": "House Mtg",
                                "balance": 250000, "linked_asset": "house"})
    return path


def test_portfolio_overview_matches_engine(config):
    path = _seed_portfolio(config)
    out = readers.portfolio_overview(config)
    assert out["available"] is True
    assert out["networth"] == engine.networth(path)
    assert out["rollup"] == engine.rollup(path)
    assert out["assets"] == engine.list_assets(path)


def test_portfolio_overview_missing_db(config):
    # No DB created.
    out = readers.portfolio_overview(config)
    assert out["available"] is False
    assert out["assets"] == []
    assert out["trades"] == []
    assert out["realized"] is None
    assert out["unrealized"] is None
    assert out["as_of"] is None


def test_portfolio_overview_trades_and_unrealized(config):
    path = config.portfolio_db
    pdb.init_db(path)
    # A lot bought in 2024, partly sold this year and last year.
    lot = engine.record_buy(path, {"ticker": "AAA", "qty": 20, "price": 100,
                                   "trade_date": "2024-01-01"})["asset_id"]
    engine.record_sell(path, {"asset_id": lot, "qty": 5, "price": 150,
                              "trade_date": "2025-06-01"})   # prior FY
    engine.record_sell(path, {"asset_id": lot, "qty": 5, "price": 200,
                              "trade_date": f"{datetime.now().year}-03-01"})  # this FY

    out = readers.portfolio_overview(config)
    assert out["available"] is True
    # unrealized mirrors the engine exactly.
    assert out["unrealized"] == engine.unrealized(path)
    # realized cards are this calendar year only (the prior-year sell excluded).
    yr = datetime.now().year
    assert out["realized"] == engine.realized_pnl(path, year=yr)
    # trades list is FY-to-date (newest-first), same window as realized.
    assert out["trades"] == engine.trade_history(path, since=f"{yr}-01-01")
    assert all(str(t["trade_date"]).startswith(str(yr)) for t in out["trades"])
    # as_of spans the holdings' value_asof dates.
    asof = out["as_of"]
    assert asof is not None and asof["oldest"] <= asof["newest"]


def test_portfolio_overview_year_override(config):
    path = config.portfolio_db
    pdb.init_db(path)
    lot = engine.record_buy(path, {"ticker": "AAA", "qty": 10, "price": 100,
                                   "trade_date": "2024-01-01"})["asset_id"]
    engine.record_sell(path, {"asset_id": lot, "qty": 5, "price": 150,
                              "trade_date": "2025-06-01"})
    out = readers.portfolio_overview(config, year=2025)
    assert out["realized"]["total"] == 250
    assert out["trades"] == engine.trade_history(path, since="2025-01-01")


# --- crm_overview ----------------------------------------------------------


def _seed_crm(config):
    path = config.crm_db
    crm_db.init_db(path)
    a = crm_engine.add_lead(path, {"name": "Jane Doe", "email": "jane@acme.com",
                                   "company": "Acme", "source": "beta-signup"})["id"]
    crm_engine.add_lead(path, {"name": "Bob Roe", "email": "bob@x.com",
                               "source": "referral"})
    crm_engine.set_stage(path, a, "qualified")
    return path


def test_crm_overview_matches_engine(config):
    path = _seed_crm(config)
    out = readers.crm_overview(config)
    assert out["available"] is True
    assert out["pipeline"] == crm_engine.pipeline(path)
    assert out["leads"] == crm_engine.list_leads(path)
    assert out["activity"] == crm_engine.activity(path, limit=25)
    # The set_stage logged a stage_change interaction.
    assert any(i["kind"] == "stage_change" for i in out["activity"])


def test_crm_overview_missing_db(config):
    # Fresh deployment — no crm.db yet.
    out = readers.crm_overview(config)
    assert out["available"] is False
    assert out["leads"] == []
    assert out["activity"] == []
    assert out["pipeline"] is None


# --- schedules -------------------------------------------------------------


def test_schedules_lists_tasks_with_next_fire(config):
    sdb.init_db(str(config.schedules_db))
    sengine.create(str(config.schedules_db),
                   {"id": "daily", "cron": "0 7 * * *", "prompt": "go", "enabled": True})
    sengine.create(str(config.schedules_db),
                   {"id": "off", "cron": "0 8 * * *", "prompt": "no", "enabled": False})
    out = readers.schedules(config)
    assert len(out) == 2
    daily = next(t for t in out if t["id"] == "daily")
    assert daily["enabled"] is True
    assert daily["next_fire"]  # ISO string, computed via croniter
    off = next(t for t in out if t["id"] == "off")
    assert off["enabled"] is False


def test_schedules_empty_when_no_file(config):
    assert readers.schedules(config) == []


# --- memory tree / file ----------------------------------------------------


def _seed_memory(config):
    mem = config.context_dir / "memory"
    (mem / "profile.md").write_text("# Profile\nfacts")
    (mem / "summaries").mkdir()
    (mem / "summaries" / "timeline.md").write_text("# Timeline")


def test_memory_tree_walks_directory(config):
    _seed_memory(config)
    tree = readers.memory_tree(config)
    # Top level has profile.md (file) and summaries (dir)
    names = {n["name"] for n in tree}
    assert "profile.md" in names
    assert "summaries" in names
    summaries = next(n for n in tree if n["name"] == "summaries")
    assert summaries["type"] == "dir"
    child_names = {c["name"] for c in summaries["children"]}
    assert "timeline.md" in child_names


def test_memory_file_returns_raw_markdown(config):
    _seed_memory(config)
    out = readers.memory_file(config, "profile.md")
    assert out["content"] == "# Profile\nfacts"
    assert out["relpath"] == "profile.md"


def test_memory_file_nested(config):
    _seed_memory(config)
    out = readers.memory_file(config, "summaries/timeline.md")
    assert out["content"] == "# Timeline"


def test_memory_file_rejects_traversal(config):
    _seed_memory(config)
    (config.context_dir / "identity.md").write_text("secret identity")
    with pytest.raises(ValueError):
        readers.memory_file(config, "../identity.md")


def test_memory_file_rejects_absolute(config):
    _seed_memory(config)
    with pytest.raises(ValueError):
        readers.memory_file(config, "/etc/passwd")


def test_memory_file_missing(config):
    _seed_memory(config)
    with pytest.raises(FileNotFoundError):
        readers.memory_file(config, "nope.md")


# --- generated files (deliverables) ----------------------------------------


def _seed_generated(config):
    gen = config.context_dir / "workspace" / "generated"
    gen.mkdir(parents=True)
    (gen / "memo.md").write_text("# Memo\nbody")
    (gen / "report.pdf").write_bytes(b"%PDF-1.4 fake")
    return gen


def test_generated_files_lists_newest_first(config):
    import os
    import time

    gen = _seed_generated(config)
    # Force distinct mtimes: memo older, report newer.
    old = time.time() - 100
    os.utime(gen / "memo.md", (old, old))
    files = readers.generated_files(config)
    names = [f["name"] for f in files]
    assert names == ["report.pdf", "memo.md"]
    memo = next(f for f in files if f["name"] == "memo.md")
    assert memo["relpath"] == "memo.md"
    assert memo["size"] == len("# Memo\nbody")
    assert memo["mime"] == "text/markdown"
    assert isinstance(memo["mtime"], (int, float))


def test_generated_files_empty_when_dir_missing(config):
    assert readers.generated_files(config) == []


def test_generated_files_skips_dotfiles_and_pycache(config):
    gen = _seed_generated(config)
    (gen / ".hidden").write_text("x")
    (gen / "__pycache__").mkdir()
    (gen / "__pycache__" / "x.pyc").write_text("x")
    names = {f["name"] for f in readers.generated_files(config)}
    assert ".hidden" not in names
    assert "x.pyc" not in names


def test_generated_files_subdir_relpath(config):
    gen = _seed_generated(config)
    (gen / "sub").mkdir()
    (gen / "sub" / "nested.txt").write_text("hi")
    relpaths = {f["relpath"] for f in readers.generated_files(config)}
    assert "sub/nested.txt" in relpaths


def test_generated_file_path_resolves_real_file(config):
    _seed_generated(config)
    p = readers.generated_file_path(config, "memo.md")
    assert p.is_file()
    assert p.read_text() == "# Memo\nbody"


def test_generated_file_path_nested(config):
    gen = _seed_generated(config)
    (gen / "sub").mkdir()
    (gen / "sub" / "nested.txt").write_text("hi")
    p = readers.generated_file_path(config, "sub/nested.txt")
    assert p.read_text() == "hi"


def test_generated_file_path_rejects_traversal(config):
    _seed_generated(config)
    (config.context_dir / "identity.md").write_text("secret")
    with pytest.raises(ValueError):
        readers.generated_file_path(config, "../../identity.md")


def test_generated_file_path_rejects_absolute(config):
    _seed_generated(config)
    with pytest.raises(ValueError):
        readers.generated_file_path(config, "/etc/passwd")


def test_generated_file_path_missing(config):
    _seed_generated(config)
    with pytest.raises(FileNotFoundError):
        readers.generated_file_path(config, "nope.md")


def test_generated_file_path_rejects_symlink_escape(config):
    gen = _seed_generated(config)
    secret = config.context_dir / "identity.md"
    secret.write_text("secret")
    link = gen / "link"
    try:
        link.symlink_to(secret)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not supported on this platform")
    with pytest.raises(ValueError):
        readers.generated_file_path(config, "link")


def test_generated_root_is_the_shared_area(tmp_path):
    """Deliverables are container-shared; a non-default agent's rail must not
    point at its private context dir."""
    ctx = tmp_path / "agents" / "fin"
    shared = tmp_path / "shared"
    for base in (ctx, shared):
        (base / "workspace" / "generated").mkdir(parents=True)
    (ctx / "workspace" / "generated" / "private.md").write_text("no")
    (shared / "workspace" / "generated" / "memo.md").write_text("yes")
    cfg = AgentConfig.for_agent("fin", ctx, shared)
    names = [f["relpath"] for f in readers.generated_files(cfg)]
    assert names == ["memo.md"]
    assert readers.generated_file_path(cfg, "memo.md") == (shared / "workspace" / "generated" / "memo.md").resolve()


# --- memory items: read and delete one fact --------------------------------

FACTS = ("## Dentist\n**Source:** companion - 2026-11-02\n**Fact:** Appointment on the 5th.\n\n"
         "## Coffee\n**Fact:** Likes it black.\n\n### Detail\nstays with Coffee\n\n"
         "## Gym\n**Source:** local_web - 2026-12-01\n**Fact:** Goes on Tuesdays.\n")


@pytest.fixture
def facts(config):
    (config.context_dir / "memory" / "prefs.md").write_text("# Prefs\n\n" + FACTS)
    return config


def test_memory_items_lists_each_section_with_its_source_line(facts):
    items = readers.memory_items(facts, "prefs.md")
    assert [i["heading"] for i in items] == ["Dentist", "Coffee", "Gym"]
    assert items[0]["source"] == "companion - 2026-11-02" and items[1]["source"] is None
    assert "stays with Coffee" in items[1]["body"]


def test_delete_memory_item_removes_only_that_section(facts):
    readers.delete_memory_item(facts, "prefs.md", "Coffee")
    text = (facts.context_dir / "memory" / "prefs.md").read_text()
    assert "Coffee" not in text and "stays with Coffee" not in text      # its ### detail goes too
    assert "## Dentist" in text and "## Gym" in text and text.startswith("# Prefs")
    assert not list((facts.context_dir / "memory").glob("*.tmp"))


def test_delete_memory_item_unknown_heading_and_bad_paths(facts):
    with pytest.raises(KeyError):
        readers.delete_memory_item(facts, "prefs.md", "Nope")
    with pytest.raises(ValueError):
        readers.delete_memory_item(facts, "../identity.md", "x")
    with pytest.raises(FileNotFoundError):
        readers.delete_memory_item(facts, "missing.md", "x")


def test_a_heading_with_trailing_space_is_listed_as_it_is_and_can_be_deleted(config):
    (config.context_dir / "memory" / "odd.md").write_text("## Spaced \n**Fact:** x\n\n## Next\n**Fact:** y\n")
    items = readers.memory_items(config, "odd.md")
    assert items[0]["heading"] == "Spaced "
    readers.delete_memory_item(config, "odd.md", items[0]["heading"])
    assert [i["heading"] for i in readers.memory_items(config, "odd.md")] == ["Next"]


def test_delete_memory_item_does_not_write_through_a_planted_symlink(facts, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("untouched")
    (facts.context_dir / "memory" / "prefs.md.tmp").symlink_to(victim)
    readers.delete_memory_item(facts, "prefs.md", "Coffee")
    assert victim.read_text() == "untouched"
    assert "Coffee" not in (facts.context_dir / "memory" / "prefs.md").read_text()


def test_delete_memory_item_uses_a_fresh_temp_name_and_keeps_the_file_mode(facts, monkeypatch):
    """The folder is the agent's: a fixed `.tmp` name could be a planted link. The temp file is a new
    name, and the replaced file keeps its mode so the agent can still read it."""
    mem = facts.context_dir / "memory"
    victim = mem / "victim.txt"
    victim.write_text("keep me")
    (mem / "prefs.md.tmp").symlink_to(victim)
    (mem / "prefs.md").chmod(0o644)
    used = []
    real_replace = os.replace
    monkeypatch.setattr(os, "replace", lambda src, dst: (used.append(Path(src).name), real_replace(src, dst))[1])
    readers.delete_memory_item(facts, "prefs.md", "Coffee")
    assert used and used[0] != "prefs.md.tmp"
    assert victim.read_text() == "keep me"
    assert (mem / "prefs.md").stat().st_mode & 0o777 == 0o644
