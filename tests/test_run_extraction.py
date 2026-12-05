"""Tests for run.py: conversation persistence and disk-driven extraction."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from src.agent import conversation_store as cs
from src.agent.agent import Agent
from src.channels.base import IncomingMessage
from src.llm import LLMResponse


def _summary_response(slug: str, content: str = "Summary.") -> LLMResponse:
    return LLMResponse(
        text=json.dumps({
            "facts": [],
            "summary": {"topic_slug": slug, "content": content},
        }),
        tool_calls=None,
    )


def _history(user_count=3):
    msgs = []
    for i in range(user_count):
        msgs.append({"role": "user", "content": f"user message {i}"})
        msgs.append({"role": "assistant", "content": f"assistant reply {i}"})
    return msgs


@pytest.fixture
def memory_dir(agent_config):
    """Set up the memory dir with a taxonomy file."""
    mem = agent_config.context_dir / "memory"
    mem.mkdir(parents=True)
    (mem / "README.md").write_text("# Memory\n")
    return mem


async def _drive_worker_once(in_q: asyncio.Queue, out_q: asyncio.Queue, agent):
    import src.worker as worker_module
    task = asyncio.create_task(worker_module.agent_worker(agent, in_q, out_q))
    await asyncio.wait_for(out_q.get(), timeout=2.0)
    for _ in range(20):
        await asyncio.sleep(0)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


# --- _extract_conversation: disk-driven single-conversation extraction ----

@pytest.mark.asyncio
async def test_extract_conversation_writes_summary_and_stamps_metadata(
    agent_config, memory_dir,
):
    from src.memory_loops import _extract_conversation

    agent = Agent(agent_config)
    cs.save(agent_config.context_dir, "sess-x", _history())

    with patch("src.memory_extractor.call_llm", new_callable=AsyncMock,
               return_value=_summary_response("first-topic")):
        await _extract_conversation(agent, "sess-x")

    record = cs.load(agent_config.context_dir, "sess-x")
    assert record["last_extracted_at"] is not None
    assert record["archive_path"].endswith("first-topic.md")
    archives = memory_dir / "archives" / "conversations"
    assert len(list(archives.glob("*.md"))) == 1


@pytest.mark.asyncio
async def test_extract_conversation_reuses_archive_path(agent_config, memory_dir):
    from src.memory_loops import _extract_conversation

    agent = Agent(agent_config)
    archives = memory_dir / "archives" / "conversations"
    cs.save(agent_config.context_dir, "sess-x", _history())

    with patch("src.memory_extractor.call_llm", new_callable=AsyncMock,
               return_value=_summary_response("first", "version 1")):
        await _extract_conversation(agent, "sess-x")
    first_path = cs.load(agent_config.context_dir, "sess-x")["archive_path"]

    with patch("src.memory_extractor.call_llm", new_callable=AsyncMock,
               return_value=_summary_response("different", "version 2")):
        await _extract_conversation(agent, "sess-x")

    assert cs.load(agent_config.context_dir, "sess-x")["archive_path"] == first_path
    assert len(list(archives.glob("*.md"))) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [
    LLMResponse(text="not json", tool_calls=None),
    LLMResponse(text="", tool_calls=None),
    RuntimeError("rate limited"),
])
async def test_failed_extraction_is_not_stamped_and_gives_up_after_cap(
    agent_config, memory_dir, reply,
):
    from src.memory_loops import _MAX_EXTRACT_ATTEMPTS, _extract_conversation

    agent = Agent(agent_config)
    ctx = agent_config.context_dir
    cs.save(ctx, "sess-x", _history())
    mock = AsyncMock(side_effect=reply) if isinstance(reply, Exception) \
        else AsyncMock(return_value=reply)

    with patch("src.memory_extractor.call_llm", mock):
        for _ in range(_MAX_EXTRACT_ATTEMPTS - 1):
            await _extract_conversation(agent, "sess-x")
            assert cs.load(ctx, "sess-x")["last_extracted_at"] is None
        later = datetime.now(timezone.utc) + timedelta(hours=1)
        assert cs.due_for_extraction(ctx, now=later) == ["sess-x"]
        await _extract_conversation(agent, "sess-x")

    assert cs.load(ctx, "sess-x")["last_extracted_at"] is not None


@pytest.mark.asyncio
async def test_permanent_skip_is_stamped(agent_config, memory_dir):
    from src.memory_loops import _extract_conversation

    agent = Agent(agent_config)
    cs.save(agent_config.context_dir, "sess-x", _history(user_count=1))
    with patch("src.memory_extractor.call_llm", new_callable=AsyncMock) as llm:
        await _extract_conversation(agent, "sess-x")
    llm.assert_not_called()
    assert cs.load(agent_config.context_dir, "sess-x")["last_extracted_at"] is not None


@pytest.mark.asyncio
async def test_one_mail_and_a_reply_is_archived(agent_config, memory_dir):
    from src.memory_loops import _extract_conversation

    agent = Agent(agent_config)
    ctx = agent_config.context_dir
    cs.save(ctx, "mail-1", _history(user_count=1), channel="email")
    later = datetime.now(timezone.utc) + timedelta(hours=1)
    assert cs.due_for_extraction(ctx, now=later) == ["mail-1"]
    with patch("src.memory_extractor.call_llm", new_callable=AsyncMock,
               return_value=_summary_response("mail-topic")):
        await _extract_conversation(agent, "mail-1")
    assert cs.load(ctx, "mail-1")["archive_path"].endswith("mail-topic.md")


def test_email_thread_without_reply_is_not_due(agent_config):
    ctx = agent_config.context_dir
    cs.save(ctx, "mail-2", [{"role": "user", "content": "hello"}], channel="email")
    later = datetime.now(timezone.utc) + timedelta(hours=1)
    assert cs.due_for_extraction(ctx, now=later) == []


@pytest.mark.asyncio
async def test_extract_conversation_missing_file_is_noop(agent_config, memory_dir):
    from src.memory_loops import _extract_conversation

    agent = Agent(agent_config)
    with patch("src.memory_extractor.call_llm", new_callable=AsyncMock) as mock_llm:
        await _extract_conversation(agent, "does-not-exist")
        mock_llm.assert_not_called()


# --- periodic_extraction: disk-driven, gated ------------------------------

@pytest.mark.asyncio
async def test_extraction_pass_extracts_settled_conversation(agent_config, memory_dir):
    from src.memory_loops import _run_extraction_pass

    agent = Agent(agent_config)
    stale = datetime.now(timezone.utc) - timedelta(minutes=10)
    cs.save(agent_config.context_dir, "settled", _history(), now=stale)

    with patch("src.memory_extractor.call_llm", new_callable=AsyncMock,
               return_value=_summary_response("settled-topic")):
        await _run_extraction_pass(agent)

    assert cs.load(agent_config.context_dir, "settled")["last_extracted_at"] is not None


@pytest.mark.asyncio
async def test_extraction_pass_skips_fresh_conversation(agent_config, memory_dir):
    from src.memory_loops import _run_extraction_pass

    agent = Agent(agent_config)
    cs.save(agent_config.context_dir, "fresh", _history())  # updated just now

    with patch("src.memory_extractor.call_llm", new_callable=AsyncMock) as mock_llm:
        await _run_extraction_pass(agent)
        mock_llm.assert_not_called()

    assert cs.load(agent_config.context_dir, "fresh")["last_extracted_at"] is None


@pytest.mark.asyncio
async def test_periodic_extraction_survives_pass_error(agent_config, caplog):
    """A filesystem error in the pass body (e.g. OSError from walking the
    conversations dir) must be logged and swallowed so the loop lives to the
    next tick instead of killing the run.py TaskGroup — parity with
    periodic_dreaming's guard."""
    import logging

    from src.memory_loops import periodic_extraction

    agent = Agent(agent_config)

    calls = 0
    raised = asyncio.Event()

    async def boom(_agent):
        nonlocal calls
        calls += 1
        raised.set()
        raise OSError("disk full")

    with patch("src.memory_loops._run_extraction_pass", side_effect=boom):
        with caplog.at_level(logging.ERROR, logger="run"):
            task = asyncio.create_task(periodic_extraction([agent], interval_sec=0))
            try:
                await asyncio.wait_for(raised.wait(), timeout=2.0)
                # Let the loop spin a few more ticks; a bare raise would have
                # already terminated the coroutine.
                for _ in range(20):
                    await asyncio.sleep(0)
                assert not task.done()
            finally:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    assert calls >= 1
    assert any("extraction pass failed" in r.message for r in caplog.records)


