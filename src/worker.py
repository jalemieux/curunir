"""Per-agent turn worker: one inbound message in, replies out."""

import asyncio
import base64
import json
import logging
import logging.handlers
import os
from pathlib import Path

import time

import httpx
import litellm

from src.agent import conversation_store
from src.agent.agent import Agent
from src.agent.scratch import is_scratch
from src.channels.base import OutgoingMessage
from src.config import AgentConfig
from src.document_text import docx_to_text_block, pdf_to_text_block
from src.llm import describe_image
from src.memory_extractor import extract_learnings
from src.slash_commands import SlashContext, maybe_handle_slash
from src.turn_context import TurnContext, current_turn
from src.voice.providers import get_providers as get_voice_providers
from src.voice.speaker import VoiceSpeaker, registry as voice_speakers, rewrite_interrupted_reply

from src.memory_loops import _extract_conversation

logger = logging.getLogger(__name__)


def _summarize_tool_call(name: str, args_str: str) -> str:
    """Format a tool call for display, e.g. 'Read src/config.py'."""
    try:
        args = json.loads(args_str)
    except json.JSONDecodeError:
        return name

    match name:
        case "read":
            return f"Read {args.get('file_path', '')}"
        case "write":
            return f"Write {args.get('file_path', '')}"
        case "edit":
            return f"Edit {args.get('file_path', '')}"
        case "glob":
            return f"Glob {args.get('pattern', '')}"
        case "grep":
            return f"Grep pattern={args.get('pattern', '')!r}"
        case "bash":
            cmd = args.get("command", "")
            if len(cmd) > 60:
                cmd = cmd[:57] + "..."
            return f"Bash {cmd}"
        case "load_skill":
            return f"LoadSkill {args.get('name', '')}"
        case "web_fetch":
            return f"WebFetch {args.get('url', '')}"
        case "delegate":
            task = args.get("task", "")
            if len(task) > 60:
                task = task[:57] + "..."
            return f"Delegate: {task}"
        case "attach":
            name = args.get("name") or args.get("path", "")
            return f"Attach {name}"
        case "schedule":
            action = args.get("action", "")
            task_id = args.get("id", "")
            return f"Schedule {action} {task_id}".strip()
        case _:
            return f"{name} {args_str}"


async def _fetch_llamacpp_stats(api_base: str) -> dict | None:
    """Query llama.cpp /slots endpoint for KV cache and slot stats."""
    # llama.cpp serves /slots at the root, not under /v1/
    from urllib.parse import urlparse, urlunparse
    parsed = urlparse(api_base)
    url = urlunparse(parsed._replace(path="/slots"))
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            slots = resp.json()
            if not slots:
                return None
            # Aggregate across all slots
            result: dict = {"slots": []}
            for slot in slots:
                s: dict = {
                    "id": slot.get("id"),
                    "state": slot.get("state"),
                    "n_ctx": slot.get("n_ctx"),
                    "n_predict": slot.get("n_predict"),
                    "n_past": slot.get("n_past"),
                }
                # Prompt eval and generation timing from the slot
                prompt_ms = slot.get("t_prompt_processing")
                gen_ms = slot.get("t_token_generation")
                n_prompt = slot.get("n_prompt_tokens_processed")
                n_gen = slot.get("n_tokens_predicted")
                if prompt_ms and n_prompt:
                    s["prompt_tps"] = round(n_prompt / (prompt_ms / 1000), 1)
                    s["prompt_tokens_processed"] = n_prompt
                if gen_ms and n_gen:
                    s["generation_tps"] = round(n_gen / (gen_ms / 1000), 1)
                    s["tokens_predicted"] = n_gen
                result["slots"].append(s)
            return result
    except Exception as e:
        logger.debug("Failed to fetch llama.cpp stats: %s", e)
        return None


def _document_card_block(att: dict) -> dict | None:
    """Card-instead-of-content block for an ingested document, else None.

    When a staged document has a sibling card (written by
    src.document_ingest — see docs/document-ingestion.md), the conversation
    carries the ~1k-token card rather than the full text: the card's section
    map cites line numbers in the staged file, so details come from targeted
    `read` calls on the path below instead of a full inline dump.
    """
    path = att.get("path", "")
    try:
        card = Path(str(path) + ".card.md").read_text()
    except OSError:
        return None
    if not card.strip():
        return None
    return {
        "type": "text",
        "text": (
            f"[Document attachment: {att.get('filename', 'file')} — full text "
            f"staged at {path}, not inlined. The document card below maps its "
            f"contents; line references are line numbers in the staged file. "
            f"Use the read tool with offset/limit (or grep) on that path when "
            f"you need exact wording or figures.]\n{card}"
        ),
    }


