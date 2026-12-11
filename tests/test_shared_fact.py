"""propose_shared_fact and the user's confirmation (issue 751)."""
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.channels.base import IncomingMessage, OutgoingMessage
from src.channels.frames import confirm_shared_fact_frame
from src.config import AgentConfig
from src.container import Container, ContainerManifest, AgentEntry
from src.curator.store import Curator
from src.llm import LLMResponse
from src.tools import shared_fact_tool
from src.tools.shared_fact_tool import exec_propose_shared_fact
from src.turn_context import TurnContext, current_turn
from src.worker import _handle_shared_fact_command


@pytest.fixture
def curator(tmp_path):
    return Curator(tmp_path / ".curator", tmp_path, "home")


def make_agent(curator, name="a", outbound=("user",)):
    manifest = SimpleNamespace(outbound=outbound)
    container = SimpleNamespace(curator=curator, manifest=manifest)
    return SimpleNamespace(
        config=AgentConfig(repo_root=Path("."), agent_name=name), container=container,
    )


@pytest.fixture(autouse=True)
def offered(monkeypatch):
    monkeypatch.setattr(shared_fact_tool, "OFFERED", True)


def test_the_tool_ships_switched_on():
    import runpy
    assert runpy.run_path(shared_fact_tool.__file__)["OFFERED"] is True   # the shipped default, not the test's override


def llm(word="ok"):
    return patch("src.curator.label.call_llm", new_callable=AsyncMock,
                 return_value=LLMResponse(text=word, tool_calls=None))


async def propose(agent, text="prefers metric units", channel="portal"):
    turn = TurnContext(channel=channel, session_id="s", reply_address={})
    current_turn.set(turn)
    out = await exec_propose_shared_fact({"text": text}, agent.config, agent=agent)
    return out, turn


async def answer(agent, command, proposal_id, text="", channel="portal"):
    q = asyncio.Queue()
    msg = IncomingMessage(content=text, channel=channel, session_id="s", reply_address={},
                          command=command, proposal_id=proposal_id)
    await _handle_shared_fact_command(agent, msg, q)
    return q.get_nowait().content if not q.empty() else None


def published(c):
    return c.published.read_text()


async def test_a_proposal_alone_shares_nothing(curator):
    agent = make_agent(curator)
    out, turn = await propose(agent)
    assert "Pending, not saved" in out
    assert turn.proposals == [{"proposal_id": 1, "text": "prefers metric units"}]
    assert "metric" not in published(curator) and curator.entry_texts() == []


async def test_the_users_confirmation_of_the_exact_text_merges_it(curator):
    agent = make_agent(curator)
    await propose(agent)
    with llm("ok"):
        said = await answer(agent, "confirm_shared_fact", 1, "prefers metric units")
    assert said.startswith("Saved") and "- prefers metric units" in published(curator)


async def test_a_changed_byte_is_refused(curator):
    agent = make_agent(curator)
    await propose(agent)
    with llm("ok") as m:
        said = await answer(agent, "confirm_shared_fact", 1, "prefers metric units.")
    assert "wording changed" in said and not m.called
    assert curator.entry_texts() == [] and curator.get(1)["state"] == "pending"


async def test_another_agents_proposal_is_refused(curator):
    await propose(make_agent(curator, "a"))
    with llm("ok"):
        said = await answer(make_agent(curator, "b"), "confirm_shared_fact", 1, "prefers metric units")
    assert "cannot find" in said and curator.entry_texts() == []


async def test_unknown_answered_and_old_proposals_are_refused(curator):
    agent = make_agent(curator)
    await propose(agent)
    with llm("ok"):
        assert "cannot find" in await answer(agent, "confirm_shared_fact", 99, "x")
        assert (await answer(agent, "confirm_shared_fact", 1, "prefers metric units")).startswith("Saved")
        assert "cannot find" in await answer(agent, "confirm_shared_fact", 1, "prefers metric units")


