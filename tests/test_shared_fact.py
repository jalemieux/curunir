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