# --- delete (clear/reset): force-extract, then remove the transcript ------

@pytest.mark.asyncio
async def test_delete_command_extracts_then_removes_transcript(
    agent_config, memory_dir,
):
    archives = memory_dir / "archives" / "conversations"
    agent = Agent(agent_config)
    agent.sessions["cli"] = _history()
    agent._get_session_prompt("cli")
    cs.save(agent_config.context_dir, "cli", _history())

    in_q: asyncio.Queue = asyncio.Queue()
    out_q: asyncio.Queue = asyncio.Queue()
    await in_q.put(IncomingMessage(
        content="", channel="cli", session_id="cli", reply_address={},
        command="clear",
    ))

    with patch("src.memory_extractor.call_llm", new_callable=AsyncMock,
               return_value=_summary_response("final", "final summary")):
        await _drive_worker_once(in_q, out_q, agent)

    # Transcript removed, but the memory summary survives.
    assert cs.load(agent_config.context_dir, "cli") is None
    assert "cli" not in agent.sessions
    # The cleared conversation's frozen system prompt goes with it, so the
    # next conversation on this fixed session id rebuilds from disk.
    assert "cli" not in agent._session_prompts
    mds = list(archives.glob("*.md"))
    assert len(mds) == 1
    assert "final summary" in mds[0].read_text()