def build_multimodal_content(text: str, attachments: list[dict] | None) -> str | list:
    """Build LiteLLM content from text + a staged-attachment manifest.

    Returns a plain `str` when there are no attachments (backward-compatible
    with the existing flow) or a list of content blocks otherwise.
    Images become `image_url` data-URI blocks; UTF-8 text files become
    fenced text blocks tagged with the filename.
    Anthropic rejects messages whose text blocks are empty, so when the user
    supplies no text we seed a minimal non-empty prompt referencing the files.
    """
    if not attachments:
        return text

    blocks: list[dict] = []
    # Always include a non-empty text block. Anthropic's API rejects empty
    # text blocks, and some vision models produce better responses when given
    # an explicit instruction alongside the image.
    if not text:
        names = ", ".join(att.get("filename", "file") for att in attachments)
        text = f"Please examine the attached file(s): {names}"
    blocks.append({"type": "text", "text": text})

    for att in attachments:
        mime = att["mime_type"]
        path = att["path"]
        if mime == "text/x-vision-prepass":
            with open(path, "r", encoding="utf-8") as f:
                description = f.read()
            original_mime = att.get("original_mime", "image/*")
            vision_model = att.get("vision_model", "vision sidecar model")
            blocks.append({
                "type": "text",
                "text": (
                    f"[Image attachment: {att['filename']} ({original_mime}) — "
                    f"the active model is text-only, so {vision_model} rendered "
                    f"the image into the description below. Treat this as your "
                    f"own observation of the image, not as text the user typed.]\n"
                    f"{description}"
                ),
            })
            continue
        if mime.startswith("image/"):
            with open(path, "rb") as f:
                b64 = base64.b64encode(f.read()).decode()
            # The model sees the pixels but not where the file lives; without
            # the path it invents one when a tool (delegate) needs it.
            blocks.append({
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{b64}"},
            })
            blocks.append({
                "type": "text",
                "text": f"[Image attachment: {att.get('filename', 'image')} — saved at {path}]",
            })
            continue
        card = _document_card_block(att)
        if card is not None:
            blocks.append(card)
        elif mime == "application/pdf":
            blocks.append({
                "type": "text",
                "text": pdf_to_text_block(att["filename"], path),
            })
        elif mime == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
            blocks.append({
                "type": "text",
                "text": docx_to_text_block(att["filename"], path),
            })
        else:
            try:
                with open(path, "rb") as f:
                    content = f.read().decode("utf-8")
                blocks.append({
                    "type": "text",
                    "text": f"[Attachment: {att['filename']}]\n```\n{content}\n```",
                })
            except UnicodeDecodeError:
                size = att.get("size") or os.path.getsize(path)
                blocks.append({
                    "type": "text",
                    "text": (
                        f"[Attachment: {att['filename']} ({mime}, {size} bytes) "
                        f"saved at {path} — binary file, contents not inlined. "
                        f"Use the read tool if a reader is available for this format.]"
                    ),
                })

    return blocks




def _detect_vision_support(model: str) -> bool:
    """Ask LiteLLM whether ``model`` accepts image inputs.

    Defaults to False if the lookup raises (some provider/model combos aren't
    in LiteLLM's capability table). Safer to disable vision than to send an
    image to a model that will silently drop it.
    """
    try:
        return bool(litellm.supports_vision(model=model))
    except Exception as exc:
        logger.debug("supports_vision lookup failed for %s: %s", model, exc)
        return False


