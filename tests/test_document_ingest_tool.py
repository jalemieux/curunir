"""document_ingest tool: the model call runs in the main process (issue 771)."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.config import AgentConfig, RunAs
from src.llm import LLMResponse
from src.tools.dispatcher import execute_tool_call
from src.tools.schemas import _OPT_IN_TOOL_NAMES, get_tool_schemas


def cfg(tmp_path, **kw):
    ctx = tmp_path / "ctx"
    (ctx / "workspace").mkdir(parents=True)
    return AgentConfig(repo_root=tmp_path, context_dir=ctx, shared_dir=ctx, **kw)


def fake_llm(text="# Document card: x\n"):
    return patch("src.document_ingest.call_llm", new_callable=AsyncMock,
                 return_value=LLMResponse(text=text, tool_calls=None))


def test_the_tool_is_opt_in_and_the_skill_asks_for_it():
    assert "document_ingest" in _OPT_IN_TOOL_NAMES
    assert get_tool_schemas(names=["document_ingest"])[0]["function"]["name"] == "document_ingest"
    skill = Path("skills/document-ingest/SKILL.md").read_text()
    assert "tools: document_ingest" in skill and "ingest.py" not in skill


async def test_it_writes_the_card_next_to_the_document_and_returns_it(tmp_path):
    c = cfg(tmp_path)
    doc = c.context_dir / "workspace" / "report.txt"
    doc.write_text("line one\nline two\n")
    with fake_llm() as llm:
        out = await execute_tool_call("document_ingest", {"path": str(doc)}, c)
    assert out.startswith("# Document card")
    assert (doc.parent / "report.txt.card.md").read_text() == out
    assert llm.call_args.kwargs["tools"] == []


async def test_usage_goes_to_the_agents_store(tmp_path):
    c = cfg(tmp_path)
    doc = c.context_dir / "workspace" / "r.txt"
    doc.write_text("x\n")
    store = SimpleNamespace(record=lambda rec: seen.append(rec))
    seen = []
    with fake_llm():
        await execute_tool_call("document_ingest", {"path": str(doc)}, c, agent=SimpleNamespace(usage_store=store))
    assert seen and seen[0].session_id.startswith("ingest:")


async def test_a_missing_path_or_file_is_an_error_string(tmp_path):
    c = cfg(tmp_path)
    assert (await execute_tool_call("document_ingest", {}, c)).startswith("Error")
    assert "not found" in await execute_tool_call("document_ingest", {"path": str(tmp_path / "nope.txt")}, c)


async def test_the_fs_gate_applies(tmp_path):
    c = cfg(tmp_path, refused_roots=[tmp_path / "other"])
    (tmp_path / "other").mkdir()
    secret = tmp_path / "other" / "s.txt"
    secret.write_text("private\n")
    with fake_llm() as llm:
        out = await execute_tool_call("document_ingest", {"path": str(secret)}, c)
    assert out.startswith("Error") and not llm.called


async def test_with_isolation_on_the_card_is_not_written_outside_the_allow_list(tmp_path, monkeypatch):
    import tempfile
    (tmp_path / "systmp").mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "systmp"))   # tmp_path is under /tmp
    c = cfg(tmp_path, run_as=RunAs(uid=20001, gid=19999, groups=(19999,)), attachment_dir=str(tmp_path / "att"))
    doc = tmp_path / "src" / "module.py"      # a path the agent may read but not write beside
    doc.parent.mkdir()
    doc.write_text("x = 1\n")
    with fake_llm() as llm:
        out = await execute_tool_call("document_ingest", {"path": str(doc)}, c)
    assert "outside the folders" in out
    assert not llm.called   # refused before the model call is paid for
    assert not (doc.parent / "module.py.card.md").exists()


async def test_the_shell_needs_no_provider_key():
    """The personas no longer name document-ingest as a reason to give the shell LLM_API_KEY."""
    for p in Path("personas").glob("*/persona.yaml"):
        for line in p.read_text().splitlines():
            if "LLM_API_KEY" in line:
                assert "document-ingest" not in line


def _hash_card(c, doc):
    import hashlib
    from src.document_ingest import hash_card_path
    return hash_card_path(c, hashlib.sha256(doc.read_bytes()).hexdigest())


async def test_a_link_planted_at_the_hash_card_path_is_not_followed(tmp_path):
    secret = tmp_path / "secret.env"
    secret.write_text("API_KEY=sk-very-secret\n")
    c = cfg(tmp_path, refused_roots=[tmp_path / "other"], refuse_env_files=True)
    doc = c.context_dir / "workspace" / "r.txt"
    doc.write_text("line\n")
    hp = _hash_card(c, doc)
    hp.parent.mkdir(parents=True, exist_ok=True)
    hp.symlink_to(secret)
    with fake_llm("# Document card: r\n") as llm:
        out = await execute_tool_call("document_ingest", {"path": str(doc)}, c)
    assert "sk-very-secret" not in out and out.startswith("# Document card")
    assert llm.called                                   # no content from the link: the model ran normally
    assert "sk-very-secret" not in (doc.parent / "r.txt.card.md").read_text()


async def test_a_link_planted_at_the_sibling_card_is_not_followed(tmp_path):
    secret = tmp_path / "secret.env"
    secret.write_text("API_KEY=sk-very-secret\n")
    c = cfg(tmp_path, refused_roots=[tmp_path / "other"], refuse_env_files=True)
    doc = c.context_dir / "workspace" / "r.txt"
    doc.write_text("line\n")
    (doc.parent / "r.txt.card.md").symlink_to(secret)
    with fake_llm("# Document card: r\n"):
        out = await execute_tool_call("document_ingest", {"path": str(doc)}, c)
    assert "sk-very-secret" not in out


async def test_a_card_link_to_another_agents_data_is_not_followed_with_isolation_on(tmp_path, monkeypatch):
    import tempfile
    (tmp_path / "systmp").mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "systmp"))
    other = tmp_path / "other"
    other.mkdir()
    (other / "card.md").write_text("# another agent's private note\n")
    c = cfg(tmp_path, run_as=RunAs(uid=20001, gid=19999, groups=(19999,)), refused_roots=[other],
            attachment_dir=str(tmp_path / "att"))
    doc = c.context_dir / "workspace" / "r.txt"
    doc.write_text("line\n")
    hp = _hash_card(c, doc)
    hp.parent.mkdir(parents=True, exist_ok=True)
    hp.symlink_to(other / "card.md")
    with fake_llm("# Document card: r\n"):
        out = await execute_tool_call("document_ingest", {"path": str(doc)}, c)
    assert "private note" not in out


async def test_a_binary_document_is_read_from_the_bytes_already_read(tmp_path):
    c = cfg(tmp_path)
    doc = c.context_dir / "workspace" / "t.csv"
    doc.write_text("a,b\n1,2\n")
    with fake_llm() as llm:
        await execute_tool_call("document_ingest", {"path": str(doc)}, c)
    assert "1" in llm.call_args.args[1][1]["content"]


async def test_a_hard_link_at_the_hash_card_path_is_not_read(tmp_path):
    import os
    secret = tmp_path / "secret.env"
    secret.write_text("API_KEY=sk-very-secret\n")
    c = cfg(tmp_path, refused_roots=[tmp_path / "other"])
    doc = c.context_dir / "workspace" / "r.txt"
    doc.write_text("line\n")
    hp = _hash_card(c, doc)
    hp.parent.mkdir(parents=True, exist_ok=True)
    os.link(secret, hp)
    with fake_llm("# Document card: r\n") as llm:
        out = await execute_tool_call("document_ingest", {"path": str(doc)}, c)
    assert "sk-very-secret" not in out and llm.called
