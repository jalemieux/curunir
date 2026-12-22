# tests/test_agent.py
import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest

from src.agent import conversation_store as cs
from src.agent.system_prompt import build_static_prompt
from src.agent.agent import (
    Agent,
    _arg_parse_error_message,
    _cap_tool_result,
    _estimate_chars,
    _is_context_overflow,
    _stub_missing_tool_responses,
    _trim_history,
)
from src.llm import LLMResponse


@pytest.fixture
def agent(agent_config):
    return Agent(agent_config)


def _real_user_msgs(messages):
    """User messages sent to the LLM, excluding the ephemeral per-turn
    'Current date/time:' note that handle() appends as a trailing user note."""
    out = []
    for m in messages:
        if m.get("role") != "user":
            continue
        content = m.get("content")
        if isinstance(content, str) and content.startswith("Current date/time:"):
            continue
        out.append(m)
    return out


class TestConversationPersistence:
    def test_construction_does_not_bulk_load_conversations(self, agent_config):
        """Past conversations on disk are NOT rehydrated into agent.sessions."""
        cs.save(agent_config.context_dir, "old-sess",
                [{"role": "user", "content": "hi"}])
        agent = Agent(agent_config)
        assert agent.sessions == {}

    def test_conversations_snapshot_lists_persisted_conversations(self, agent):
        cs.save(agent.config.context_dir, "a", [{"role": "user", "content": "first"}])
        cs.save(agent.config.context_dir, "b", [{"role": "user", "content": "second"}])
        snap = agent.conversations_snapshot()
        assert {c["session_id"] for c in snap} == {"a", "b"}
        assert all("history" not in c for c in snap)

    def test_conversations_snapshot_excludes_email_conversations(self, agent):
        cs.save(agent.config.context_dir, "web", [{"role": "user", "content": "hi"}],
                channel="ws")
        cs.save(agent.config.context_dir, "mail", [{"role": "user", "content": "hi"}],
                channel="email")
        cs.save(agent.config.context_dir, "legacy", [{"role": "user", "content": "hi"}])
        snap = agent.conversations_snapshot()
        assert {c["session_id"] for c in snap} == {"web", "legacy"}

    def test_conversations_snapshot_excludes_scratch(self, agent):
        """The Scratch slot is ephemeral and never belongs in the sidebar list.

        If a scratch transcript ever leaked to disk (regression check), the
        snapshot must still hide it — the portal renders Scratch as its own
        pinned slot, not as a conversation row.
        """
        cs.save(agent.config.context_dir, "web", [{"role": "user", "content": "hi"}],
                channel="portal")
        cs.save(agent.config.context_dir, "scratch", [{"role": "user", "content": "hi"}],
                channel="portal")
        snap = agent.conversations_snapshot()
        assert {c["session_id"] for c in snap} == {"web"}

    def test_history_snapshot_lazy_loads_unknown_session(self, agent):
        """history_snapshot for a session absent from memory loads it from disk."""
        cs.save(agent.config.context_dir, "disk-only", [
            {"role": "user", "content": "remembered question"},
            {"role": "assistant", "content": "remembered answer"},
        ])
        assert "disk-only" not in agent.sessions
        snap = agent.history_snapshot("disk-only")
        assert [m["content"] for m in snap] == [
            "remembered question", "remembered answer"]

    async def test_handle_lazy_loads_prior_history_to_resume(self, agent):
        """Resuming a persisted conversation continues its prior history."""
        cs.save(agent.config.context_dir, "resumed", [
            {"role": "user", "content": "earlier turn"},
            {"role": "assistant", "content": "earlier reply"},
        ])
        resp = LLMResponse(text="new reply", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=resp):
            await agent.handle("new turn", "resumed")
        history = agent.sessions["resumed"]
        assert history[0]["content"] == "earlier turn"
        assert history[-2]["content"] == "new turn"
        assert history[-1]["content"] == "new reply"