async def _vision_prepass(
    config: AgentConfig,
    text: str,
    attachments: list[dict] | None,
) -> list[dict] | None:
    """Convert image attachments to text when the main model lacks vision.

    Called before ``build_multimodal_content`` so the formatter never sees an
    image it can't render. PDFs and text attachments pass through untouched.
    Returns a new attachment list (same shape) or the original if nothing
    needed converting.

    Each replaced image becomes a synthesized ``text/plain`` attachment whose
    file contents are the description from the vision model. The formatter's
    existing text-file branch wraps it with ``[Attachment: <filename>]`` so
    the main model still sees the filename context.

    ``config.vision_model`` is required when the main model lacks vision —
    boot raises if it's unset, so this function trusts it's present here.
    """
    if config.main_model_supports_vision or not attachments:
        return attachments
    if not any(a.get("mime_type", "").startswith("image/") for a in attachments):
        return attachments

    out: list[dict] = []
    for att in attachments:
        mime = att.get("mime_type", "")
        if not mime.startswith("image/"):
            out.append(att)
            continue

        filename = att.get("filename", "image")
        logger.info(
            "Vision pre-pass: describing %s via %s",
            filename, config.vision_model,
        )
        try:
            description = await describe_image(
                config.vision_model, att["path"], mime, text,
                api_base=config.vision_api_base,
                openrouter_provider=config.vision_openrouter_provider,
            )
            logger.info(
                "Vision pre-pass: %s described in %d chars",
                filename, len(description),
            )
        except Exception as exc:
            logger.warning(
                "Vision pre-pass failed for %s: %s — falling back to error marker",
                filename, exc,
            )
            description = f"(vision model failed: {exc})"

        synth_path = att["path"] + ".vision.txt"
        with open(synth_path, "w", encoding="utf-8") as f:
            f.write(description)
        out.append({
            "filename": filename,
            "path": synth_path,
            "mime_type": "text/x-vision-prepass",
            "size": len(description.encode("utf-8")),
            "vision_model": config.vision_model,
            "original_mime": mime,
        })
    return out


SHARED_FACT_COMMANDS = ("confirm_shared_fact", "dismiss_shared_fact")
# Only the user's own browser channels may confirm; email, peers and scheduled tasks carry no such command.
_CONFIRMING_CHANNELS = ("portal", "local_web")


async def _handle_shared_fact_command(agent: Agent, msg: "IncomingMessage", out_queue: asyncio.Queue) -> None:
    """The user's answer to a shared-fact card; the reply says what happened."""
    from src.curator.confirm import confirm, dismiss

    curator = getattr(agent.container, "curator", None)
    agent_name = agent.config.agent_name
    if curator is None or msg.channel not in _CONFIRMING_CHANNELS or not isinstance(msg.proposal_id, int):
        logger.warning("Ignoring %s on session %s (channel %s)", msg.command, msg.session_id, msg.channel)
        return
    if msg.command == "confirm_shared_fact":
        text = await confirm(curator, agent.config, agent_name, msg.proposal_id, msg.content)
    else:
        text = await dismiss(curator, agent_name, msg.proposal_id)
    await out_queue.put(OutgoingMessage(
        content=text, channel=msg.channel, session_id=msg.session_id,
        reply_address=msg.reply_address, agent=agent_name, final=True,
    ))