@pytest.mark.asyncio
async def test_delete_command_extracts_disk_only_conversation(
    agent_config, memory_dir,
):
    """A conversation that is only on disk (not active in memory) is still
    summarized before deletion."""
    archives = memory_dir / "archives" / "conversations"
    agent = Agent(agent_config)
    cs.save(agent_config.context_dir, "past", _history())  # not in agent.sessions

    in_q: asyncio.Queue = asyncio.Queue()
    out_q: asyncio.Queue = asyncio.Queue()
    await in_q.put(IncomingMessage(
        content="", channel="portal", session_id="past", reply_address={},
        command="clear",
    ))

    with patch("src.memory_extractor.call_llm", new_callable=AsyncMock,
               return_value=_summary_response("archived")):
        await _drive_worker_once(in_q, out_q, agent)

    assert cs.load(agent_config.context_dir, "past") is None
    assert len(list(archives.glob("*.md"))) == 1


# --- agent_worker persists the conversation after each turn ---------------

@pytest.mark.asyncio
async def test_agent_worker_persists_conversation_after_turn(agent_config, memory_dir):
    agent = Agent(agent_config)

    in_q: asyncio.Queue = asyncio.Queue()
    out_q: asyncio.Queue = asyncio.Queue()
    await in_q.put(IncomingMessage(
        content="hello there", channel="cli", session_id="cli", reply_address={},
    ))

    with patch("src.agent.agent.call_llm", new_callable=AsyncMock,
               return_value=LLMResponse(text="hi back", tool_calls=None)):
        await _drive_worker_once(in_q, out_q, agent)

    record = cs.load(agent_config.context_dir, "cli")
    assert record is not None
    assert record["history"][0]["content"] == "hello there"
    assert record["history"][-1]["content"] == "hi back"


# --- extract command: force immediate extraction --------------------------

@pytest.mark.asyncio
async def test_extract_command_writes_summary(agent_config, memory_dir):
    archives = memory_dir / "archives" / "conversations"
    agent = Agent(agent_config)
    agent.sessions["cli"] = _history()

    in_q: asyncio.Queue = asyncio.Queue()
    out_q: asyncio.Queue = asyncio.Queue()
    await in_q.put(IncomingMessage(
        content="", channel="cli", session_id="cli", reply_address={},
        command="extract",
    ))

    with patch("src.memory_extractor.call_llm", new_callable=AsyncMock,
               return_value=_summary_response("explicit-extract")):
        await _drive_worker_once(in_q, out_q, agent)

    mds = list(archives.glob("*.md"))
    assert len(mds) == 1
    assert mds[0].name.endswith("explicit-extract.md")
    # Session not removed by extract (only delete removes it).
    assert "cli" in agent.sessions


# --- slash dispatch (unchanged behaviour) ---------------------------------

@pytest.mark.asyncio
async def test_slash_help_is_dispatched_in_agent_worker(agent_config, memory_dir):
    agent = Agent(agent_config)
    in_q: asyncio.Queue = asyncio.Queue()
    out_q: asyncio.Queue = asyncio.Queue()
    await in_q.put(IncomingMessage(
        content="/help", channel="cli", session_id="cli",
        reply_address={}, command="slash",
    ))
    await _drive_worker_once(in_q, out_q, agent)
    assert out_q.empty()