class TestAgentHandle:
    async def test_returns_text_response(self, agent):
        mock_response = LLMResponse(text="Hello!", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response):
            result = await agent.handle("hi", "test-session")
        assert result == "Hello!"

    async def test_text_only_response_exits_after_one_iteration(self, agent):
        """A text-only response must exit the agent loop immediately.

        Regression for the loop-exit bug where a usage_store refactor moved
        the `if response.text: return` block outside the for-loop, causing
        the agent to re-call the LLM up to max_iterations times (and stream
        the same answer N times to the client) before returning
        'Iteration limit reached.'
        """
        mock_response = LLMResponse(text="done", tool_calls=None)
        with patch(
            "src.agent.agent.call_llm",
            new_callable=AsyncMock,
            return_value=mock_response,
        ) as mock_call:
            result = await agent.handle("hi", "s1")
        assert result == "done"
        assert mock_call.call_count == 1

    async def test_session_persistence(self, agent):
        response1 = LLMResponse(text="First", tool_calls=None)
        response2 = LLMResponse(text="Second", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, side_effect=[response1, response2]):
            await agent.handle("msg1", "s1")
            await agent.handle("msg2", "s1")
        history = agent.sessions["s1"]
        assert len(history) == 4  # user, assistant, user, assistant
        assert history[0]["content"] == "msg1"
        assert history[1]["content"] == "First"

    async def test_separate_sessions(self, agent):
        mock_response = LLMResponse(text="Reply", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response):
            await agent.handle("msg1", "session-a")
            await agent.handle("msg2", "session-b")
        assert len(agent.sessions["session-a"]) == 2
        assert len(agent.sessions["session-b"]) == 2

    async def test_executes_tool_calls(self, agent):
        tool_response = LLMResponse(
            text=None,
            tool_calls=[{
                "id": "call_1",
                "type": "function",
                "function": {"name": "bash", "arguments": json.dumps({"command": "echo tool_test"})},
            }],
        )
        text_response = LLMResponse(text="Done!", tool_calls=None)

        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, side_effect=[tool_response, text_response]):
            result = await agent.handle("run something", "s1")

        assert result == "Done!"
        history = agent.sessions["s1"]
        # user, assistant(tool_calls), tool, assistant(text)
        assert len(history) == 4
        assert history[1].get("tool_calls") is not None
        assert history[2]["role"] == "tool"
        assert "tool_test" in history[2]["content"]

    async def test_handles_combined_text_and_tool_calls(self, agent):
        combined = LLMResponse(
            text="Let me check",
            tool_calls=[{
                "id": "call_2",
                "type": "function",
                "function": {"name": "bash", "arguments": json.dumps({"command": "echo combined"})},
            }],
        )
        final = LLMResponse(text="All done", tool_calls=None)

        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, side_effect=[combined, final]):
            result = await agent.handle("check", "s1")

        assert result == "All done"
        # The combined response should have content preserved
        assert agent.sessions["s1"][1].get("content") == "Let me check"
        assert agent.sessions["s1"][1].get("tool_calls") is not None

    async def test_unparseable_tool_arguments_do_not_crash(self, agent):
        bad_args = '{"file_path": "/tmp/x", "content": "unterminated'
        bad_tool = LLMResponse(
            text=None,
            tool_calls=[{
                "id": "call_bad",
                "type": "function",
                "function": {"name": "write", "arguments": bad_args},
            }],
        )
        recovery = LLMResponse(text="recovered", tool_calls=None)

        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, side_effect=[bad_tool, recovery]):
            result = await agent.handle("write something", "s1")

        assert result == "recovered"
        history = agent.sessions["s1"]
        tool_msg = next(m for m in history if m.get("role") == "tool")
        assert tool_msg["tool_call_id"] == "call_bad"
        content = tool_msg["content"]
        assert "not valid JSON" in content
        # The corrective message must be actionable: echo the raw arg the model
        # sent (so a truncation is visible), name the tool, tell it to re-emit
        # the same call, and include the tool's parameter schema.
        assert bad_args in content
        assert "write" in content
        assert "re-emit" in content.lower()
        assert "file_path" in content  # from the write tool's schema

    async def test_tool_executor_exception_does_not_crash(self, agent):
        # A tool executor raising an unanticipated exception must become a
        # model-visible tool error, not propagate out of handle() and kill the
        # turn (the systemic backstop for the IDNA "label too long" crash).
        tool_response = LLMResponse(
            text=None,
            tool_calls=[{
                "id": "call_boom",
                "type": "function",
                "function": {"name": "web_fetch", "arguments": json.dumps({"url": "https://example.com"})},
            }],
        )
        recovery = LLMResponse(text="recovered after tool error", tool_calls=None)

        async def boom(*a, **k):
            raise RuntimeError("label too long")

        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, side_effect=[tool_response, recovery]), \
             patch("src.agent.agent.execute_tool_call", new=boom):
            result = await agent.handle("fetch something", "s1")

        assert result == "recovered after tool error"
        history = agent.sessions["s1"]
        tool_msg = next(m for m in history if m.get("role") == "tool")
        assert tool_msg["tool_call_id"] == "call_boom"
        assert "web_fetch" in tool_msg["content"]
        assert "label too long" in tool_msg["content"]

    async def test_on_tool_call_callback_raise_does_not_crash(self, agent):
        # The streaming callback is best-effort UI notification. A raise in it
        # must be logged and swallowed — never escape asyncio.gather and kill the
        # turn, and never stop the tool from executing (parity with the executor
        # backstop above).
        tool_response = LLMResponse(
            text=None,
            tool_calls=[{
                "id": "call_cb",
                "type": "function",
                "function": {"name": "bash", "arguments": json.dumps({"command": "echo cb_test"})},
            }],
        )
        recovery = LLMResponse(text="recovered after callback error", tool_calls=None)
        bad_callback = AsyncMock(side_effect=RuntimeError("ui socket exploded"))

        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, side_effect=[tool_response, recovery]):
            result = await agent.handle("run something", "s1", on_tool_call=bad_callback)

        assert result == "recovered after callback error"
        # The tool still ran despite the callback raising.
        history = agent.sessions["s1"]
        tool_msg = next(m for m in history if m.get("role") == "tool")
        assert tool_msg["tool_call_id"] == "call_cb"
        assert "cb_test" in tool_msg["content"]

    async def test_history_stays_schema_valid_when_batch_escapes(self, agent):
        # If any exception escapes the batch dispatch after the assistant
        # tool_calls message is appended, history must be repaired (every
        # tool_call_id gets a role: tool response) before it propagates, so the
        # persisted transcript is never schema-invalid.
        tool_response = LLMResponse(
            text=None,
            tool_calls=[
                {"id": "c1", "type": "function",
                 "function": {"name": "bash", "arguments": json.dumps({"command": "echo 1"})}},
                {"id": "c2", "type": "function",
                 "function": {"name": "bash", "arguments": json.dumps({"command": "echo 2"})}},
            ],
        )

        class Boom(BaseException):
            pass

        async def boom(*a, **k):
            # A BaseException bypasses the executor's `except Exception` backstop,
            # so it escapes gather and the whole batch dispatch — the worst case
            # for the dangling-tool_calls bug.
            raise Boom("boom")

        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=tool_response), \
             patch("src.agent.agent.execute_tool_call", new=boom):
            with pytest.raises(Boom):
                await agent.handle("run", "s1")

        history = agent.sessions["s1"]
        # The assistant tool_calls message is present, and every tool_call_id it
        # names has a matching role: tool response — schema-valid for resume.
        assistant = next(m for m in history if m.get("tool_calls"))
        answered = {m["tool_call_id"] for m in history if m.get("role") == "tool"}
        for tc in assistant["tool_calls"]:
            assert tc["id"] in answered

    async def test_empty_response_returns_error(self, agent):
        empty = LLMResponse(text=None, tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=empty) as mock_call:
            result = await agent.handle("hello", "s1")
        assert "error" in result.lower()
        # Empty triggers retry-then-nudge: 3 LLM calls before surfacing error.
        assert mock_call.await_count == 3

    async def test_empty_reply_is_saved_as_the_error_and_marks_the_turn_failed(self, agent):
        empty = LLMResponse(text=None, tool_calls=None)
        metadata: dict = {}
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=empty):
            result = await agent.handle("hello", "s1", metadata=metadata)
        last = agent.sessions["s1"][-1]
        assert last["role"] == "assistant" and last["content"] == result != ""
        assert metadata["outcome"] == "failed"

    async def test_nudge_is_not_saved_in_history(self, agent):
        empty = LLMResponse(text=None, tool_calls=None)
        good = LLMResponse(text="ok", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, side_effect=[empty, empty, good]):
            await agent.handle("hi", "s1")
        assert all(m.get("content") != "Continue." for m in agent.sessions["s1"])

    async def test_reply_cut_off_at_the_output_limit_is_not_sent_again(self, agent):
        agent.config.reasoning_effort = "low"   # nothing lower to ask for: the request would be the same
        cut_off = LLMResponse(text=None, tool_calls=None, finish_reason="length")
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=cut_off) as mock_call:
            result = await agent.handle("hello", "s1")
        assert mock_call.await_count == 1
        assert "output limit" in result
        history = agent.sessions["s1"]
        assert all(m.get("content") != "Continue." for m in history)

    async def test_empty_response_retries_once_and_recovers(self, agent):
        """A single transient empty response is retried and the second result is used."""
        empty = LLMResponse(text=None, tool_calls=None)
        good = LLMResponse(text="recovered", tool_calls=None)
        with patch(
            "src.agent.agent.call_llm",
            new_callable=AsyncMock,
            side_effect=[empty, good],
        ) as mock_call:
            result = await agent.handle("hi", "s1")
        assert result == "recovered"
        assert mock_call.await_count == 2
        # No "Continue." nudge should have been appended since retry succeeded.
        user_msgs = [m for m in agent.sessions["s1"] if m.get("role") == "user"]
        assert all(m.get("content") != "Continue." for m in user_msgs)

    async def test_empty_response_nudges_with_continue_after_retry_fails(self, agent):
        """Two empty responses in a row trigger a 'Continue.' nudge before the third call."""
        empty = LLMResponse(text=None, tool_calls=None)
        good = LLMResponse(text="kept going", tool_calls=None)

        seen_messages: list[list[dict]] = []

        async def fake_call_llm(model, messages, tools, **kw):
            seen_messages.append(list(messages))
            return [empty, empty, good][len(seen_messages) - 1]

        with patch("src.agent.agent.call_llm", new=fake_call_llm):
            result = await agent.handle("hi", "s1")

        assert result == "kept going"
        assert len(seen_messages) == 3
        # Third call must include the "Continue." nudge as the last real user
        # turn (the trailing live-time note sits after it, outside history).
        assert _real_user_msgs(seen_messages[2])[-1] == {"role": "user", "content": "Continue."}
        # First two calls must NOT include the nudge yet.
        assert _real_user_msgs(seen_messages[0])[-1].get("content") != "Continue."
        assert _real_user_msgs(seen_messages[1])[-1].get("content") != "Continue."

    async def test_empty_response_after_attachment_returns_empty(self, agent):
        """If the agent already attached a file this turn, an empty terminal
        response is fine — the attachment is the reply, not an error."""
        empty = LLMResponse(text=None, tool_calls=None)
        attachments = [{"filename": "report.md", "path": "/tmp/report.md",
                        "mime_type": "text/markdown", "size": 42}]
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=empty):
            result = await agent.handle("hi", "s1", attachments=attachments)
        assert result == ""

    async def test_quota_exceeded_returns_friendly_message(self, agent):
        """A 403 quota error from the LLM provider should surface a friendly
        message instead of bubbling up as a generic processing error."""
        import litellm

        exc = litellm.APIError(
            status_code=403,
            message="Key limit exceeded (monthly limit)",
            llm_provider="openrouter",
            model="test",
        )
        with patch(
            "src.agent.agent.call_llm",
            new_callable=AsyncMock,
            side_effect=exc,
        ):
            result = await agent.handle("hi", "s1")
        assert "quota" in result.lower()

    async def test_insufficient_credits_returns_friendly_message(self, agent):
        """A 402 insufficient-credits error should surface a friendly, provider-
        neutral message instead of the generic processing error."""
        import litellm

        exc = litellm.APIError(
            status_code=402,
            message="Insufficient credits. Add more using https://openrouter.ai/settings/credits",
            llm_provider="openrouter",
            model="test",
        )
        with patch(
            "src.agent.agent.call_llm",
            new_callable=AsyncMock,
            side_effect=exc,
        ):
            result = await agent.handle("hi", "s1")
        assert "credits" in result.lower()
        assert "openrouter" not in result.lower()

    async def test_request_cancel_returns_false_when_no_session_running(self, agent):
        assert agent.request_cancel("nope") is False

    async def test_cancel_interrupts_loop_between_iterations(self, agent_config):
        """Setting the cancel event mid-flight stops the loop on the next iteration."""
        agent_config.max_iterations = 10
        agent = Agent(agent_config)

        tool_response = LLMResponse(
            text=None,
            tool_calls=[{
                "id": "call_x",
                "type": "function",
                "function": {"name": "bash", "arguments": json.dumps({"command": "echo x"})},
            }],
        )

        call_count = 0

        async def fake_call_llm(*a, **kw):
            nonlocal call_count
            call_count += 1
            # Trigger interrupt after the first LLM call returns; the second
            # iteration should observe it at the top of the loop and stop.
            if call_count == 1:
                agent.request_cancel("s1")
            return tool_response

        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, side_effect=fake_call_llm):
            result = await agent.handle("run", "s1")

        assert result == "(interrupted)"
        assert call_count == 1
        # Cleanup happened
        assert "s1" not in agent._running_sessions
        assert "s1" not in agent._cancel_events

    async def test_cancel_mid_batch_pads_remaining_tools_with_stubs(self, agent_config):
        """When cancel fires mid-batch, the remaining tool calls in the same
        batch are stubbed with '(interrupted)' so every tool_call_id has a
        matching tool response — required by the chat schema."""
        agent_config.max_iterations = 10
        agent = Agent(agent_config)

        tool_response = LLMResponse(
            text=None,
            tool_calls=[
                {"id": "c1", "type": "function",
                 "function": {"name": "bash", "arguments": json.dumps({"command": "echo 1"})}},
                {"id": "c2", "type": "function",
                 "function": {"name": "bash", "arguments": json.dumps({"command": "echo 2"})}},
                {"id": "c3", "type": "function",
                 "function": {"name": "bash", "arguments": json.dumps({"command": "echo 3"})}},
            ],
        )

        execute_call_count = 0

        async def fake_execute(name, args, config, attachments=None, on_tool_call=None, **kwargs):
            nonlocal execute_call_count
            execute_call_count += 1
            if execute_call_count == 1:
                agent.request_cancel("s1")
            return f"result-{execute_call_count}"

        with patch("src.agent.agent.execute_tool_call", new=fake_execute), \
             patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=tool_response):
            result = await agent.handle("run", "s1")

        assert result == "(interrupted)"
        assert execute_call_count == 1  # only first tool actually ran

        history = agent.sessions["s1"]
        tool_msgs = [m for m in history if m.get("role") == "tool"]
        assert len(tool_msgs) == 3
        assert tool_msgs[0]["tool_call_id"] == "c1"
        assert tool_msgs[0]["content"] == "result-1"
        assert tool_msgs[1] == {"role": "tool", "tool_call_id": "c2", "content": "(interrupted)"}
        assert tool_msgs[2] == {"role": "tool", "tool_call_id": "c3", "content": "(interrupted)"}
        assert history[-1] == {"role": "assistant", "content": "(interrupted)"}

    async def test_max_iterations(self, agent_config):
        agent_config.max_iterations = 2
        agent = Agent(agent_config)

        tool_response = LLMResponse(
            text=None,
            tool_calls=[{
                "id": "call_loop",
                "type": "function",
                "function": {"name": "bash", "arguments": json.dumps({"command": "echo loop"})},
            }],
        )
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=tool_response):
            result = await agent.handle("loop forever", "s1")
        assert "iteration limit" in result.lower()

    async def test_forwards_on_text_delta_to_call_llm(self, agent):
        mock_response = LLMResponse(text="streamed", tool_calls=None)

        async def cb(text: str):
            pass

        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response) as mock_call:
            await agent.handle("hi", "test-session", on_text_delta=cb)

        assert mock_call.call_count == 1
        kwargs = mock_call.call_args.kwargs
        assert kwargs.get("on_text_delta") is cb

    async def test_forwards_on_text_delta_across_iterations(self, agent):
        tool_response = LLMResponse(
            text=None,
            tool_calls=[{
                "id": "call_1",
                "type": "function",
                "function": {"name": "bash", "arguments": json.dumps({"command": "echo hi"})},
            }],
        )
        text_response = LLMResponse(text="Done!", tool_calls=None)

        async def cb(text: str):
            pass

        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, side_effect=[tool_response, text_response]) as mock_call:
            await agent.handle("run", "s1", on_text_delta=cb)

        assert mock_call.call_count == 2
        for call in mock_call.call_args_list:
            assert call.kwargs.get("on_text_delta") is cb

    async def test_writes_usage_row_per_call_llm(self, agent_config):
        from src.llm import LLMUsage

        records: list = []

        class StubStore:
            def record(self, row):
                records.append(row)

        agent = Agent(agent_config, usage_store=StubStore())

        tool_response = LLMResponse(
            text=None,
            tool_calls=[{
                "id": "call_1",
                "type": "function",
                "function": {"name": "bash", "arguments": json.dumps({"command": "echo hi"})},
            }],
            usage=LLMUsage(prompt_tokens=10, completion_tokens=2, model="m1", cost_usd=0.001),
        )
        text_response = LLMResponse(
            text="done",
            tool_calls=None,
            usage=LLMUsage(prompt_tokens=20, completion_tokens=5, model="m1", cost_usd=0.002),
        )

        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, side_effect=[tool_response, text_response]):
            await agent.handle("hi", "sess-x")

        assert len(records) == 2
        assert all(r.session_id == "sess-x" for r in records)
        assert records[0].model == "m1"
        assert records[0].prompt_tokens == 10
        assert records[1].completion_tokens == 5

    async def test_usage_store_failure_does_not_break_response(self, agent_config):
        class BrokenStore:
            def record(self, row):
                raise RuntimeError("disk full")

        agent = Agent(agent_config, usage_store=BrokenStore())

        text_response = LLMResponse(text="ok", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=text_response):
            result = await agent.handle("hi", "s1")
        assert result == "ok"

    async def test_accepts_list_content_and_forwards_to_llm(self, agent):
        captured: dict = {}

        async def fake_call_llm(model, messages, tools, **kwargs):
            captured["messages"] = messages
            return LLMResponse(text="ack", tool_calls=None)

        content_blocks = [
            {"type": "text", "text": "describe this"},
            {"type": "image_url",
             "image_url": {"url": "data:image/png;base64,AAAA"}},
        ]

        with patch("src.agent.agent.call_llm", new=fake_call_llm):
            result = await agent.handle(content_blocks, "s1")

        assert result == "ack"
        assert agent.sessions["s1"][0]["content"] == content_blocks
        user_msg = _real_user_msgs(captured["messages"])[-1]
        assert user_msg["content"] == content_blocks


