"""Outbound frame shapes: one place that names each frame a channel sends.

Builders return plain dicts and change no wire format. Channels add their own
routing fields (for example ``session_id``) on top. Channels move onto these
one at a time.
"""

from src.channels.base import IncomingMessage, OutgoingMessage


def hello_frame(
    session_id: str,
    *,
    model: str | None = None,
    persona: str | None = None,
    agents: list[dict] | None = None,
) -> dict:
    """First frame on a connection: the session id plus what the server runs.

    ``model`` is kept so the legacy CLI's "model: ..." line still renders.
    """
    frame: dict = {"type": "hello", "session_id": session_id}
    if model:
        frame["model"] = model
    if persona:
        frame["persona"] = persona
    if agents:
        frame["agents"] = agents
    return frame


def reply_frame(msg: OutgoingMessage) -> dict:
    """An agent reply or streaming delta: content, tool calls and metadata."""
    frame: dict = {
        "content": msg.content,
        "tool_calls": msg.tool_calls,
        "final": msg.final,
        "delta": msg.delta,
        "attachments": msg.attachments if msg.attachments else None,
        "workflow": msg.workflow,
        "stats": msg.stats,
    }
    if msg.agent:
        frame["agent"] = msg.agent
    if msg.outcome:
        frame["outcome"] = msg.outcome
    if msg.segment is not None:
        frame["segment"] = msg.segment
    return frame


def audio_frame(msg: OutgoingMessage) -> dict:
    """A voice frame: the audio payload (it carries its own ``type``) and the agent."""
    return {**msg.audio, **({"agent": msg.agent} if msg.agent else {})}


def agent_message_frame(payload: dict) -> dict:
    """The portal relay envelope around a reply or audio frame."""
    return {"type": "agent_message", "payload": payload}


def reasoning_frame(msg: OutgoingMessage) -> dict:
    """A piece of the model's reasoning text, live only. Not part of the reply."""
    return {"type": "reasoning_delta", "content": msg.reasoning, **({"agent": msg.agent} if msg.agent else {})}


def confirm_shared_fact_frame(msg: OutgoingMessage) -> dict:
    """Ask the user to approve one exact wording for the shared corpus.

    The only way a proposal becomes an entry is the user's ``confirm_shared_fact``
    command for this ``proposal_id`` with the same ``text``.
    """
    return {
        "type": "confirm_shared_fact", "proposal_id": msg.shared_fact["proposal_id"],
        "text": msg.shared_fact["text"], "action": "add",
        **({"agent": msg.agent} if msg.agent else {}),
    }


def shared_fact_command(payload: dict, *, channel: str, session_id: str, agent: str | None) -> IncomingMessage:
    """The user's ``confirm_shared_fact`` / ``dismiss_shared_fact`` frame as a queue message.

    ``proposal_id`` is kept only when it is a real integer (not a bool); the worker
    ignores a command without one. One place for both browser channels.
    """
    pid, text = payload.get("proposal_id"), payload.get("text")
    return IncomingMessage(
        content=text if isinstance(text, str) else "", channel=channel, session_id=session_id,
        reply_address={}, command=payload["command"], agent=agent,
        proposal_id=pid if isinstance(pid, int) and not isinstance(pid, bool) else None,
    )


def files_snapshot_frame(files: list[dict], *, error: str | None = None) -> dict:
    """The generated-files listing: the rows ``readers.generated_files`` returns."""
    return {"type": "files_snapshot", "files": files, **({"error": error} if error else {})}


def settings_snapshot_frame(body: dict | None, *, error: str | None = None) -> dict:
    """The Thinking setting (``runtime_settings.settings_body``), or an ``error`` saying why not."""
    return {"type": "settings_snapshot", **(body or {}), **({"error": error} if error else {})}


def file_data_frame(path: str, *, name: str = "", mime: str | None = None,
                    data: str | None = None, error: str | None = None) -> dict:
    """One generated file as base64 ``data``, or an ``error`` saying why not."""
    frame: dict = {"type": "file_data", "path": path}
    if error:
        frame["error"] = error
    else:
        frame.update(name=name, mime=mime, data=data)
    return frame