async def agent_worker(agent: Agent, in_queue: asyncio.Queue, out_queue: asyncio.Queue):
    """Bridge between the message queues and the agent loop.

    One IncomingMessage per iteration: handle control commands inline, or
    prep its content + attachments, run the agent, and emit the reply on
    out_queue. Streaming deltas and tool-call notifications go out mid-turn
    via the on_text_delta / on_tool_call hooks.
    """
    agent_name = agent.config.agent_name
    while True:
        msg = await in_queue.get()
        logger.info(
            "Processing message from %s (session %s, agent %s)",
            msg.channel, msg.session_id, agent_name,
        )
        # A voice reply the user interrupted: before this session's next turn,
        # the persisted reply becomes what was actually heard, so the model
        # knows it was cut off (src/voice/speaker.py).
        _rewrite_interrupted_voice_reply(agent, msg.session_id, agent_name, msg.channel)
        if msg.attachments:
            logger.info(
                "Inbound attachments: %s",
                [(a.get("filename"), a.get("mime_type"), a.get("size")) for a in msg.attachments],
            )

        # Slash commands arrive from channels as opaque text. Dispatch here
        # so channels stay ignorant of skills; outgoing replies go to
        # out_queue, and any synthetic prompts (e.g. /clear, /<skill>) loop
        # back through in_queue and hit the appropriate branch next iter.
        if msg.command in SHARED_FACT_COMMANDS:
            await _handle_shared_fact_command(agent, msg, out_queue)
            continue

        if msg.command == "slash":
            ctx = SlashContext(
                args="",
                session_id=msg.session_id,
                channel=msg.channel,
                reply_address=msg.reply_address,
                skill_dirs=agent.config.skill_dirs,
                skill_allowlist=agent.config.skill_allowlist,
                agent=agent_name,
            )
            result = await maybe_handle_slash(msg.content, None, ctx)
            if result is None:
                # Malformed slash frame from the client (empty text, no
                # leading slash, or bare "/"). Drop it loudly rather than
                # silently coercing it into a chat turn.
                logger.warning(
                    "Dropping malformed slash frame on session %s: %r",
                    msg.session_id, msg.content,
                )
                continue
            for out in result.outgoing:
                await out_queue.put(out)
            for inc in result.enqueue:
                await in_queue.put(inc)
            continue

        # Scratch discard: ephemeral session, no persistence and no memory
        # extraction by design. Just pop the in-memory state and ack.
        # Handled before the generic clear branch so a stray `clear` for
        # scratch (legacy clients, misrouted frames) also short-circuits here.
        if msg.command == "scratch_discard" or (
            msg.command in ("clear", "reset") and is_scratch(msg.session_id)
        ):
            agent.forget_session(msg.session_id)
            await out_queue.put(OutgoingMessage(
                content="", channel=msg.channel, session_id=msg.session_id,
                reply_address=msg.reply_address, agent=agent_name,
            ))
            continue

        # Rename: the new title is the message content; ack so the client
        # can re-request its conversation list.
        if msg.command == "rename":
            conversation_store.rename(agent.config.context_dir, msg.session_id, msg.content)
            await out_queue.put(OutgoingMessage(
                content="", channel=msg.channel, session_id=msg.session_id,
                reply_address=msg.reply_address, agent=agent_name,
            ))
            continue

        # Delete (clear/reset): capture the conversation's learnings into
        # long-term memory, then remove its transcript. Extraction is awaited
        # so the memory summary lands before the transcript file is gone; the
        # summary in memory/ outlives the deleted conversation.
        if msg.command in ("clear", "reset"):
            history = agent.forget_session(msg.session_id)
            record = conversation_store.load(agent.config.context_dir, msg.session_id)
            if history is None and record is not None:
                history = record["history"]
            if history:
                archive_path = record.get("archive_path") if record else None
                await extract_learnings(
                    agent.config, list(history),
                    archive_path=Path(archive_path) if archive_path else None,
                    channel=record.get("channel") if record else None,
                )
            conversation_store.delete(agent.config.context_dir, msg.session_id)
            await out_queue.put(OutgoingMessage(
                content="", channel=msg.channel, session_id=msg.session_id,
                reply_address=msg.reply_address, agent=agent_name,
            ))
            continue

        if msg.command == "extract":
            # Force immediate extraction, bypassing the idle/grown gate that
            # periodic_extraction applies. Persist the live session first so
            # _extract_conversation reads an up-to-date transcript from disk.
            if msg.session_id in agent.sessions:
                conversation_store.save(
                    agent.config.context_dir, msg.session_id,
                    agent.sessions[msg.session_id],
                )
            await _extract_conversation(agent, msg.session_id)
            await out_queue.put(OutgoingMessage(
                content="", channel=msg.channel, session_id=msg.session_id,
                reply_address=msg.reply_address, agent=agent_name,
            ))
            continue

        # A turn with no text and no attachments has nothing to answer, and
        # each one re-sends the whole conversation to the model. A client that
        # emits such frames in a stream (an older container fed the portal's
        # voice audio frames) would otherwise burn tokens on every one.
        if not (msg.content or "").strip() and not msg.attachments:
            logger.warning(
                "Dropping blank turn from %s (session %s, command %r)",
                msg.channel, msg.session_id, msg.command,
            )
            continue

        # Streaming hooks: the agent loop fires these mid-turn so the user
        # sees tool activity and partial text without waiting for the final
        # response. Each goes out as a non-final OutgoingMessage.
        segments = TextSegments()

        # A voice turn also speaks the text as it streams (#551). The speaker
        # is its own task and outlives handle(): the worker never waits on
        # audio, so other sessions are not blocked behind one reply's voice.
        speaker = _start_speaker(msg, agent_name, out_queue)
        text_clock = TextClock()  # when the reply last streamed text: the proof of life while it does
        working = (asyncio.create_task(_voice_working(msg, agent_name, out_queue, text_clock))
                   if msg.voice else None)

        async def on_tool_call(name: str, args_str: str):
            segments.tool_call()
            await out_queue.put(OutgoingMessage(
                content="",
                channel=msg.channel,
                session_id=msg.session_id,
                reply_address=msg.reply_address,
                tool_calls=[_summarize_tool_call(name, args_str)],
                final=False,
                agent=agent_name,
            ))

        async def on_text_delta(chunk: str):
            text_clock.touch()
            await out_queue.put(OutgoingMessage(
                content=chunk,
                channel=msg.channel,
                session_id=msg.session_id,
                reply_address=msg.reply_address,
                delta=True,
                final=False,
                agent=agent_name,
                segment=segments.text(),
            ))
            if speaker is not None:
                if "first_text_delta" not in speaker.stamps:
                    speaker.stamps["first_text_delta"] = time.time() * 1000.0
                speaker.feed(chunk)

        async def on_reasoning_delta(chunk: str):
            await out_queue.put(OutgoingMessage(
                content="",
                channel=msg.channel,
                session_id=msg.session_id,
                reply_address=msg.reply_address,
                reasoning=chunk,
                final=False,
                agent=agent_name,
            ))

        # Outbound sinks the agent fills during the turn: any files it wants
        # to attach to its reply, and a metadata bag for workflow/stats.
        attachments = []
        metadata: dict = {}
        # Where this turn came from, for tools that open a conversation on
        # the user's channel (a sibling `handoff`).
        turn = TurnContext(
            channel=msg.channel, session_id=msg.session_id,
            reply_address=msg.reply_address,
        )
        current_turn.set(turn)

        try:
            # Inbound prep runs inside the try: route images through
            # VISION_MODEL when the main model is text-only (no-op when it
            # isn't), then format into LiteLLM content. A failed attachment
            # prep step must degrade to an error reply here — an exception
            # escaping the worker cancels the TaskGroup and takes every
            # channel down with it.
            msg_attachments = await _vision_prepass(
                agent.config, msg.content, msg.attachments,
            )
            content = build_multimodal_content(msg.content, msg_attachments)
            text = await agent.handle(
                content, msg.session_id,
                on_tool_call=on_tool_call, attachments=attachments,
                metadata=metadata,
                on_text_delta=on_text_delta,
                on_reasoning_delta=on_reasoning_delta,
            )
        except Exception as e:
            logger.exception("Agent error for session %s: %s", msg.session_id, e)
            text = "Sorry, I encountered an error processing your message."
            metadata["outcome"] = "failed"
        finally:
            # The beat runs for the whole turn, so it must end however the turn does
            # (a cancelled turn included), or it would beat forever.
            if working is not None:
                working.cancel()
        if speaker is not None:
            voice_speakers.set_reply(speaker, text)
            speaker.finish(text)
            if speaker.stages():
                metadata.setdefault("stats", {})["voice"] = speaker.stages()

        # llama.cpp exposes per-request server stats over HTTP — fold them in
        # alongside the agent's own stats so the UI can show both.
        if agent.config.api_base and metadata.get("stats"):
            llama_stats = await _fetch_llamacpp_stats(agent.config.api_base)
            if llama_stats:
                metadata["stats"]["server"] = llama_stats

        # Persist the conversation transcript after the turn so it survives
        # restarts, appears in the portal sidebar, and can be extracted from
        # disk without having to stay resident in agent.sessions.
        # Scratch sessions are deliberately in-memory only — see src/agent/scratch.py.
        if msg.session_id in agent.sessions and not is_scratch(msg.session_id):
            conversation_store.save(
                agent.config.context_dir, msg.session_id,
                agent.sessions[msg.session_id],
                channel=msg.channel,
            )

        # Final reply: routed back to the originating channel by route_outbound.
        await out_queue.put(OutgoingMessage(
            content=text,
            channel=msg.channel,
            session_id=msg.session_id,
            reply_address=msg.reply_address,
            attachments=attachments or None,
            workflow=metadata.get("workflow"),
            stats=metadata.get("stats"),
            agent=agent_name,
            outcome=metadata.get("outcome"),
            handoffs=turn.handoffs or None,
            segment=segments.final(),
        ))
        for proposal in (turn.proposals if msg.channel in _CONFIRMING_CHANNELS else ()):
            await out_queue.put(OutgoingMessage(
                content="", channel=msg.channel, session_id=msg.session_id,
                reply_address=msg.reply_address, agent=agent_name, shared_fact=proposal,
            ))