class TestTrimHistoryMultimodal:
    def test_image_block_costs_fixed_amount(self):
        big_url = "data:image/png;base64," + ("A" * 500_000)
        msg = {
            "role": "user",
            "content": [
                {"type": "text", "text": "hi"},
                {"type": "image_url", "image_url": {"url": big_url}},
            ],
        }
        # text "hi" = 2 chars, image = 2000 chars, total = 2002
        assert _estimate_chars([msg]) == 2 + 2000

    def test_trim_keeps_recent_multimodal_messages(self):
        big_url = "data:image/png;base64," + ("A" * 10)
        history = [
            {"role": "user", "content": "old message " * 1000},
            {"role": "assistant", "content": "old reply " * 1000},
            {"role": "user", "content": [
                {"type": "text", "text": "recent"},
                {"type": "image_url", "image_url": {"url": big_url}},
            ]},
            {"role": "assistant", "content": "recent reply"},
        ]
        _trim_history(history, max_chars=5_000)
        assert len(history) == 2
        assert history[0]["content"][0]["text"] == "recent"


class TestEstimateCharsToolCalls:
    def test_tool_call_arguments_are_counted(self):
        # An assistant message whose payload lives entirely in a write's
        # tool-call arguments (empty content) must be measured, not undercounted.
        big_args = '{"path": "x", "content": "' + ("A" * 50_000) + '"}'
        msg = {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "write", "arguments": big_args},
                }
            ],
        }
        assert _estimate_chars([msg]) == len(big_args)

    def test_content_and_arguments_both_counted(self):
        msg = {
            "role": "assistant",
            "content": "here you go",
            "tool_calls": [
                {"function": {"name": "edit", "arguments": "ARGS"}},
            ],
        }
        assert _estimate_chars([msg]) == len("here you go") + len("ARGS")

    def test_malformed_tool_calls_do_not_raise(self):
        # Missing/absent function/arguments and non-dict entries must not raise.
        msg = {
            "role": "assistant",
            "content": "hi",
            "tool_calls": [
                {},                          # no function
                {"function": {}},            # no arguments
                {"function": {"arguments": None}},  # non-string arguments
                "junk",                      # non-dict entry
            ],
        }
        assert _estimate_chars([msg]) == len("hi")

    def test_trim_drops_group_with_oversized_arguments(self):
        # Bulk lives in the first assistant message's tool-call arguments.
        # Previously it measured as ~0 and survived trimming.
        history = [
            {"role": "user", "content": "write a big file"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "write",
                            "arguments": '{"content": "' + ("A" * 10_000) + '"}',
                        },
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "ok"},
            {"role": "user", "content": "thanks"},
            {"role": "assistant", "content": "you're welcome"},
        ]
        _trim_history(history, max_chars=5_000)
        # The oversized write group must have aged out.
        assert history[0]["content"] == "thanks"
        assert len(history) == 2

    def test_trim_keeps_group_with_below_threshold_arguments(self):
        history = [
            {"role": "user", "content": "write a small file"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "write",
                            "arguments": '{"content": "' + ("A" * 100) + '"}',
                        },
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "ok"},
            {"role": "user", "content": "thanks"},
            {"role": "assistant", "content": "you're welcome"},
        ]
        _trim_history(history, max_chars=5_000)
        # Well under the limit — nothing should be trimmed.
        assert len(history) == 5
        assert history[0]["content"] == "write a small file"