@pytest.mark.asyncio
async def test_slash_clear_loops_through_in_queue(agent_config, memory_dir):
    """`/clear` enqueues a synthetic command=clear message that the next
    worker iteration processes — extracting and removing the conversation."""
    archives = memory_dir / "archives" / "conversations"
    agent = Agent(agent_config)
    agent.sessions["cli"] = _history()
    cs.save(agent_config.context_dir, "cli", _history())

    in_q: asyncio.Queue = asyncio.Queue()
    out_q: asyncio.Queue = asyncio.Queue()
    await in_q.put(IncomingMessage(
        content="/clear", channel="cli", session_id="cli",
        reply_address={}, command="slash",
    ))

    with patch("src.memory_extractor.call_llm", new_callable=AsyncMock,
               return_value=_summary_response("cleared")):
        await _drive_worker_once(in_q, out_q, agent)

    assert "cli" not in agent.sessions
    assert cs.load(agent_config.context_dir, "cli") is None
    assert len(list(archives.glob("*.md"))) == 1


# --- scratch (ephemeral) session behavior ---------------------------------

@pytest.mark.asyncio
async def test_scratch_turn_is_not_persisted(agent_config, memory_dir):
    """A turn on the scratch session must never reach context/conversations/.

    The scratch slot lives only in agent.sessions so multi-turn works, but
    the disk store stays empty for it.
    """
    agent = Agent(agent_config)

    in_q: asyncio.Queue = asyncio.Queue()
    out_q: asyncio.Queue = asyncio.Queue()
    await in_q.put(IncomingMessage(
        content="polish this", channel="portal", session_id="scratch",
        reply_address={},
    ))

    with patch("src.agent.agent.call_llm", new_callable=AsyncMock,
               return_value=LLMResponse(text="polished", tool_calls=None)):
        await _drive_worker_once(in_q, out_q, agent)

    assert cs.load(agent_config.context_dir, "scratch") is None
    # Active session still in memory so a follow-up turn has context.
    assert "scratch" in agent.sessions
    assert agent.sessions["scratch"][-1]["content"] == "polished"


@pytest.mark.asyncio
async def test_scratch_discard_pops_session_without_extracting(
    agent_config, memory_dir,
):
    """scratch_discard wipes in-memory state and never invokes extraction."""
    archives = memory_dir / "archives" / "conversations"
    agent = Agent(agent_config)
    agent.sessions["scratch"] = _history()

    in_q: asyncio.Queue = asyncio.Queue()
    out_q: asyncio.Queue = asyncio.Queue()
    await in_q.put(IncomingMessage(
        content="", channel="portal", session_id="scratch", reply_address={},
        command="scratch_discard",
    ))

    with patch("src.memory_extractor.call_llm", new_callable=AsyncMock) as mock_llm:
        await _drive_worker_once(in_q, out_q, agent)
        mock_llm.assert_not_called()

    assert "scratch" not in agent.sessions
    assert not list(archives.glob("*.md"))
    assert cs.load(agent_config.context_dir, "scratch") is None


@pytest.mark.asyncio
async def test_scratch_discard_with_no_session_is_noop(agent_config, memory_dir):
    """A discard before scratch has ever been used must not error."""
    agent = Agent(agent_config)
    assert "scratch" not in agent.sessions

    in_q: asyncio.Queue = asyncio.Queue()
    out_q: asyncio.Queue = asyncio.Queue()
    await in_q.put(IncomingMessage(
        content="", channel="portal", session_id="scratch", reply_address={},
        command="scratch_discard",
    ))

    with patch("src.memory_extractor.call_llm", new_callable=AsyncMock) as mock_llm:
        await _drive_worker_once(in_q, out_q, agent)
        mock_llm.assert_not_called()

    assert "scratch" not in agent.sessions


@pytest.mark.asyncio
async def test_clear_command_on_scratch_does_not_extract(agent_config, memory_dir):
    """Belt-and-braces: even if a `clear` arrives for scratch (legacy clients,
    misrouted frames), it must not summarize. Scratch never produces memory.
    """
    archives = memory_dir / "archives" / "conversations"
    agent = Agent(agent_config)
    agent.sessions["scratch"] = _history()

    in_q: asyncio.Queue = asyncio.Queue()
    out_q: asyncio.Queue = asyncio.Queue()
    await in_q.put(IncomingMessage(
        content="", channel="portal", session_id="scratch", reply_address={},
        command="clear",
    ))

    with patch("src.memory_extractor.call_llm", new_callable=AsyncMock) as mock_llm:
        await _drive_worker_once(in_q, out_q, agent)
        mock_llm.assert_not_called()

    assert "scratch" not in agent.sessions
    assert not list(archives.glob("*.md"))