async def test_a_command_from_another_channel_or_without_an_id_is_not_a_confirmation(curator):
    agent = make_agent(curator)
    await propose(agent)
    with llm("ok"):
        assert await answer(agent, "confirm_shared_fact", 1, "prefers metric units", channel="email") is None
        assert await answer(agent, "confirm_shared_fact", None, "prefers metric units") is None
    assert curator.entry_texts() == []


@pytest.mark.parametrize("word,says", [("duplicate", "already say"), ("conflict", "conflicts"), ("flag", "could not check"),
                                       ("merge it", "could not check")])
async def test_label_other_than_ok_stops_the_merge(curator, word, says):
    agent = make_agent(curator)
    await propose(agent)
    with llm(word):
        said = await answer(agent, "confirm_shared_fact", 1, "prefers metric units")
    assert says in said and curator.entry_texts() == [] and curator.get(1)["state"] == "rejected"


async def test_a_failing_label_call_is_a_flag_not_an_ok(curator):
    agent = make_agent(curator)
    await propose(agent)
    with patch("src.curator.label.call_llm", new_callable=AsyncMock, side_effect=RuntimeError("down")):
        said = await answer(agent, "confirm_shared_fact", 1, "prefers metric units")
    assert "could not check" in said and curator.entry_texts() == []


async def test_dismiss_rejects(curator):
    agent = make_agent(curator)
    await propose(agent)
    assert "did not share" in await answer(agent, "dismiss_shared_fact", 1)
    assert curator.get(1)["state"] == "rejected"


async def test_the_tool_refuses_bad_text_and_wrong_places(curator):
    agent = make_agent(curator)
    out, turn = await propose(agent, "see https://example.com")
    assert out.startswith("Error") and turn.proposals == []
    assert (await propose(agent, channel="email"))[0].startswith("Error")
    current_turn.set(None)
    assert (await exec_propose_shared_fact({"text": "x y"}, agent.config, agent=agent)).startswith("Error")


def test_the_tool_is_offered_only_when_the_curator_is_on_the_user_is_allowed_and_the_card_shipped(curator, monkeypatch):
    on = make_agent(curator).container
    assert shared_fact_tool.offered(on)
    assert not shared_fact_tool.offered(make_agent(None).container)
    assert not shared_fact_tool.offered(make_agent(curator, outbound=("other",)).container)
    assert not shared_fact_tool.offered(None)
    monkeypatch.setattr(shared_fact_tool, "OFFERED", False)
    assert not shared_fact_tool.offered(on)


async def test_executing_it_when_not_offered_does_nothing(curator, monkeypatch):
    monkeypatch.setattr(shared_fact_tool, "OFFERED", False)
    out, turn = await propose(make_agent(curator))
    assert out.startswith("Error") and turn.proposals == [] and curator.get(1) is None


def test_the_frame_carries_the_id_and_exact_text():
    msg = OutgoingMessage(content="", channel="portal", session_id="s", reply_address={},
                          agent="a", shared_fact={"proposal_id": 7, "text": "x y"})
    assert confirm_shared_fact_frame(msg) == {
        "type": "confirm_shared_fact", "proposal_id": 7, "text": "x y", "action": "add", "agent": "a"}


async def test_the_users_confirmation_retires_an_entry_without_the_label_step(curator):
    agent = make_agent(curator)
    await propose(agent)
    with llm("ok"):
        await answer(agent, "confirm_shared_fact", 1, "prefers metric units")
    rid = curator.submit_retire("a", 1)
    with patch("src.curator.label.call_llm", new_callable=AsyncMock, side_effect=AssertionError("no label for a retire")):
        said = await answer(agent, "confirm_shared_fact", rid, "prefers metric units")
    assert said.startswith("Removed") and "history" in said
    assert "metric" not in published(curator) and curator.entry_texts() == []


async def test_a_retire_can_be_dismissed_and_only_by_its_agent(curator):
    agent = make_agent(curator)
    await propose(agent)
    with llm("ok"):
        await answer(agent, "confirm_shared_fact", 1, "prefers metric units")
    rid = curator.submit_retire("a", 1)
    assert "cannot find" in await answer(make_agent(curator, "b"), "confirm_shared_fact", rid, "prefers metric units")
    await answer(agent, "dismiss_shared_fact", rid)
    assert curator.entry_texts() == ["prefers metric units"]