class TestIsContextOverflow:
    def test_openrouter_max_context_message(self):
        import litellm

        msg = (
            "This endpoint's maximum context length is 128000 tokens. "
            "However, you requested about 1900000 tokens (1899000 of text "
            "input, 1000 in the system prompt). Please reduce the length "
            "of either one."
        )
        exc = litellm.BadRequestError(
            message=msg,
            model="openrouter/anthropic/claude-3.5-sonnet",
            llm_provider="openrouter",
        )
        assert _is_context_overflow(exc) is True

    def test_context_window_exceeded_error(self):
        import litellm

        exc = litellm.ContextWindowExceededError(
            message="too long",
            model="gpt-4",
            llm_provider="openai",
        )
        assert _is_context_overflow(exc) is True

    def test_generic_context_limit_message(self):
        assert _is_context_overflow(Exception("context limit reached")) is True

    def test_exceeds_tokens_message(self):
        assert (
            _is_context_overflow(
                Exception("This exceeds the maximum number of tokens allowed")
            )
            is True
        )

    def test_prompt_too_long_message(self):
        assert _is_context_overflow(Exception("prompt is too long")) is True

    def test_unrelated_error_not_overflow(self):
        assert _is_context_overflow(ValueError("nope")) is False


class TestDelegateToolExecution:
    async def test_delegate_via_agent_handle(self, agent):
        """Delegate tool calls go through the unified execute_tool_call."""
        tool_response = LLMResponse(
            text=None,
            tool_calls=[{
                "id": "call_delegate",
                "type": "function",
                "function": {"name": "delegate", "arguments": json.dumps({"task": "say hello"})},
            }],
        )
        text_response = LLMResponse(text="Done", tool_calls=None)

        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, side_effect=[tool_response, text_response]), \
             patch("src.agent.agent.execute_tool_call", new_callable=AsyncMock, return_value="sub-agent result"):
            result = await agent.handle("delegate this", "s1")

        assert result == "Done"
        # Verify the tool result was recorded in history
        history = agent.sessions["s1"]
        tool_msg = [m for m in history if m["role"] == "tool"][0]
        assert tool_msg["content"] == "sub-agent result"


class TestToolAllowlist:
    async def test_only_allowed_tools_in_schemas(self, agent_config):
        agent = Agent(agent_config, tools=["read", "grep"])
        mock_response = LLMResponse(text="Hi", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response) as mock_llm:
            await agent.handle("hello", "s1")
        schemas = mock_llm.call_args[0][2]
        tool_names = {s["function"]["name"] for s in schemas}
        assert tool_names == {"read", "grep"}

    async def test_none_means_all_tools(self, agent_config):
        agent = Agent(agent_config)  # tools=None (default)
        mock_response = LLMResponse(text="Hi", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response) as mock_llm:
            await agent.handle("hello", "s1")
        schemas = mock_llm.call_args[0][2]
        assert len(schemas) == 11  # all default tools including attach


class TestHistoryTruncation:
    async def test_trims_old_messages_when_over_limit(self, agent_config):
        agent = Agent(agent_config)
        session_id = "s-trunc"
        history = agent.sessions.setdefault(session_id, [])
        for i in range(100):
            history.append({"role": "user", "content": "x" * 10_000})
            history.append({"role": "assistant", "content": "y" * 10_000})

        mock_response = LLMResponse(text="ok", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response) as mock_llm:
            await agent.handle("new message", "s-trunc")

        messages = mock_llm.call_args[0][1]
        # Should be trimmed (system + trimmed history + new user msg)
        assert len(messages) < 202

    async def test_no_trim_when_single_user_message(self, agent_config):
        """Sub-agents have one user message — trimming must not remove it."""
        agent = Agent(agent_config)
        session_id = "s-single"
        history = agent.sessions.setdefault(session_id, [])
        # Simulate sub-agent: one user msg, then a huge tool result
        history.append({"role": "user", "content": "analyze this"})
        history.append({"role": "assistant", "tool_calls": [{"id": "c1", "function": {"name": "read", "arguments": "{}"}}]})
        history.append({"role": "tool", "tool_call_id": "c1", "content": "x" * 1_000_000})

        mock_response = LLMResponse(text="ok", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response) as mock_llm:
            await agent.handle("continue", session_id)

        messages = mock_llm.call_args[0][1]
        non_system = [m for m in messages if m["role"] != "system"]
        # Must still have at least one user message
        assert any(m["role"] == "user" for m in non_system)

    async def test_truncation_preserves_message_pairs(self, agent_config):
        """Truncation should not leave orphaned tool results or split pairs."""
        agent = Agent(agent_config)
        session_id = "s-pairs"
        history = agent.sessions.setdefault(session_id, [])
        for i in range(50):
            history.append({"role": "user", "content": "x" * 20_000})
            history.append({"role": "assistant", "content": "y" * 20_000})

        mock_response = LLMResponse(text="ok", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response) as mock_llm:
            await agent.handle("new message", "s-pairs")

        messages = mock_llm.call_args[0][1]
        # After system prompt, first message should be "user" (not orphaned assistant/tool)
        non_system = [m for m in messages if m["role"] != "system"]
        assert non_system[0]["role"] == "user"

    async def test_system_task_trims_tool_groups_after_user_prompt(self, agent_config):
        """System tasks (single user message) should trim old tool groups, not the task prompt."""
        agent = Agent(agent_config)
        session_id = "sched:trim:1"
        history = agent.sessions.setdefault(session_id, [])
        # Simulate: task prompt + many large tool call rounds
        history.append({"role": "user", "content": "## Scheduled Task\nDo something."})
        for i in range(20):
            history.append({"role": "assistant", "tool_calls": [{"id": f"c{i}", "function": {"name": "bash", "arguments": "{}"}}]})
            history.append({"role": "tool", "tool_call_id": f"c{i}", "content": "x" * 100_000})

        mock_response = LLMResponse(text="done", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response) as mock_llm:
            result = await agent.handle("", session_id, system_task_prompt="Do something.")

        messages = mock_llm.call_args[0][1]
        non_system = [m for m in messages if m["role"] != "system"]
        # Task prompt must survive trimming
        assert non_system[0]["role"] == "user"
        assert "Scheduled Task" in non_system[0]["content"]
        # History should have been trimmed (less than original 41 messages)
        assert len(non_system) < 41


