"""The user's confirmation: the one way a proposal becomes an entry."""

import asyncio
import logging

from src.config import AgentConfig
from src.curator.label import CONFLICT, DUPLICATE, LABELS, OK, label
from src.curator.store import PENDING, RETIRE, Curator, Refused

logger = logging.getLogger(__name__)

NOT_FOUND = "I cannot find that proposal any more (it may be older than a day). Ask me to propose it again."


async def confirm(curator: Curator, config: AgentConfig, agent: str, proposal_id: int, text: str) -> str:
    """Merge the proposal if the user's text is byte for byte the stored text. Returns what to tell them.

    Refused: an unknown, answered or old proposal, one that another agent made,
    and any change of the wording. The label step may only stop a merge.
    """
    row = await asyncio.to_thread(curator.get, proposal_id)
    if row is None or row["agent"] != agent or row["state"] != PENDING:
        return NOT_FOUND
    try:
        await asyncio.to_thread(curator.confirm, proposal_id, text)   # the store checks the exact text
    except Refused:
        return "The wording changed, so I did not save it. Nothing was shared."
    if row["kind"] == RETIRE:   # the user confirmed what goes; there is nothing new to check
        try:
            await asyncio.to_thread(curator.merge, proposal_id)
        except Refused as exc:
            return f"I did not remove it: {exc}."
        return "Removed from the shared notes. The earlier wording stays in the history."
    try:
        verdict = await label(config, text, await asyncio.to_thread(curator.entry_texts))
    except Exception as exc:  # noqa: BLE001 - a failed label is a flag, never an ok
        logger.warning("curator: label step failed: %s", exc)
        verdict = "flag"
    if verdict == OK:
        try:
            await asyncio.to_thread(curator.merge, proposal_id)
        except Refused as exc:
            return f"I did not save it: {exc}."
        return "Saved to the shared notes. Every assistant in this instance will see it."
    await asyncio.to_thread(curator.reject, proposal_id)
    if verdict == DUPLICATE:
        return "The shared notes already say this, so nothing was added."
    if verdict == CONFLICT:
        return "This conflicts with an existing shared note, so I did not save it. The owner can sort that out."
    return "I could not check this against the shared notes, so I did not save it. Nothing was shared."


def pending_cards(container, session_id: str, agent: str | None = None) -> list[dict]:
    """``{proposal_id, text, agent}`` for the cards a conversation should show again:
    its agent's proposals from this session that the user has not answered yet."""
    curator = getattr(container, "curator", None)
    target = container.resolve(agent) if curator is not None else None
    if target is None:
        return []
    name = target.config.agent_name
    return [{**card, "agent": name} for card in curator.pending_for(name, session_id)]


async def dismiss(curator: Curator, agent: str, proposal_id: int) -> str:
    row = await asyncio.to_thread(curator.get, proposal_id)
    if row is None or row["agent"] != agent or row["state"] != PENDING:
        return NOT_FOUND
    await asyncio.to_thread(curator.reject, proposal_id)
    return "Okay, I did not share it."
