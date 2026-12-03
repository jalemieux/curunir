import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.agent.agent import Agent
from src.channels.base import OutgoingMessage
from src.channels.frames import reasoning_frame
from src.llm import LLMResponse, _consume_stream, call_llm


def _chunk(content=None, reasoning=None):
    delta = SimpleNamespace(content=content, reasoning_content=reasoning, tool_calls=None)
    return SimpleNamespace(usage=None, choices=[SimpleNamespace(delta=delta, finish_reason=None)])


async def _aiter(*chunks):
    for c in chunks:
        yield c


def _msg(**kw):
    return OutgoingMessage(content="", channel="local_web", session_id="s1", reply_address={},
                           final=False, agent="default", **kw)


async def test_consume_stream_sends_reasoning_apart_from_text():
    text_seen, reasoning_seen = [], []

    async def on_text(p): text_seen.append(p)
    async def on_reasoning(p): reasoning_seen.append(p)

    text, *_ = await _consume_stream(_aiter(_chunk(reasoning="think "), _chunk(reasoning="more"), _chunk(content="Hi")),
                                     on_text, on_reasoning)
    assert (text, text_seen, reasoning_seen) == ("Hi", ["Hi"], ["think ", "more"])


async def test_consume_stream_ignores_reasoning_without_a_hook():
    text, *_ = await _consume_stream(_aiter(_chunk(reasoning="think"), _chunk(content="Hi")), AsyncMock())
    assert text == "Hi"


async def test_stream_still_retries_after_reasoning_only():
    """Reasoning is not visible text, so a drop after thinking is retried."""
    calls = 0

    async def acompletion(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            async def broken():
                yield _chunk(reasoning="thinking")
                err = RuntimeError("upstream idle")
                err.status_code = 503
                raise err
            return broken()
        return _aiter(_chunk(content="done"))

    seen = []
    async def on_reasoning(p): seen.append(p)
    with patch("src.llm.litellm.acompletion", side_effect=acompletion), \
         patch("src.llm.asyncio.sleep", new=AsyncMock()):
        resp = await call_llm("m", [], [], on_text_delta=AsyncMock(), on_reasoning_delta=on_reasoning)
    assert resp.text == "done" and calls == 2 and seen == ["thinking"]


async def test_agent_passes_the_reasoning_hook_to_the_model(agent_config):
    seen = {}

    async def fake_llm(*args, on_text_delta=None, on_reasoning_delta=None, **kwargs):
        seen["hook"] = on_reasoning_delta
        return LLMResponse(text="ok", tool_calls=None)

    hook = AsyncMock()
    with patch("src.agent.agent.call_llm", new=fake_llm):
        await Agent(agent_config).handle("hi", "s1", on_text_delta=AsyncMock(), on_reasoning_delta=hook)
    assert seen["hook"] is hook


def test_reasoning_frame():
    assert reasoning_frame(_msg(reasoning="x")) == {"type": "reasoning_delta", "content": "x", "agent": "default"}


async def test_local_web_sends_the_reasoning_frame():
    import json
    from src.channels.local_web import LocalWebChannel
    sent = []

    class Socket:
        async def send_text(self, data): sent.append(json.loads(data))

    ch = LocalWebChannel.__new__(LocalWebChannel)
    ch._socket = Socket()
    await ch.send(_msg(reasoning="think"))
    assert sent == [{"type": "reasoning_delta", "content": "think", "agent": "default", "session_id": "s1"}]


async def test_portal_sends_reasoning_ephemerally_in_the_relay_envelope():
    import json
    from src.channels.portal import PortalChannel
    ch = PortalChannel.__new__(PortalChannel)
    ch._deliver = AsyncMock()
    await ch.send(_msg(reasoning="think"))
    frame, = ch._deliver.call_args.args
    assert json.loads(frame) == {"type": "agent_message", "payload": {
        "type": "reasoning_delta", "content": "think", "agent": "default", "session_id": "s1"}}
    assert ch._deliver.call_args.kwargs == {"ephemeral": True}


async def test_websocket_and_email_drop_reasoning():
    from src.channels.email import EmailChannel
    from src.channels.ws import WebSocketChannel
    ws = WebSocketChannel.__new__(WebSocketChannel)
    conn = MagicMock(send=AsyncMock())
    ws._connections = {"s1": conn}
    await ws.send(_msg(reasoning="think"))
    conn.send.assert_not_called()
    em = EmailChannel.__new__(EmailChannel)
    await em.send(_msg(reasoning="think"))  # would raise on missing state if it went further