class TestSystemTaskMode:
    async def test_system_task_sends_user_message(self, agent):
        mock_response = LLMResponse(text="Task done.", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response) as mock_llm:
            result = await agent.handle("", "sched:test:123", system_task_prompt="Do the thing.")
        assert result == "Task done."
        # Task prompt should be sent as a user message for provider compatibility
        messages = mock_llm.call_args[0][1]
        user_msgs = _real_user_msgs(messages)
        assert len(user_msgs) == 1
        assert "Do the thing." in user_msgs[0]["content"]

    async def test_system_task_prompt_in_user_message(self, agent):
        mock_response = LLMResponse(text="Done", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response) as mock_llm:
            await agent.handle("", "sched:test:123", system_task_prompt="Check PRs.")
        messages = mock_llm.call_args[0][1]
        user_msgs = _real_user_msgs(messages)
        assert len(user_msgs) == 1
        assert "## Scheduled Task" in user_msgs[0]["content"]
        assert "Check PRs." in user_msgs[0]["content"]

    async def test_system_task_cleans_up_session(self, agent):
        mock_response = LLMResponse(text="Done", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response):
            await agent.handle("", "sched:test:123", system_task_prompt="Do it.")
        # Session should be cleaned up after completion
        assert "sched:test:123" not in agent.sessions

    async def test_system_task_with_tool_calls(self, agent):
        tool_response = LLMResponse(
            text=None,
            tool_calls=[{
                "id": "call_1",
                "type": "function",
                "function": {"name": "bash", "arguments": json.dumps({"command": "echo scheduled"})},
            }],
        )
        text_response = LLMResponse(text="Task complete.", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, side_effect=[tool_response, text_response]):
            result = await agent.handle("", "sched:test:456", system_task_prompt="Run a command.")
        assert result == "Task complete."
        # Session cleaned up after completion
        assert "sched:test:456" not in agent.sessions

    async def test_normal_handle_unchanged(self, agent):
        """Ensure regular user messages still work as before."""
        mock_response = LLMResponse(text="Hello!", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response):
            result = await agent.handle("hi", "normal-session")
        assert result == "Hello!"
        history = agent.sessions["normal-session"]
        assert history[0]["role"] == "user"
        assert history[0]["content"] == "hi"


class TestOnboardingGate:
    """Hard gate fires on first un-onboarded turn; passes through otherwise."""

    async def test_gate_fires_when_identity_missing_and_empty_history(self, agent):
        """First user message + no identity.md → onboarding note sent after it."""
        agent.config.identity_file.unlink()  # un-onboarded: no personality layer yet
        mock_response = LLMResponse(text="welcome", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response) as mock_llm:
            await agent.handle("hi", "s1")
        # Inspect the user messages that were sent to the LLM.
        messages = mock_llm.call_args[0][1]
        user_msgs = _real_user_msgs(messages)
        assert len(user_msgs) == 2
        assert user_msgs[0]["content"] == "hi"
        assert "isn't onboarded yet" in user_msgs[1]["content"]
        assert "`onboarding` skill" in user_msgs[1]["content"]
        # The live time note stays the final message.
        assert messages[-1]["content"].startswith("Current date/time:")

    async def test_gate_keeps_user_message_and_does_not_persist_note(self, agent):
        """The transcript keeps the user's own words; the note is never in
        history, on disk, or in history_snapshot (#578)."""
        agent.config.identity_file.unlink()
        mock_response = LLMResponse(text="welcome", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response):
            await agent.handle("what's on my calendar?", "s1")
        history = agent.sessions["s1"]
        assert history[0] == {"role": "user", "content": "what's on my calendar?"}
        assert not any("onboard" in str(m.get("content")).lower() for m in history)
        snapshot = agent.history_snapshot("s1")
        assert snapshot[0]["role"] == "user"
        assert snapshot[0]["content"] == "what's on my calendar?"
        assert not any("onboard" in str(m.get("content")).lower() for m in snapshot)

    async def test_gate_note_rides_every_iteration_of_the_first_turn_only(self, agent):
        """The note is resent on each tool-loop iteration of the gated turn
        and is gone on the next turn."""
        agent.config.identity_file.unlink()
        tool_call = {
            "id": "c1", "type": "function",
            "function": {"name": "load_skill", "arguments": json.dumps({"name": "nope"})},
        }
        sent = []

        async def fake_llm(model, messages, *a, **kw):
            sent.append(list(messages))
            if len(sent) == 1:
                return LLMResponse(text="", tool_calls=[tool_call])
            return LLMResponse(text="ok", tool_calls=None)

        with patch("src.agent.agent.call_llm", side_effect=fake_llm):
            await agent.handle("hi", "s1")
            await agent.handle("Sam", "s1")
        assert len(sent) == 3

        def notes(msgs):
            return [m for m in msgs if "Setup note" in str(m.get("content"))]

        assert len(notes(sent[0])) == 1 and len(notes(sent[1])) == 1
        assert notes(sent[2]) == []

    async def test_gate_note_when_only_this_agent_is_new(self, agent):
        """Profile already filled (a sibling onboarded the user) → the note
        says the agent is new, not the user."""
        agent.config.identity_file.unlink()
        agent.config.profile_file.parent.mkdir(parents=True, exist_ok=True)
        agent.config.profile_file.write_text(
            "# Owner Profile\n\n## Name\n\n**Fact:** Sam\n"
        )
        agent.config.agent_name = "coach"
        mock_response = LLMResponse(text="hi Sam", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response) as mock_llm:
            await agent.handle("hi", "s1")
        note = _real_user_msgs(mock_llm.call_args[0][1])[1]["content"]
        assert "already onboarded" in note
        assert "'coach'" in note
        assert "isn't onboarded yet" not in note
        assert "`onboarding` skill" in note
        assert "don't re-ask their name or role" in note

    async def test_gate_note_placeholder_profile_is_not_filled(self, agent):
        """The bootstrap placeholder (headings only) still means 'user not
        onboarded'."""
        agent.config.identity_file.unlink()
        agent.config.profile_file.parent.mkdir(parents=True, exist_ok=True)
        agent.config.profile_file.write_text("# Owner Profile\n\n## Identity\n\n## Role\n")
        mock_response = LLMResponse(text="welcome", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response) as mock_llm:
            await agent.handle("hi", "s1")
        note = _real_user_msgs(mock_llm.call_args[0][1])[1]["content"]
        assert "isn't onboarded yet" in note
        assert "default agent" not in note

    async def test_gate_note_tells_a_sibling_not_to_write_the_profile(self, agent):
        """User not onboarded + non-default agent → the note names the default
        agent and forbids the shared-profile write."""
        agent.config.identity_file.unlink()
        agent.config.is_default = False
        agent.config.default_agent_name = "main"
        mock_response = LLMResponse(text="welcome", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response) as mock_llm:
            await agent.handle("hi", "s1")
        note = _real_user_msgs(mock_llm.call_args[0][1])[1]["content"]
        assert "isn't onboarded yet" in note
        assert "'main'" in note
        assert "do not write the shared profile" in note

    async def test_gate_stays_quiet_when_identity_exists(self, agent):
        """If identity.md exists, user's first message passes through unchanged."""
        # The agent fixture's context already has identity.md (= onboarded).
        mock_response = LLMResponse(text="ok", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response) as mock_llm:
            await agent.handle("hi", "s1")
        user_msgs = [m for m in mock_llm.call_args[0][1] if m["role"] == "user"]
        assert user_msgs[0]["content"] == "hi"

    async def test_gate_stays_quiet_when_history_nonempty(self, agent):
        """Second turn — history non-empty — even without marker, passes through."""
        # Seed history with one prior turn pair so len(history) > 0 at gate time.
        agent.sessions["s1"] = [
            {"role": "user", "content": "earlier"},
            {"role": "assistant", "content": "earlier reply"},
        ]
        mock_response = LLMResponse(text="next", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response) as mock_llm:
            await agent.handle("follow-up question", "s1")
        user_msgs = _real_user_msgs(mock_llm.call_args[0][1])
        # Latest user message preserved verbatim.
        assert user_msgs[-1]["content"] == "follow-up question"

    async def test_gate_stays_quiet_for_system_task(self, agent):
        """Scheduled tasks must not be hijacked by the gate."""
        mock_response = LLMResponse(text="done", tool_calls=None)
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=mock_response) as mock_llm:
            await agent.handle("", "sched:job:1", system_task_prompt="Do the digest.")
        user_msgs = [m for m in mock_llm.call_args[0][1] if m["role"] == "user"]
        assert "## Scheduled Task" in user_msgs[0]["content"]
        assert "Do the digest." in user_msgs[0]["content"]
        assert "onboarded" not in user_msgs[0]["content"].lower()


class TestAgentInit:
    def test_loads_identity(self, agent):
        assert "test assistant" in agent._get_session_prompt("s1").lower()

    def test_missing_identity_boots_with_warning(self, tmp_path, tmp_skills, caplog, monkeypatch):
        from src.config import AgentConfig
        monkeypatch.setattr("src.persona.PERSONAS_DIR", tmp_path / "personas")
        config = AgentConfig(
            identity_file=tmp_path / "nonexistent.md",
            persona="no-such-persona",
            skill_dirs=[tmp_skills],
        )
        with caplog.at_level("WARNING"):
            agent = Agent(config)
        assert "Identity file not found" in caplog.text
        assert agent is not None