# -- the card is drawn again when the conversation is reopened (issue 793) --

def make_container(curator, *names):
    agents = {n: SimpleNamespace(config=AgentConfig(repo_root=Path("."), agent_name=n)) for n in names}
    return SimpleNamespace(curator=curator, resolve=lambda n: agents.get(n or names[0]))


async def test_the_proposal_remembers_its_session(curator):
    agent = make_agent(curator)
    await propose(agent)                           # TurnContext session "s"
    assert curator.pending_for("a", "s") == [{"proposal_id": 1, "text": "prefers metric units"}]


async def test_pending_cards_are_for_that_agent_and_session_and_only_while_pending(curator):
    from src.curator.confirm import pending_cards
    a, b = make_agent(curator, "a"), make_agent(curator, "b")
    await propose(a, "prefers metric units")
    await propose(a, "writes in plain english")
    await propose(b, "likes long answers")
    turn = TurnContext(channel="portal", session_id="other", reply_address={})
    current_turn.set(turn)
    await exec_propose_shared_fact({"text": "another session note"}, a.config, agent=a)
    c = make_container(curator, "a", "b")
    cards = pending_cards(c, "s", "a")
    assert [x["text"] for x in cards] == ["prefers metric units", "writes in plain english"]
    assert all(x["agent"] == "a" for x in cards)
    assert pending_cards(c, "s", None)[0]["agent"] == "a"            # no agent field: the default agent
    assert [x["text"] for x in pending_cards(c, "s", "b")] == ["likes long answers"]
    assert [x["text"] for x in pending_cards(c, "other", "a")] == ["another session note"]
    curator.reject(1)
    with llm("ok"):
        await answer(a, "confirm_shared_fact", 2, "writes in plain english")
    assert pending_cards(c, "s", "a") == []                           # answered or rejected: not again
    assert pending_cards(make_container(None, "a"), "s", "a") == []   # no curator


async def test_an_expired_proposal_is_not_sent_again(curator):
    curator.submit("a", "prefers metric units", now=1000, session_id="s")
    assert curator.pending_for("a", "s", now=1000 + 23 * 3600) != []
    assert curator.pending_for("a", "s", now=1000 + 25 * 3600) == []


def test_an_older_store_gets_the_session_column(tmp_path):
    import sqlite3
    d = tmp_path / ".curator"
    d.mkdir(mode=0o700)
    con = sqlite3.connect(d / "proposals.db")
    con.execute("CREATE TABLE proposals (id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT NOT NULL, "
                "text TEXT NOT NULL, state TEXT NOT NULL, created REAL NOT NULL, decided REAL)")
    con.commit(); con.close()
    c = Curator(d, tmp_path, "home")
    c.submit("a", "Prefers short answers.", session_id="s")
    assert c.pending_for("a", "s")[0]["text"] == "Prefers short answers."


def _agent_with_container(curator, outbound=("user",)):
    from src.agent.agent import Agent
    manifest = SimpleNamespace(outbound=outbound, outbound_containers=[], siblings_of=lambda n: [])
    agent = Agent(AgentConfig(repo_root=Path("."), agent_name="a"))
    agent.container = SimpleNamespace(curator=curator, manifest=manifest)
    return agent


def test_the_model_is_offered_the_tool_only_with_the_curator_and_user_outbound(curator):
    def names(agent):
        return {s["function"]["name"] for s in agent._get_tool_schemas()}
    assert "propose_shared_fact" in names(_agent_with_container(curator))
    assert "propose_shared_fact" not in names(_agent_with_container(None))
    assert "propose_shared_fact" not in names(_agent_with_container(curator, outbound=("other",)))


async def test_the_resend_never_returns_a_retire_nor_matches_an_empty_session(curator):
    agent = make_agent(curator)
    await propose(agent)
    with llm("ok"):
        await answer(agent, "confirm_shared_fact", 1, "prefers metric units")
    curator.submit_retire("a", 1)
    assert curator.pending_for("a", "") == [] and curator.pending_for("a", "s") == []