@pytest.mark.asyncio
async def test_slash_malformed_frame_is_dropped(agent_config, memory_dir, caplog):
    import logging
    import src.worker as worker_module

    agent = Agent(agent_config)
    in_q: asyncio.Queue = asyncio.Queue()
    out_q: asyncio.Queue = asyncio.Queue()

    for content in ("", "hello no slash", "/"):
        await in_q.put(IncomingMessage(
            content=content, channel="cli", session_id="cli",
            reply_address={}, command="slash",
        ))

    task = asyncio.create_task(worker_module.agent_worker(agent, in_q, out_q))
    with caplog.at_level(logging.WARNING, logger="run"):
        for _ in range(50):
            if in_q.empty():
                break
            await asyncio.sleep(0.01)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    assert out_q.empty()
    drops = [r for r in caplog.records if "malformed slash" in r.message]
    assert len(drops) == 3


# --- idle session eviction -------------------------------------------------

def _evict_setup(agent_config, session_id="sess-x"):
    agent = Agent(agent_config)
    history = _history()
    cs.save(agent_config.context_dir, session_id, history,
            now=datetime.now(timezone.utc) - timedelta(hours=2))
    agent.sessions[session_id] = history
    return agent


def test_idle_session_is_evicted_and_reloads_from_disk(agent_config):
    agent = _evict_setup(agent_config)
    assert agent.evict_idle_sessions(3600) == ["sess-x"]
    assert "sess-x" not in agent.sessions
    assert cs.load(agent_config.context_dir, "sess-x")["history"] == _history()


def test_recent_session_is_kept(agent_config):
    agent = _evict_setup(agent_config)
    cs.save(agent_config.context_dir, "sess-x", _history())
    assert agent.evict_idle_sessions(3600) == []
    assert "sess-x" in agent.sessions


def test_running_session_is_not_evicted(agent_config):
    agent = _evict_setup(agent_config)
    agent._running_sessions.add("sess-x")
    assert agent.evict_idle_sessions(3600) == []
    assert "sess-x" in agent.sessions


def test_session_without_saved_transcript_is_kept(agent_config):
    agent = Agent(agent_config)
    agent.sessions["unsaved"] = _history()
    assert agent.evict_idle_sessions(0) == []


@pytest.mark.asyncio
async def test_scheduled_session_is_forgotten_after_the_run(agent_config):
    from src.scheduler import _run_task

    agent = Agent(agent_config)

    async def fake_handle(message, session_id, system_task_prompt=None, **kw):
        agent.sessions[session_id] = _history()

    with patch.object(agent, "handle", side_effect=fake_handle), \
         patch("src.scheduler.engine.mark_run"):
        await _run_task(agent, agent_config, "t1", "sched:t1:1", "do it")

    assert "sched:t1:1" not in agent.sessions


@pytest.mark.asyncio
async def test_rename_command_sets_the_title_and_acks(agent_config, memory_dir):
    agent = Agent(agent_config)
    cs.save(agent_config.context_dir, "sess-x", _history())
    in_q, out_q = asyncio.Queue(), asyncio.Queue()
    await in_q.put(IncomingMessage(
        content="Quarterly plan", channel="local_web", session_id="sess-x",
        reply_address={}, command="rename",
    ))
    await _drive_worker_once(in_q, out_q, agent)
    assert cs.list_conversations(agent_config.context_dir)[0]["title"] == "Quarterly plan"


# --- a failed turn is marked ------------------------------------------------

async def _final_for(agent, handle_side_effect):
    in_q, out_q = asyncio.Queue(), asyncio.Queue()
    await in_q.put(IncomingMessage(content="hi", channel="local_web", session_id="s1", reply_address={}))
    import run as run_module
    with patch.object(agent, "handle", side_effect=handle_side_effect):
        task = asyncio.create_task(run_module.agent_worker(agent, in_q, out_q))
        out = await asyncio.wait_for(out_q.get(), timeout=2.0)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    return out


@pytest.mark.asyncio
async def test_a_crash_in_the_turn_is_marked_as_an_error(agent_config, memory_dir):
    out = await _final_for(Agent(agent_config), RuntimeError("boom"))
    assert out.outcome == "failed" and out.content.startswith("Sorry")


@pytest.mark.asyncio
async def test_an_error_reply_from_the_agent_is_marked(agent_config, memory_dir):
    async def fails(content, session_id, metadata=None, **kw):
        metadata["outcome"] = "failed"
        return "Sorry, the conversation is too long. Please start a new thread."
    out = await _final_for(Agent(agent_config), fails)
    assert out.outcome == "failed"


@pytest.mark.asyncio
async def test_a_normal_reply_is_not_marked(agent_config, memory_dir):
    async def fine(content, session_id, **kw):
        return "all good"
    out = await _final_for(Agent(agent_config), fine)
    assert out.outcome is None