def _prefix(prompt: str) -> str:
    """A session prompt minus its per-session "Conversation started at" line."""
    return prompt.split("Conversation started at:")[0]


class TestPrefixBuiltPerConversation:
    """#566: the static prefix is built at the start of each conversation,
    not once at boot."""

    def test_identity_written_after_boot_reaches_new_session(self, agent_config):
        agent_config.identity_file.unlink()
        agent = Agent(agent_config)
        assert "Wren" not in agent._get_session_prompt("before")

        agent_config.identity_file.write_text("You are Wren.")
        assert "You are Wren." in agent._get_session_prompt("after")

    def test_identity_edit_after_boot_reaches_new_session(self, agent, agent_config):
        assert "test assistant" in agent._get_session_prompt("s1")
        agent_config.identity_file.write_text("You are Wren.")
        prompt = agent._get_session_prompt("s2")
        assert "You are Wren." in prompt
        assert "test assistant" not in prompt

    async def test_in_flight_session_keeps_its_prompt(self, agent, agent_config):
        captured: list[str] = []

        async def fake_call_llm(model, messages, tools, **kwargs):
            captured.append(messages[0]["content"])
            return LLMResponse(text="ok", tool_calls=None)

        with patch("src.agent.agent.call_llm", new=fake_call_llm):
            await agent.handle("first", "s1")
            agent_config.identity_file.write_text("You are Wren.")
            await agent.handle("second", "s1")
            await agent.handle("first", "s2")

        assert captured[0] == captured[1]
        assert "You are Wren." not in captured[1]
        assert "You are Wren." in captured[2]

    def test_unchanged_files_give_byte_identical_prefix(self, agent, tmp_skills):
        skill = tmp_skills / "alpha"
        skill.mkdir()
        (skill / "SKILL.md").write_text(
            "---\nname: alpha\ndescription: Use for alpha things\n---\nbody\n"
        )
        first = _prefix(agent._get_session_prompt("s1"))
        second = _prefix(agent._get_session_prompt("s2"))
        assert "| alpha |" in first
        assert first == second

    def test_skill_added_after_boot_is_listed_in_new_session(self, agent, tmp_skills):
        assert "| authored |" not in agent._get_session_prompt("s1")
        skill = tmp_skills / "authored"
        skill.mkdir()
        (skill / "SKILL.md").write_text(
            "---\nname: authored\ndescription: Use for authored things\n---\nbody\n"
        )
        assert "| authored |" in agent._get_session_prompt("s2")
        assert "| authored |" not in agent._get_session_prompt("s1")

    def test_missing_identity_warning_is_boot_only(self, agent_config, caplog):
        agent_config.identity_file.unlink()
        with caplog.at_level("INFO"):
            agent = Agent(agent_config)
            assert caplog.text.count("Identity file not found") == 1
            caplog.clear()
            for sid in ("s1", "s2", "sched:job:1"):
                agent._get_session_prompt(sid)
        assert "Identity file not found" not in caplog.text
        assert "catalog skills" not in caplog.text
        assert "manifest lists" not in caplog.text

    def test_forget_session_drops_frozen_prompt(self, agent, agent_config):
        """A cleared conversation on a fixed session id (`cli`) must not pin
        its prompt on the next conversation under the same id."""
        agent.sessions["cli"] = [{"role": "user", "content": "hi"}]
        agent._get_session_prompt("cli")
        agent_config.identity_file.write_text("You are Wren.")

        assert agent.forget_session("cli") == [{"role": "user", "content": "hi"}]
        assert "cli" not in agent.sessions
        assert "You are Wren." in agent._get_session_prompt("cli")
        assert agent.forget_session("never-seen") is None


class TestSystemPromptCaching:
    async def test_system_prompt_is_stable_across_calls(self, agent):
        """Auto-cache providers hash the system prefix — it must be byte-identical
        between calls so the cache hits on the second iteration onward."""
        mock_response = LLMResponse(text="ok", tool_calls=None)
        captured: list[str] = []

        async def fake_call_llm(model, messages, tools, **kwargs):
            captured.append(messages[0]["content"])
            return mock_response

        with patch("src.agent.agent.call_llm", new=fake_call_llm):
            await agent.handle("first", "s1")
            await agent.handle("second", "s1")

        assert len(captured) == 2
        assert captured[0] == captured[1], "system prompt mutated between calls"

    async def test_static_prompt_has_no_boot_timestamp(self, agent):
        """The static prefix carries no timestamp, so a rebuild from unchanged
        files is byte-identical; the agent holds no boot-time copy of it."""
        assert "Conversation started at" not in build_static_prompt(agent.config)
        assert not hasattr(agent, "_boot_time")
        assert not hasattr(agent, "static_prompt")

    async def test_session_prompt_carries_started_at(self, agent):
        """The per-session prompt appends a stable 'Conversation started at'
        line, sourced from the session's created_at (cache-safe within a
        session)."""
        prompt = agent._get_session_prompt("s1")
        assert "Conversation started at:" in prompt
        # Timezone-aware ISO (offset or 'Z' / '+'), never a naive timestamp.
        started_line = next(
            line for line in prompt.splitlines()
            if line.startswith("Conversation started at:")
        )
        assert ("+" in started_line) or ("-" in started_line.split("T", 1)[1]) or started_line.endswith("Z")

    async def test_session_prompt_started_at_stable_within_session(self, agent):
        """Cached per session like the memory block — byte-stable across turns."""
        first = agent._get_session_prompt("s1")
        second = agent._get_session_prompt("s1")
        assert first == second

    async def test_resumed_session_keeps_original_created_at(self, agent):
        """A resumed conversation shows its persisted created_at, not 'now'."""
        from datetime import datetime, timezone

        old = datetime(2025, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
        cs.save(agent.config.context_dir, "resumed",
                [{"role": "user", "content": "hi"}], now=old)
        prompt = agent._get_session_prompt("resumed")
        assert old.isoformat() in prompt

    async def test_started_at_distinct_per_session(self, agent):
        """Two different sessions carry their own started-at values."""
        from datetime import datetime, timezone

        a = datetime(2025, 1, 1, tzinfo=timezone.utc)
        b = datetime(2026, 6, 6, tzinfo=timezone.utc)
        cs.save(agent.config.context_dir, "sa", [{"role": "user", "content": "x"}], now=a)
        cs.save(agent.config.context_dir, "sb", [{"role": "user", "content": "y"}], now=b)
        pa = agent._get_session_prompt("sa")
        pb = agent._get_session_prompt("sb")
        assert a.isoformat() in pa
        assert b.isoformat() in pb
        assert pa != pb

    async def test_live_time_note_injected_not_persisted(self, agent):
        """A 'Current date/time:' note rides as the final message of the LLM
        request but is never written into stored history."""
        captured: list[list] = []

        async def fake_call_llm(model, messages, tools, **kwargs):
            captured.append([dict(m) for m in messages])
            return LLMResponse(text="ok", tool_calls=None)

        with patch("src.agent.agent.call_llm", new=fake_call_llm):
            await agent.handle("hello", "s1")

        sent = captured[0]
        assert "Current date/time:" in sent[-1]["content"]
        # Not persisted into history.
        assert all(
            "Current date/time:" not in (m.get("content") or "")
            for m in agent.sessions["s1"]
        )

    async def test_live_time_note_reflects_turn_start(self, agent):
        """The live note's timestamp is datetime.now() captured at turn start."""
        import src.agent.agent as agent_mod
        from datetime import datetime, timedelta, timezone

        real_datetime = agent_mod.datetime
        fixed = real_datetime(2026, 6, 25, 14, 30, 0, tzinfo=timezone(timedelta(hours=-4)))

        class FakeDatetime:
            @staticmethod
            def now(tz=None):
                return fixed if tz is None else real_datetime.now(tz)

        captured: list[list] = []

        async def fake_call_llm(model, messages, tools, **kwargs):
            captured.append([dict(m) for m in messages])
            return LLMResponse(text="ok", tool_calls=None)

        with patch.object(agent_mod, "datetime", FakeDatetime), \
                patch("src.agent.agent.call_llm", new=fake_call_llm):
            await agent.handle("hi", "s1")

        note = captured[0][-1]["content"]
        # Production does datetime.now().astimezone() — re-expressed in local tz,
        # same instant. Compare against that, not the raw fixed offset.
        expected = fixed.astimezone()
        assert expected.isoformat() in note
        assert expected.strftime("%A") in note  # weekday name present
        # tz-aware, never naive.
        assert ("+" in note) or ("-" in note.split("T", 1)[1])

    async def test_live_note_stable_across_tool_loop_iterations(self, agent):
        """Within one handle() turn, the system prompt and the live-time note are
        byte-identical across tool-loop iterations — the cacheable prefix stays
        stable and the suffix note doesn't change mid-turn."""
        responses = [
            LLMResponse(
                text=None,
                tool_calls=[{
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "read", "arguments": '{"file_path": "x"}'},
                }],
            ),
            LLMResponse(text="done", tool_calls=None),
        ]
        captured: list[list] = []

        async def fake_call_llm(model, messages, tools, **kwargs):
            captured.append([dict(m) for m in messages])
            return responses[len(captured) - 1]

        with patch("src.agent.agent.execute_tool_call", new_callable=AsyncMock, return_value="ok"), \
                patch("src.agent.agent.call_llm", new=fake_call_llm):
            await agent.handle("hi", "s1")

        assert len(captured) == 2
        # System prefix byte-identical across iterations.
        assert captured[0][0]["content"] == captured[1][0]["content"]
        # Live-time note identical within the turn.
        assert captured[0][-1]["content"] == captured[1][-1]["content"]
        assert "Current date/time:" in captured[0][-1]["content"]

    async def test_stats_include_cache_hit_rate(self, agent):
        from src.llm import LLMUsage

        mock_response = LLMResponse(
            text="ok",
            tool_calls=None,
            usage=LLMUsage(
                prompt_tokens=1000,
                completion_tokens=10,
                cached_prompt_tokens=800,
            ),
        )
        metadata: dict = {}
        with patch(
            "src.agent.agent.call_llm",
            new_callable=AsyncMock,
            return_value=mock_response,
        ):
            await agent.handle("hi", "s1", metadata=metadata)

        stats = metadata["stats"]
        assert stats["cached_prompt_tokens"] == 800
        assert stats["cache_hit_rate"] == 0.8

    async def test_cache_hit_rate_zero_when_no_prompt_tokens(self, agent):
        """No prompt tokens reported → 0.0, not a ZeroDivisionError."""
        from src.llm import LLMUsage

        mock_response = LLMResponse(
            text="ok",
            tool_calls=None,
            usage=LLMUsage(prompt_tokens=0, completion_tokens=0, cached_prompt_tokens=0),
        )
        metadata: dict = {}
        with patch(
            "src.agent.agent.call_llm",
            new_callable=AsyncMock,
            return_value=mock_response,
        ):
            await agent.handle("hi", "s1", metadata=metadata)

        stats = metadata["stats"]
        assert stats["cached_prompt_tokens"] == 0
        assert stats["cache_hit_rate"] == 0.0

    async def test_cache_hit_rate_aggregates_across_iterations(self, agent):
        """Cache metrics sum across every LLM call in the tool loop."""
        from src.llm import LLMUsage

        tool_response = LLMResponse(
            text=None,
            tool_calls=[{
                "id": "call_1",
                "type": "function",
                "function": {"name": "bash", "arguments": json.dumps({"command": "echo hi"})},
            }],
            usage=LLMUsage(prompt_tokens=500, completion_tokens=5, cached_prompt_tokens=0),
        )
        text_response = LLMResponse(
            text="done",
            tool_calls=None,
            usage=LLMUsage(prompt_tokens=500, completion_tokens=5, cached_prompt_tokens=400),
        )

        metadata: dict = {}
        with patch(
            "src.agent.agent.call_llm",
            new_callable=AsyncMock,
            side_effect=[tool_response, text_response],
        ):
            await agent.handle("hi", "s1", metadata=metadata)

        stats = metadata["stats"]
        assert stats["prompt_tokens"] == 1000
        assert stats["cached_prompt_tokens"] == 400
        assert stats["cache_hit_rate"] == 0.4


