"""PortalChannel — outbound WebSocket to the Curunir Portal.

Connects to wss://<portal>/ws/agent with `Authorization: Bearer <token>`.
Receives wrapped user messages from the portal; emits wrapped agent
messages, history snapshots, and conversation-list snapshots back.
Reconnects with exponential backoff on retryable failures. Auth
failure (4003) and replaced (4002) are terminal.

A `conversations_request` (frame or `command`) is answered with a
`conversations_snapshot` listing the user's persisted conversations,
mirroring the `history_request`/`skills_request` flows.

Outbound agent_message frames sent while disconnected (or that fail
mid-send) are buffered and replayed in order on the next successful
connect, so a brief socket blip doesn't silently swallow a reply.
History snapshots and streaming deltas are not buffered — both are
regenerable.

Inbound chat-content `user_message` frames are deduplicated within a
short time window: the portal/network layer sometimes delivers the
same frame 2–3 times, and each duplicate would otherwise run a full
agent turn. An identical frame for the same session seen within
`_DEDUP_WINDOW_SEC` is dropped. Control frames (interrupt, history,
skills) are not deduped.

Heartbeat contract. The portal server drives an application-level
heartbeat (a `{"type": "ping"}` data frame every ~15s) to hold the
socket open past the proxy's ~25–36s idle window — otherwise the
connection carries no traffic between agent turns and flaps (issue
#481). This channel answers each `ping` with `{"type": "pong"}` and
treats a `pong` as a silent no-op; neither runs an agent turn. As
belt-and-suspenders, `websockets.connect` is given explicit protocol-
level `ping_interval`/`ping_timeout` keepalive too.

Enabled when both CURUNIR_PORTAL_URL and CURUNIR_PORTAL_TOKEN are set.
"""

import asyncio
import base64
import hashlib
import json
import logging
import mimetypes
import os
import random
import time
from collections import deque
from typing import Any

import websockets
import websockets.exceptions

from src.channels._agent_field import agent_of, call_provider, request_cancel
from src.runtime_settings import set_reasoning, settings_body
from src.voice.listener import VOICE_FRAME_TYPES, handle_voice_frame, listeners as voice_listeners
from src.channels._attachments import (
    _MAX_DOC_BYTES,
    _decode_attachments,
    _enrich_attachments,
    _stage_attachments,
)
from src.channels.base import IncomingMessage, OutgoingMessage
from src.local_ui import readers
from src.channels.frames import (
    agent_message_frame, audio_frame, confirm_shared_fact_frame, file_data_frame, shared_fact_command, files_snapshot_frame, reasoning_frame, reply_frame, settings_snapshot_frame,
)


logger = logging.getLogger(__name__)

PORTAL_SESSION_ID = "portal"  # Legacy fallback when the portal omits session_id.

_BACKOFF_INITIAL = 1.0
_BACKOFF_MAX = 30.0
_TERMINAL_CODES = {4002, 4003}

# A connection must stay up at least this long before we treat it as healthy
# and reset the backoff counter. Without this floor, a portal/proxy that
# accepts then immediately drops the socket would reset `attempt` on every
# connect, so the backoff never grows and the retry loop becomes a hot ~1s
# storm. A connect-then-immediate-close therefore lets backoff climb to
# _BACKOFF_MAX instead.
_STABLE_CONNECTION_SEC = 30.0

# How many outbound frames to hold while disconnected. A full agent reply
# (text + attachments) is one frame, so this is generous; the oldest frames
# are dropped first if it overflows.
_OUTBOUND_BUFFER_MAX = 64

# Protocol-level keepalive for the client socket (belt-and-suspenders
# alongside the portal-driven application heartbeat). websockets sends a WS
# ping every _WS_PING_INTERVAL and drops the socket if no pong arrives within
# _WS_PING_TIMEOUT.
_WS_PING_INTERVAL = 20.0
_WS_PING_TIMEOUT = 20.0

# Inbound dedup: an identical content frame for the same session seen
# within this window is treated as a duplicate and dropped. The observed
# duplicates land within ~0–2s of each other; a 5s window stays well clear
# of a user legitimately retyping the same message minutes later.
_DEDUP_WINDOW_SEC = 5.0
# How many recent content-frame hashes to retain for the dedup check.
_DEDUP_HISTORY_MAX = 32


def _backoff_with_jitter(attempt: int) -> float:
    base = min(_BACKOFF_INITIAL * (2 ** attempt), _BACKOFF_MAX)
    jitter = base * 0.2 * (random.random() * 2 - 1)
    return max(0.0, base + jitter)