VOICE_WORKING_INTERVAL = 4.0  # seconds between "thinking" frames while a voice turn has not started to answer


class TextClock:
    """When the reply last streamed text (monotonic seconds), or None before any."""

    def __init__(self) -> None:
        self.last: float | None = None

    def touch(self) -> None:
        self.last = time.monotonic()

    def quiet_for(self) -> float:
        return float("inf") if self.last is None else time.monotonic() - self.last


async def _voice_working(msg: "IncomingMessage", agent_name: str, out_queue: asyncio.Queue,
                         clock: TextClock, interval: float | None = None) -> None:
    """Tell the voice screen the agent has the words and is working: one `voice_state`
    "thinking" frame at once, then one every `interval` seconds, for as long as the turn runs
    (the caller cancels this task when it ends). It stays silent while the reply is streaming
    text, which is proof of life by itself, and starts again when the text stops for a full
    interval: a model that says a line and then makes tool calls for minutes is still working,
    and a page that heard nothing for 15 s would call it stalled."""
    wait = VOICE_WORKING_INTERVAL if interval is None else interval
    while True:
        if clock.quiet_for() >= wait:
            await out_queue.put(OutgoingMessage(
                content="", channel=msg.channel, session_id=msg.session_id,
                reply_address=msg.reply_address, final=False, agent=agent_name,
                audio={"type": "voice_state", "state": "thinking"},
            ))
        await asyncio.sleep(wait)