class TestCapToolResult:
    """Unit tests for the pure _cap_tool_result helper."""

    def test_under_cap_passthrough(self):
        content = "short result"
        assert _cap_tool_result(content, 100) == content

    def test_exactly_at_cap_passthrough(self):
        content = "x" * 100
        assert _cap_tool_result(content, 100) == content

    def test_one_over_cap_truncates(self):
        content = "x" * 101
        capped = _cap_tool_result(content, 100)
        assert capped.startswith("x" * 100)
        assert "truncated 1 chars" in capped
        assert len(capped) > 100  # marker appended

    def test_far_over_cap_reports_dropped_count(self):
        content = "y" * 500
        capped = _cap_tool_result(content, 100)
        assert capped.startswith("y" * 100)
        assert "truncated 400 chars" in capped

    def test_empty_passthrough(self):
        assert _cap_tool_result("", 100) == ""

    def test_none_passthrough(self):
        assert _cap_tool_result(None, 100) is None


class TestArgParseErrorMessage:
    """Unit tests for the pure _arg_parse_error_message helper."""

    def _make_exc(self, args_str):
        try:
            json.loads(args_str)
        except (json.JSONDecodeError, TypeError) as exc:
            return exc
        raise AssertionError("expected a JSON parse error")

    def test_truncated_json_message_is_actionable(self):
        args_str = '{"file_path": "/tmp/x", "content": "unterminated'
        exc = self._make_exc(args_str)
        msg = _arg_parse_error_message("write", args_str, exc, max_chars=1000)
        # Parse error surfaced
        assert "not valid JSON" in msg
        # Raw arg the model sent is echoed so the cut point is visible
        assert args_str in msg
        # Tool named + explicit re-emit-the-same-call instruction
        assert "write" in msg
        assert "re-emit" in msg.lower()
        assert "do not switch" in msg.lower()

    def test_known_tool_includes_schema_fields(self):
        args_str = '{"action": "set", "args": {"id": 1, "cr'
        exc = self._make_exc(args_str)
        msg = _arg_parse_error_message("portfolio", args_str, exc, max_chars=2000)
        # The tool's parameter schema (field names) is appended
        assert "action" in msg
        assert "args" in msg

    def test_oversized_args_str_is_truncated(self):
        args_str = '{"x": "' + ("y" * 500)  # unterminated + long
        exc = self._make_exc(args_str)
        msg = _arg_parse_error_message("write", args_str, exc, max_chars=100)
        # The echoed raw argument respects the cap
        assert "truncated" in msg
        assert ("y" * 500) not in msg

    def test_unknown_tool_omits_schema_no_crash(self):
        args_str = '{"foo": "bar'
        exc = self._make_exc(args_str)
        msg = _arg_parse_error_message("no_such_tool", args_str, exc, max_chars=1000)
        # No crash; still actionable, just no schema section
        assert "not valid JSON" in msg
        assert args_str in msg
        assert "no_such_tool" in msg


class TestStubMissingToolResponses:
    """_stub_missing_tool_responses repairs a dangling tool_calls transcript."""

    def _tc(self, tc_id):
        return {"id": tc_id, "type": "function",
                "function": {"name": "bash", "arguments": "{}"}}

    def test_stubs_all_missing_ids(self):
        history = [{"role": "assistant", "tool_calls": [self._tc("a"), self._tc("b")]}]
        _stub_missing_tool_responses(
            history, [self._tc("a"), self._tc("b")], max_chars=2000
        )
        answered = {m["tool_call_id"] for m in history if m.get("role") == "tool"}
        assert answered == {"a", "b"}

    def test_idempotent_only_stubs_missing(self):
        # One response already present; only the missing id is stubbed.
        history = [
            {"role": "assistant", "tool_calls": [self._tc("a"), self._tc("b")]},
            {"role": "tool", "tool_call_id": "a", "content": "real result"},
        ]
        _stub_missing_tool_responses(
            history, [self._tc("a"), self._tc("b")], max_chars=2000
        )
        tool_msgs = [m for m in history if m.get("role") == "tool"]
        assert len(tool_msgs) == 2  # 'a' not duplicated
        assert next(m for m in tool_msgs if m["tool_call_id"] == "a")["content"] == "real result"

    def test_stub_content_is_capped(self):
        history = [{"role": "assistant", "tool_calls": [self._tc("a")]}]
        _stub_missing_tool_responses(history, [self._tc("a")], max_chars=10)
        stub = next(m for m in history if m.get("role") == "tool")
        assert "truncated" in stub["content"]


