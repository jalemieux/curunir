import json

from src import artifacts
from src.local_ui import readers
from src.turn_context import TurnContext, current_turn


def _gen(agent_config):
    root = artifacts.generated_root(agent_config)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _lines(agent_config):
    return [json.loads(l) for l in (artifacts.generated_root(agent_config) / artifacts.INDEX_NAME).read_text().splitlines()]


def test_write_records_the_exact_path(agent_config):
    root = _gen(agent_config)
    (root / "a.md").write_text("x")
    artifacts.note_tool_call(agent_config, "write", {"file_path": str(root / "a.md")}, "s1", "tc1", 0)
    (line,) = _lines(agent_config)
    assert (line["relpath"], line["session_id"], line["tool_call_id"]) == ("a.md", "s1", "tc1")


def test_write_outside_generated_records_nothing(agent_config, tmp_path):
    _gen(agent_config)
    (tmp_path / "other.md").write_text("x")
    artifacts.note_tool_call(agent_config, "write", {"file_path": str(tmp_path / "other.md")}, "s1", "tc1", 0)
    assert not (artifacts.generated_root(agent_config) / artifacts.INDEX_NAME).exists()


def test_bash_records_files_changed_during_the_call(agent_config):
    import time
    root = _gen(agent_config)
    (root / "old.md").write_text("old")
    since = time.time_ns() + 10_000_000_000  # old.md is older than the call
    (root / "sub").mkdir()
    (root / "sub" / "new.pdf").write_text("new")
    artifacts.note_tool_call(agent_config, "bash", {"command": "x"}, "s1", "tc2", 0)
    assert {l["relpath"] for l in _lines(agent_config)} == {"old.md", "sub/new.pdf"}
    # with a start time after both files, nothing is recorded
    (root / artifacts.INDEX_NAME).unlink()
    artifacts.note_tool_call(agent_config, "bash", {"command": "x"}, "s1", "tc2", since)
    assert not (root / artifacts.INDEX_NAME).exists()


def test_edit_and_attach_record_nothing(agent_config):
    root = _gen(agent_config)
    (root / "a.md").write_text("x")
    for name in ("edit", "attach"):
        artifacts.note_tool_call(agent_config, name, {"file_path": str(root / "a.md")}, "s1", "tc", 0)
    assert not (root / artifacts.INDEX_NAME).exists()


def test_first_line_for_a_path_wins(agent_config):
    root = _gen(agent_config)
    (root / "a.md").write_text("x")
    artifacts.note_tool_call(agent_config, "write", {"file_path": str(root / "a.md")}, "s1", "tc1", 0)
    artifacts.note_tool_call(agent_config, "write", {"file_path": str(root / "a.md")}, "s2", "tc2", 0)
    assert len(_lines(agent_config)) == 1
    assert artifacts.load_index(agent_config)["a.md"]["session_id"] == "s1"


def test_sub_agent_write_is_recorded_under_the_users_turn(agent_config):
    root = _gen(agent_config)
    (root / "a.md").write_text("x")
    token = current_turn.set(TurnContext(channel="ws", session_id="user-session", reply_address={}))
    try:
        artifacts.note_tool_call(agent_config, "write", {"file_path": str(root / "a.md")}, "sub-uuid", "tc", 0)
    finally:
        current_turn.reset(token)
    assert artifacts.load_index(agent_config)["a.md"]["session_id"] == "user-session"


def test_listing_marks_old_files_and_filters_by_session(agent_config):
    root = _gen(agent_config)
    (root / "old.md").write_text("old")
    (root / "mine.md").write_text("mine")
    (root / "theirs.md").write_text("theirs")
    artifacts.note_tool_call(agent_config, "write", {"file_path": str(root / "mine.md")}, "s1", "tc1", 0)
    artifacts.note_tool_call(agent_config, "write", {"file_path": str(root / "theirs.md")}, "s2", "tc2", 0)
    rows = {r["name"]: r for r in readers.generated_files(agent_config)}
    assert rows["old.md"]["session_id"] is None and rows["old.md"]["tool_call_id"] is None
    assert rows["mine.md"]["session_id"] == "s1" and rows["mine.md"]["created_at"] is not None
    assert [r["name"] for r in readers.generated_files(agent_config, "s1")] == ["mine.md"]


def test_a_malformed_index_line_is_skipped(agent_config):
    root = _gen(agent_config)
    (root / artifacts.INDEX_NAME).write_text('not json\n{"relpath": "a.md", "session_id": "s"}\n')
    assert list(artifacts.load_index(agent_config)) == ["a.md"]


async def test_agent_loop_records_a_written_file_under_its_session(agent_config):
    from unittest.mock import AsyncMock, patch

    from src.agent.agent import Agent
    from src.llm import LLMResponse

    target = _gen(agent_config) / "report.md"
    call = LLMResponse(text=None, tool_calls=[{
        "id": "call_9", "type": "function",
        "function": {"name": "write", "arguments": json.dumps({"file_path": str(target), "content": "hi"})},
    }])
    with patch("src.agent.agent.call_llm", new_callable=AsyncMock,
               side_effect=[call, LLMResponse(text="Done", tool_calls=None)]):
        await Agent(agent_config).handle("make a report", "sched:daily-brief:1700000000")
    entry = artifacts.load_index(agent_config)["report.md"]
    # the full session id, not the 8-character log prefix
    assert (entry["session_id"], entry["tool_call_id"]) == ("sched:daily-brief:1700000000", "call_9")