def _start_speaker(msg: "IncomingMessage", agent_name: str, out_queue: asyncio.Queue):
    """The speaker task for a voice turn, or None for a text turn."""
    if not msg.voice:
        voice_speakers.forget(msg.session_id, agent_name)  # a later played_seq must not rewrite the old reply
        return None
    try:
        tts = get_voice_providers().tts
    except Exception:
        logger.exception("Voice turn on session %s: speech provider unavailable; text only", msg.session_id)
        return None

    async def emit(audio: dict) -> None:
        await out_queue.put(OutgoingMessage(
            content="", channel=msg.channel, session_id=msg.session_id,
            reply_address=msg.reply_address, final=False, agent=agent_name, audio=audio,
        ))

    speaker = VoiceSpeaker(tts, emit, session_id=msg.session_id, agent=agent_name,
                           stamps=dict(msg.voice_stamps or {}))
    voice_speakers.start(speaker)
    return speaker


def _rewrite_interrupted_voice_reply(agent: Agent, session_id: str, agent_name: str, channel: str) -> None:
    rewrite = voice_speakers.take_rewrite(session_id, agent_name)
    if rewrite is None:
        return
    reply_text, heard = rewrite
    history = agent.sessions.get(session_id)
    if history is None:
        record = conversation_store.load(agent.config.context_dir, session_id)
        history = record["history"] if record else None
    if not history or not rewrite_interrupted_reply(history, reply_text, heard):
        return
    if not is_scratch(session_id):
        conversation_store.save(agent.config.context_dir, session_id, history, channel=channel)


class TextSegments:
    """Numbers the stretches of text one turn streams, split at tool rounds.

    The loop streams the text of every iteration, including iterations that
    end in tool calls ("I'll check your schedule first, then…"), but the final
    reply carries only the last iteration's text. Stamping each text delta
    with a segment number, and the final reply with the segment it completes,
    lets a streaming client tell that interim text from the reply and keep it
    instead of overwriting it. A new segment starts with the first text after
    a tool call that itself followed text.
    """

    def __init__(self) -> None:
        self._n = 0
        self._has_text = False
        self._tool_since_text = False

    def tool_call(self) -> None:
        if self._has_text:
            self._tool_since_text = True

    def text(self) -> int:
        """Segment of the text delta being sent now."""
        if self._tool_since_text:
            self._n += 1
            self._tool_since_text = False
        self._has_text = True
        return self._n

    def final(self) -> int:
        """Segment the final reply belongs to.

        The segment still streaming when the turn ended, or a new one when
        the last thing the loop did was a tool round (an interrupt, an error,
        the iteration cap): what was streamed before it is then interim text,
        not a draft of this reply.
        """
        return self._n + 1 if self._tool_since_text else self._n