class TestToolResultCapInHistory:
    """The cap is applied to tool results before they enter history."""

    async def test_oversized_tool_result_is_truncated_in_history(self, agent_config):
        agent_config.max_tool_result_chars = 1000
        agent = Agent(agent_config)

        big = "Z" * 50_000
        tool_response = LLMResponse(
            text=None,
            tool_calls=[{
                "id": "call_big",
                "type": "function",
                "function": {"name": "read", "arguments": json.dumps({"file_path": "/tmp/x"})},
            }],
        )
        final = LLMResponse(text="done", tool_calls=None)

        with patch("src.agent.agent.execute_tool_call", new_callable=AsyncMock, return_value=big), \
             patch("src.agent.agent.call_llm", new_callable=AsyncMock, side_effect=[tool_response, final]):
            result = await agent.handle("read it", "s1")

        assert result == "done"
        history = agent.sessions["s1"]
        tool_msg = next(m for m in history if m.get("role") == "tool")
        # Truncated body + marker only.
        assert len(tool_msg["content"]) <= agent_config.max_tool_result_chars + 200
        assert "truncated 49000 chars" in tool_msg["content"]

    async def test_oversized_result_does_not_reach_provider(self, agent_config):
        agent_config.max_tool_result_chars = 1000
        agent = Agent(agent_config)

        big = "Z" * 50_000
        tool_response = LLMResponse(
            text=None,
            tool_calls=[{
                "id": "call_big",
                "type": "function",
                "function": {"name": "read", "arguments": json.dumps({"file_path": "/tmp/x"})},
            }],
        )
        final = LLMResponse(text="done", tool_calls=None)

        mock_call = AsyncMock(side_effect=[tool_response, final])
        with patch("src.agent.agent.execute_tool_call", new_callable=AsyncMock, return_value=big), \
             patch("src.agent.agent.call_llm", new=mock_call):
            await agent.handle("read it", "s1")

        # Second call_llm (post-tool) must not carry the full 50k payload.
        second_call_messages = mock_call.call_args_list[1].kwargs.get("messages") \
            or mock_call.call_args_list[1].args[1]
        tool_entries = [m for m in second_call_messages if m.get("role") == "tool"]
        assert tool_entries
        assert all(len(m["content"]) <= agent_config.max_tool_result_chars + 200 for m in tool_entries)
        assert big not in "".join(m["content"] for m in tool_entries)

    async def test_under_cap_result_stored_verbatim(self, agent_config):
        agent_config.max_tool_result_chars = 100_000
        agent = Agent(agent_config)

        small = "small output here"
        tool_response = LLMResponse(
            text=None,
            tool_calls=[{
                "id": "call_small",
                "type": "function",
                "function": {"name": "read", "arguments": json.dumps({"file_path": "/tmp/x"})},
            }],
        )
        final = LLMResponse(text="done", tool_calls=None)

        with patch("src.agent.agent.execute_tool_call", new_callable=AsyncMock, return_value=small), \
             patch("src.agent.agent.call_llm", new_callable=AsyncMock, side_effect=[tool_response, final]):
            await agent.handle("read it", "s1")

        history = agent.sessions["s1"]
        tool_msg = next(m for m in history if m.get("role") == "tool")
        assert tool_msg["content"] == small
        assert "truncated" not in tool_msg["content"]


@pytest.mark.asyncio
async def test_cancel_event_is_dropped_when_the_turn_ends(agent):
    resp = LLMResponse(text="reply", tool_calls=None)
    with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=resp):
        await agent.handle("hello", "s1")
    assert agent._cancel_events == {}
    assert agent.request_cancel("s1") is False


@pytest.mark.asyncio
async def test_a_provider_error_reply_sets_the_error_marker(agent):
    import litellm
    exc = litellm.ContextWindowExceededError("too long", model="m", llm_provider="p")
    meta: dict = {}
    with patch("src.agent.agent.call_llm", new_callable=AsyncMock, side_effect=exc):
        reply = await agent.handle("hello", "s-err", metadata=meta)
    assert reply.startswith("Sorry") and meta["outcome"] == "failed"


@pytest.mark.asyncio
async def test_a_normal_reply_leaves_the_marker_unset(agent):
    meta: dict = {}
    with patch("src.agent.agent.call_llm", new_callable=AsyncMock,
               return_value=LLMResponse(text="fine", tool_calls=None)):
        await agent.handle("hello", "s-ok", metadata=meta)
    assert "outcome" not in meta


@pytest.mark.asyncio
async def test_an_interrupted_turn_sets_the_stopped_outcome(agent_config):
    agent_config.max_iterations = 10
    agent = Agent(agent_config)
    tool_response = LLMResponse(text=None, tool_calls=[{
        "id": "call_x", "type": "function",
        "function": {"name": "bash", "arguments": json.dumps({"command": "echo x"})}}])
    calls = 0

    async def fake_call_llm(*a, **kw):
        nonlocal calls
        calls += 1
        if calls == 1:
            agent.request_cancel("s-stop")
        return tool_response

    meta: dict = {}
    with patch("src.agent.agent.call_llm", new_callable=AsyncMock, side_effect=fake_call_llm):
        result = await agent.handle("run", "s-stop", metadata=meta)
    assert result == "(interrupted)" and meta["outcome"] == "stopped"


@pytest.fixture(autouse=False)
def _reasoning_model():
    with patch("src.agent.agent.reasoning_kwargs", lambda model, effort, quiet=False: {"reasoning_effort": effort} if effort else {}):
        yield


@pytest.mark.usefixtures("_reasoning_model")
class TestOutputLimitRetry:
    async def test_cut_off_with_no_answer_is_retried_once_with_low_reasoning(self, agent):
        agent.config.reasoning_effort = "high"
        cut = LLMResponse(text=None, tool_calls=None, finish_reason="length")
        good = LLMResponse(text="here you go", tool_calls=None)
        efforts = []

        async def fake(model, messages, tools, **kw):
            efforts.append(kw.get("reasoning_effort"))
            return [cut, good][len(efforts) - 1]

        with patch("src.agent.agent.call_llm", new=fake):
            result = await agent.handle("hi", "s1")
        assert result == "here you go"
        assert efforts == ["high", "low"]

    async def test_already_low_is_not_retried(self, agent):
        agent.config.reasoning_effort = "low"
        cut = LLMResponse(text=None, tool_calls=None, finish_reason="length")
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=cut) as m:
            result = await agent.handle("hi", "s1")
        assert m.await_count == 1 and "output limit" in result

    async def test_still_cut_off_after_the_retry_ends_in_the_error(self, agent):
        agent.config.reasoning_effort = None
        cut = LLMResponse(text=None, tool_calls=None, finish_reason="length")
        with patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=cut) as m:
            result = await agent.handle("hi", "s1")
        assert m.await_count == 2 and "output limit" in result

    async def test_a_model_that_ignores_reasoning_is_not_sent_the_same_call_again(self, agent):
        agent.config.reasoning_effort = "high"
        cut = LLMResponse(text=None, tool_calls=None, finish_reason="length")
        with patch("src.agent.agent.reasoning_kwargs", lambda *a, **k: {}), \
             patch("src.agent.agent.call_llm", new_callable=AsyncMock, return_value=cut) as m:
            await agent.handle("hi", "s1")
        assert m.await_count == 1


async def test_the_time_note_says_it_is_not_a_new_user_turn(agent):
    """The note is the last message of every call, also after tool results. fisher's model read it as a
    new turn each time and started its plan over (#827); it must say what it is."""
    sent = []

    async def fake(model, messages, tools, **kw):
        sent.append(list(messages))
        return LLMResponse(text="ok", tool_calls=None)

    with patch("src.agent.agent.call_llm", new=fake):
        await agent.handle("hi", "s1")
    note = sent[0][-1]["content"]
    assert note.startswith("Current date/time:") and "not a message from the user" in note


async def test_stop_ends_a_model_call_that_is_still_running(agent):
    """Stop used to be checked only between model calls, so a long thinking call ran on to its end
    (fisher: 64 s after the press). It must end at once."""
    started = asyncio.Event()
    cancelled = []

    async def slow(model, messages, tools, **kw):
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    metadata: dict = {}
    with patch("src.agent.agent.call_llm", new=slow):
        task = asyncio.create_task(agent.handle("think hard", "s1", metadata=metadata))
        await asyncio.wait_for(started.wait(), 2)
        assert agent.request_cancel("s1") is True
        result = await asyncio.wait_for(task, 2)
    assert result == "(interrupted)" and metadata["outcome"] == "stopped" and cancelled
    assert agent.sessions["s1"][-1] == {"role": "assistant", "content": "(interrupted)"}
