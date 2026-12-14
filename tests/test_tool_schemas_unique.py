"""One schema for each tool name in the list sent to the model (issue 810).

Google rejects a request that declares one function twice ("Duplicate function
declaration found: attach"); the other providers accept it. A skill whose
frontmatter names a default tool must not add a second copy.
"""
import json
from unittest.mock import AsyncMock, patch

from src.agent.agent import Agent
from src.llm import LLMResponse


def names(schemas):
    return [s["function"]["name"] for s in schemas]


def test_a_skill_that_names_a_default_tool_adds_no_second_schema(agent_config):
    agent = Agent(agent_config)
    before = names(agent._get_tool_schemas("s1"))
    assert "attach" in before
    agent._session_tools["s1"] = {"attach", "read", "send_email"}      # a skill naming defaults and an opt-in tool
    after = names(agent._get_tool_schemas("s1"))
    assert len(after) == len(set(after))
    assert sorted(set(after) - set(before)) == ["send_email"]          # the opt-in tool is still added


def test_the_first_schema_of_a_name_wins_for_every_source(agent_config):
    agent = Agent(agent_config)
    mk = lambda n, d: {"type": "function", "function": {"name": n, "description": d, "parameters": {}}}
    with patch.object(Agent, "_collect_tool_schemas", lambda self, sid=None: [
            mk("attach", "first"), mk("ask_agent", "first"), mk("attach", "second"),
            mk("handoff", "first"), mk("ask_agent", "second"), mk("handoff", "second")]):
        out = agent._get_tool_schemas()
    assert names(out) == ["attach", "ask_agent", "handoff"]
    assert {s["function"]["description"] for s in out} == {"first"}


async def test_the_call_after_load_skill_declares_each_tool_once(agent_config):
    """The case of the issue: load_skill, then the next model call."""
    agent = Agent(agent_config)
    seen = []

    async def fake_llm(model, messages, tools=None, **kw):
        seen.append(names(tools or []))
        if len(seen) == 1:
            return LLMResponse(text=None, tool_calls=[{
                "id": "c1", "type": "function",
                "function": {"name": "load_skill", "arguments": json.dumps({"name": "superheroes"})}}])
        return LLMResponse(text="done", tool_calls=None)

    with patch("src.agent.agent.call_llm", side_effect=fake_llm), \
         patch("src.agent.agent._parse_skill_tools", return_value={"attach"}):
        await agent.handle("who would win?", "s1")
    assert len(seen) == 2
    assert all(len(n) == len(set(n)) for n in seen), seen
    assert "attach" in seen[1]


def test_clearing_a_conversation_drops_the_tools_its_skills_unlocked(agent_config):
    agent = Agent(agent_config)
    agent._session_tools["s1"] = {"send_email"}
    agent._session_tools["s2"] = {"send_email"}
    agent.forget_session("s1")
    assert "s1" not in agent._session_tools and "send_email" not in names(agent._get_tool_schemas("s1"))
    assert "s2" in agent._session_tools                                # another session is untouched
    agent.forget_session("never-seen")                                 # nothing to drop is fine


def test_an_idle_eviction_keeps_the_tools_the_conversation_still_needs(agent_config):
    from datetime import datetime, timedelta, timezone
    from src.agent import conversation_store
    agent = Agent(agent_config)
    agent.sessions["s1"] = [{"role": "user", "content": "hi"}]
    agent._session_tools["s1"] = {"send_email"}
    old = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
    with patch.object(conversation_store, "load", return_value={"updated_at": old, "history": []}):
        assert agent.evict_idle_sessions(3600) == ["s1"]
    assert "s1" not in agent.sessions and agent._session_tools["s1"] == {"send_email"}
