from src.channels.base import OutgoingMessage
from src.channels.frames import agent_message_frame, audio_frame, hello_frame, reply_frame


def _msg(**kw):
    return OutgoingMessage(content="hi", channel="ws", session_id="s", reply_address={}, **kw)


def test_hello_frame_minimal():
    assert hello_frame("s1") == {"type": "hello", "session_id": "s1"}


def test_hello_frame_with_everything():
    agents = [{"name": "a", "default": True}]
    assert hello_frame("s1", model="m", persona="p", agents=agents) == {
        "type": "hello", "session_id": "s1", "model": "m", "persona": "p", "agents": agents,
    }


def test_reply_frame_plain():
    assert reply_frame(_msg()) == {
        "content": "hi", "tool_calls": None, "final": True, "delta": False,
        "attachments": None, "workflow": None, "stats": None,
    }


def test_reply_frame_optional_fields():
    frame = reply_frame(_msg(agent="a", segment=0, attachments=[{"name": "f"}], delta=True, final=False))
    assert frame["agent"] == "a"
    assert frame["segment"] == 0
    assert frame["attachments"] == [{"name": "f"}]
    assert "session_id" not in frame and "handoffs" not in frame


def test_audio_frame():
    audio = {"type": "audio_chunk", "seq": 1}
    assert audio_frame(_msg(audio=audio)) == audio
    assert audio_frame(_msg(audio=audio, agent="a")) == {**audio, "agent": "a"}


def test_agent_message_frame():
    assert agent_message_frame({"session_id": "s"}) == {"type": "agent_message", "payload": {"session_id": "s"}}


def test_reply_frame_marks_a_failed_turn_and_only_then():
    assert reply_frame(_msg(error=True))["error"] is True
    assert "error" not in reply_frame(_msg())