def _read_generated_file(cfg, path: str) -> dict:
    """One generated file as a ``file_data`` frame; any mime type, up to 10 MB."""
    try:
        target = readers.generated_file_path(cfg, path)
        if target.stat().st_size > _MAX_DOC_BYTES:
            return file_data_frame(path, error="file is larger than 10 MB")
        mime, _ = mimetypes.guess_type(target.name)
        return file_data_frame(
            path, name=target.name, mime=mime or "application/octet-stream",
            data=base64.b64encode(target.read_bytes()).decode("ascii"),
        )
    except ValueError:
        return file_data_frame(path, error="invalid path")
    except OSError:
        return file_data_frame(path, error="file not found")


class PortalChannel:
    def __init__(
        self,
        in_queue: asyncio.Queue,
        url: str,
        token: str,
        history_provider: "callable[[str], list[dict]] | None" = None,
        skills_provider: "callable[[], list[dict]] | None" = None,
        shared_fact_cards_provider: "callable[..., list[dict]] | None" = None,
        conversations_provider: "callable[[], list[dict]] | None" = None,
        uploads_dir: str | None = None,
        cancel_session: "callable[[str], bool] | None" = None,
        project_root: str | None = None,
        config=None,
        agent_configs: dict | None = None,
    ):
        self.in_queue = in_queue
        self.url = url
        self.token = token
        self.history_provider = history_provider or (lambda _sid: [])
        self.skills_provider = skills_provider or (lambda: [])
        # Pending shared-fact cards for a conversation, sent again after its history (src/curator/confirm.py).
        self.shared_fact_cards_provider = shared_fact_cards_provider or (lambda *a, **k: [])
        self.conversations_provider = conversations_provider or (lambda: [])
        # run.py passes the container's shared uploads dir and the repo root;
        # the cwd fallbacks only serve direct construction (tests).
        self.uploads_dir = uploads_dir or os.path.join(
            os.getcwd(), "context", "uploads"
        )
        self.project_root = project_root or os.getcwd()
        self.cancel_session = cancel_session
        # Whose generated files a files_request lists: the default agent's
        # config, or a named agent's from agent_configs.
        self.config = config
        self.agent_configs = dict(agent_configs or {})
        self._connection: Any = None
        self._terminate = False
        # Serialized agent_message frames that couldn't be sent because the
        # socket was down; flushed (in order) on the next successful connect.
        self._outbound: deque[str] = deque(maxlen=_OUTBOUND_BUFFER_MAX)
        # (monotonic_ts, frame_hash) of recently-seen content frames, for
        # time-windowed inbound dedup. See _is_duplicate.
        self._recent: deque[tuple[float, str]] = deque(maxlen=_DEDUP_HISTORY_MAX)

    async def start(self) -> None:
        attempt = 0
        while not self._terminate:
            connected_at: float | None = None
            clean_close = False
            try:
                async with websockets.connect(
                    self.url,
                    additional_headers={"Authorization": f"Bearer {self.token}"},
                    max_size=32 * 1024 * 1024,
                    ping_interval=_WS_PING_INTERVAL,
                    ping_timeout=_WS_PING_TIMEOUT,
                ) as ws:
                    logger.info("PortalChannel connected to %s", self.url)
                    connected_at = time.monotonic()
                    # Drain anything buffered while disconnected before we
                    # publish the connection — keeps _connection None so any
                    # concurrent send() appends behind the backlog rather than
                    # racing ahead of it.
                    await self._flush_outbound(ws)
                    self._connection = ws
                    await self._read_loop(ws)
                    # _read_loop returned *without* raising → the portal closed
                    # the socket with a normal code (1000/1001); the websockets
                    # async-iterator ends silently for those. That otherwise
                    # leaves no log line, so a portal/proxy that hangs up right
                    # after accept looks like a mysterious bare-reconnect loop.
                    # Flag it so the retry below logs the clean close + uptime.
                    clean_close = True
            except websockets.exceptions.InvalidStatus as e:
                code = getattr(e.response, "status_code", None)
                logger.error("Portal upgrade rejected: %s", code)
                if code in (401, 403):
                    self._terminate = True
                    return
            except websockets.exceptions.ConnectionClosed as e:
                code = e.code
                if code in _TERMINAL_CODES:
                    logger.error("Portal closed connection (terminal): %s %s",
                                 code, e.reason)
                    self._terminate = True
                    return
                logger.warning("Portal connection closed: %s %s; will retry",
                               code, e.reason)
            except (OSError, asyncio.TimeoutError) as e:
                logger.warning("Portal connect failed: %s; will retry", e)
            except asyncio.CancelledError:
                logger.info("PortalChannel cancelled")
                raise
            finally:
                self._connection = None
                voice_listeners.close_channel("portal")  # the browsers are gone with the relay

            if self._terminate:
                return

            uptime = (
                time.monotonic() - connected_at
                if connected_at is not None else 0.0
            )
            if clean_close:
                logger.warning(
                    "Portal closed connection cleanly after %.1fs (no error "
                    "code); will retry. The portal-driven heartbeat should "
                    "hold the socket open between turns; repeated short-lived "
                    "closes mean the heartbeat isn't reaching us (proxy "
                    "stripping data frames, or PORTAL_WS_HEARTBEAT_SEC set "
                    "above the proxy idle window).", uptime,
                )
            # Only a connection that *stayed up* long enough is treated as
            # healthy and resets the backoff. A connect-then-immediate-close
            # leaves `attempt` climbing, so a flapping portal backs off toward
            # _BACKOFF_MAX instead of becoming a ~1s hot loop.
            if connected_at is not None and uptime >= _STABLE_CONNECTION_SEC:
                attempt = 0

            delay = _backoff_with_jitter(attempt)
            attempt = min(attempt + 1, 6)
            await asyncio.sleep(delay)

    async def _read_loop(self, ws) -> None:
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                logger.warning("Portal sent invalid JSON; ignoring")
                continue
            mtype = msg.get("type")
            if mtype == "ping":
                # Portal-driven heartbeat — answer over the same socket so the
                # connection carries traffic past the proxy idle window. Not an
                # agent turn.
                await self._send_pong()
            elif mtype == "pong":
                # A pong (portal echoing our own heartbeat) — silent no-op.
                pass
            elif mtype == "user_message":
                await self._handle_user_message(msg.get("payload") or {})
            elif mtype == "history_request":
                await self._handle_history_request(msg.get("payload") or {})
            elif mtype == "skills_request":
                await self._handle_skills_request(msg.get("payload") or {})
            elif mtype == "conversations_request":
                await self._handle_conversations_request(msg.get("payload") or {})
            else:
                logger.warning("Portal sent unknown type %r; ignoring", mtype)

    async def _send_pong(self) -> None:
        """Reply to a portal heartbeat `ping` with a `pong` data frame."""
        if self._connection is None:
            return
        try:
            await self._connection.send(json.dumps({"type": "pong"}))
        except websockets.exceptions.ConnectionClosed:
            self._connection = None
            logger.warning("Portal closed while sending heartbeat pong")

    async def _handle_user_message(self, payload: dict) -> None:
        session_id = payload.get("session_id") or PORTAL_SESSION_ID
        # The portal service forwards the browser payload verbatim, so an
        # `agent` field set by the browser reaches us with no service change.
        agent = agent_of(payload)
        if payload.get("type") in VOICE_FRAME_TYPES:
            async def emit(frame: dict) -> None:
                await self._deliver(json.dumps(agent_message_frame(frame)), ephemeral=True)

            await handle_voice_frame(
                payload, channel="portal", session_id=session_id, agent=agent,
                enqueue=self.in_queue.put, emit=emit,
                cancel=lambda: request_cancel(self.cancel_session, session_id, agent),
            )
            return
        if payload.get("type") in ("settings_request", "set_reasoning"):
            # Typed, so a container without this code drops them below rather
            # than reading a `command` frame as an empty chat turn.
            await self._handle_settings(payload, session_id, agent)
            return
        if payload.get("type") is not None:
            # Chat frames never carry `type`; only frame kinds the portal added
            # do. One this container doesn't know (the portal deploys ahead of
            # containers) is not a chat turn, so drop it rather than answer it.
            logger.warning(
                "PortalChannel: ignoring unknown frame type %r (session %s)",
                payload.get("type"), session_id,
            )
            return
        if payload.get("command") == "interrupt":
            delivered = request_cancel(self.cancel_session, session_id, agent,
                                       played_seq=payload.get("played_seq"))
            logger.info(
                "Interrupt requested for portal session %s (delivered=%s)",
                session_id, delivered,
            )
            return
        if payload.get("command") == "history_request":
            await self._handle_history_request({"session_id": session_id, "agent": agent})
            return

        if payload.get("command") == "skills_request":
            await self._handle_skills_request({"session_id": session_id, "agent": agent})
            return

        if payload.get("command") == "conversations_request":
            await self._handle_conversations_request({"session_id": session_id, "agent": agent})
            return

        if payload.get("command") == "files_request":
            await self._handle_files_request(session_id, agent)
            return

        if payload.get("command") == "file_request":
            await self._handle_file_request(session_id, agent, payload.get("path"))
            return

        if payload.get("command") in ("confirm_shared_fact", "dismiss_shared_fact"):
            await self.in_queue.put(shared_fact_command(
                payload, channel="portal", session_id=session_id, agent=agent))
            return

        if payload.get("command") == "scratch_discard":
            # Ephemeral session reset — bypass the dedup window so two rapid
            # Start-overs (or a Start-over right after a switch-away) both
            # fire. Dropping one could leave a ghost scratch session in
            # agent.sessions on the server.
            await self.in_queue.put(IncomingMessage(
                content="",
                channel="portal",
                session_id=session_id,
                reply_address={},
                command="scratch_discard",
                agent=agent,
            ))
            return

        if payload.get("command") == "slash":
            # Channels don't interpret slash — agent_worker does.
            # Forward the raw text on the queue with command=slash.
            await self.in_queue.put(IncomingMessage(
                content=payload.get("text", ""),
                channel="portal",
                session_id=session_id,
                reply_address={},
                command="slash",
                agent=agent,
            ))
            return

        decoded, err = _decode_attachments(payload.get("attachments"))
        if err is not None:
            await self.send(OutgoingMessage(
                content=f"Attachment rejected: {err}",
                channel="portal",
                session_id=session_id,
                reply_address={},
                final=True,
            ))
            return

        if self._is_duplicate(payload):
            logger.info(
                "PortalChannel: dropped duplicate user_message (session %s)",
                session_id,
            )
            return

        manifest = (
            _stage_attachments(decoded, session_id, self.uploads_dir)
            if decoded else None
        )
        await self.in_queue.put(IncomingMessage(
            content=payload.get("content", ""),
            channel="portal",
            session_id=session_id,
            reply_address={},
            command=payload.get("command") or None,
            attachments=manifest,
            agent=agent,
            voice=bool(payload.get("voice")),
        ))

    def _is_duplicate(self, payload: dict) -> bool:
        """True if this content frame was already seen within the dedup window.

        The portal/network layer occasionally delivers the same `user_message`
        frame 2–3 times; without this check each copy runs a full agent turn.
        The payload carries `session_id`, `content`, and `attachments`, so an
        identical resend hashes identically. Entries older than the window are
        pruned so a legitimate later resend of the same text is not dropped.
        """
        digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True).encode("utf-8")
        ).hexdigest()
        now = time.monotonic()
        while self._recent and now - self._recent[0][0] > _DEDUP_WINDOW_SEC:
            self._recent.popleft()
        if any(h == digest for _, h in self._recent):
            return True
        self._recent.append((now, digest))
        return False

    async def _handle_history_request(self, payload: dict) -> None:
        if self._connection is None:
            return
        session_id = payload.get("session_id") or PORTAL_SESSION_ID
        agent = agent_of(payload)
        messages = call_provider(self.history_provider, session_id, agent=agent)
        # Inline attachment content/data so a reopened conversation renders
        # its files without a second fetch — same enrichment the live reply
        # path applies in send().
        for m in messages:
            if m.get("attachments"):
                _enrich_attachments(m["attachments"], self.project_root)
        try:
            await self._connection.send(json.dumps({
                "type": "history_snapshot",
                "session_id": session_id,
                "messages": messages,
                **({"agent": agent} if agent else {}),
            }))
        except websockets.exceptions.ConnectionClosed:
            logger.warning("Portal closed during history snapshot send")
            return
        for card in call_provider(self.shared_fact_cards_provider, session_id, agent=agent):
            await self.send(OutgoingMessage(
                content="", channel="portal", session_id=session_id, reply_address={},
                agent=card["agent"], shared_fact={"proposal_id": card["proposal_id"], "text": card["text"]},
            ))

    async def _handle_skills_request(self, payload: dict) -> None:
        if self._connection is None:
            return
        session_id = payload.get("session_id") or PORTAL_SESSION_ID
        agent = agent_of(payload)
        skills = call_provider(self.skills_provider, agent=agent)
        try:
            await self._connection.send(json.dumps({
                "type": "skills_snapshot",
                "session_id": session_id,
                "skills": skills,
                **({"agent": agent} if agent else {}),
            }))
        except websockets.exceptions.ConnectionClosed:
            logger.warning("Portal closed during skills snapshot send")

    async def _handle_conversations_request(self, payload: dict) -> None:
        if self._connection is None:
            return
        session_id = payload.get("session_id") or PORTAL_SESSION_ID
        agent = agent_of(payload)
        conversations = call_provider(self.conversations_provider, agent=agent)
        try:
            await self._connection.send(json.dumps({
                "type": "conversations_snapshot",
                "session_id": session_id,
                "conversations": conversations,
                **({"agent": agent} if agent else {}),
            }))
        except websockets.exceptions.ConnectionClosed:
            logger.warning("Portal closed during conversations snapshot send")

    def _files_config(self, agent: str | None):
        """The config a files request addresses, or None for an unknown agent."""
        return self.config if not agent else self.agent_configs.get(agent)

    async def _send_reply(self, frame: dict, session_id: str, agent: str | None) -> None:
        """Send a reply frame inside the relay envelope, routed by session id."""
        payload = {**frame, "session_id": session_id, **({"agent": agent} if agent else {})}
        await self._deliver(json.dumps(agent_message_frame(payload)), ephemeral=True)

    async def _handle_settings(self, payload: dict, session_id: str, agent: str | None) -> None:
        """Answer a Thinking-setting read, or change the level and answer with the result."""
        cfg = self._files_config(agent)
        if cfg is None:
            frame = settings_snapshot_frame(None, error="unknown agent")
        else:
            error = None
            if payload.get("type") == "set_reasoning":
                try:
                    await asyncio.to_thread(set_reasoning, cfg, payload.get("level"))
                except (ValueError, OSError) as e:
                    error = str(e)
            frame = settings_snapshot_frame(settings_body(cfg), error=error)
        await self._send_reply(frame, session_id, agent)

    async def _handle_files_request(self, session_id: str, agent: str | None) -> None:
        cfg = self._files_config(agent)
        if cfg is None:
            frame = files_snapshot_frame([], error="unknown agent")
        else:
            frame = files_snapshot_frame(await asyncio.to_thread(readers.generated_files, cfg))
        await self._send_reply(frame, session_id, agent)

    async def _handle_file_request(self, session_id: str, agent: str | None, path) -> None:
        cfg = self._files_config(agent)
        path = path if isinstance(path, str) else ""
        if cfg is None:
            frame = file_data_frame(path, error="unknown agent")
        else:
            frame = await asyncio.to_thread(_read_generated_file, cfg, path)
        await self._send_reply(frame, session_id, agent)

    async def _flush_outbound(self, ws) -> None:
        """Replay buffered frames over a freshly-opened socket, in order.

        Pops each frame only after it's sent, so a mid-flush disconnect
        leaves the remainder buffered for the next reconnect. Concurrent
        send() calls (which see _connection still None) append behind us.
        """
        if self._outbound:
            logger.info("PortalChannel: flushing %d buffered outbound frame(s)",
                        len(self._outbound))
        while self._outbound:
            await ws.send(self._outbound[0])
            self._outbound.popleft()

    async def send(self, msg: OutgoingMessage) -> None:
        # Enrich first so a buffered frame is fully self-contained (file
        # content inlined, paths normalized) — don't want to re-read disk
        # on flush, the file may be gone by then.
        if msg.attachments:
            _enrich_attachments(msg.attachments, self.project_root)

        if msg.reasoning:
            payload = {**reasoning_frame(msg), "session_id": msg.session_id}
            await self._deliver(json.dumps(agent_message_frame(payload)), ephemeral=True)
            return

        if msg.shared_fact:
            payload = {**confirm_shared_fact_frame(msg), "session_id": msg.session_id}
            await self._deliver(json.dumps(agent_message_frame(payload)), ephemeral=False)
            return

        if msg.audio:
            # Its own frame shape inside the relay envelope: the service only
            # needs ``session_id`` to route it, the browser sees ``type``.
            payload = {**audio_frame(msg), "session_id": msg.session_id}
            await self._deliver(json.dumps(agent_message_frame(payload)), ephemeral=True)
            return

        wrapped = agent_message_frame({"session_id": msg.session_id, **reply_frame(msg)})
        await self._deliver(json.dumps(wrapped), ephemeral=msg.delta)

    async def _deliver(self, frame: str, *, ephemeral: bool) -> None:
        """Send one wrapped frame; buffer it for the reconnect unless ephemeral.

        Streaming deltas and audio slices are ephemeral UI updates: the final
        message carries the full content, so they are dropped silently."""
        if self._connection is None:
            if ephemeral:
                return
            self._outbound.append(frame)
            logger.info("PortalChannel: no connection; buffered outbound "
                        "(%d queued)", len(self._outbound))
            return
        try:
            await self._connection.send(frame)
        except websockets.exceptions.ConnectionClosed:
            self._connection = None
            if ephemeral:
                logger.warning("Portal closed while sending delta; dropped")
                return
            self._outbound.append(frame)
            logger.warning("Portal closed while sending; buffered outbound "
                           "(%d queued)", len(self._outbound))
