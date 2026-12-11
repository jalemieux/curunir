"""propose_shared_fact: store a wording as pending and ask the user to confirm.

It submits nothing. The platform, not the model, enforces the user's approval:
only the user's ``confirm_shared_fact`` command (a channel frame the model
cannot send) merges the exact stored text (src/curator/confirm.py).
"""

import asyncio

from src.config import AgentConfig
from src.curator.store import Refused
from src.turn_context import current_turn

# Held back until the confirmation card of #752 ships; the tool is not offered to the model before.
# Whoever merges the card (the pull request of #752) sets this to True in the same change.
OFFERED = False


def offered(container) -> bool:
    """True when this container's agents get the tool: the curator is on, the user is an outbound target, the card has shipped."""
    return bool(
        OFFERED and container is not None and getattr(container, "curator", None) is not None
        and "user" in container.manifest.outbound
    )


async def exec_propose_shared_fact(args: dict, config: AgentConfig, agent=None, on_tool_call=None) -> str:
    container = getattr(agent, "container", None)
    if not offered(container):
        return "Error: shared facts are not available here"
    turn = current_turn.get()
    if turn is None or turn.channel not in ("portal", "local_web"):
        return "Error: a shared fact can only be proposed in a conversation in the app, where the user can confirm it"
    text = args.get("text")
    if not isinstance(text, str):
        return "Error: 'text' is required"
    try:
        proposal_id = await asyncio.to_thread(container.curator.submit, config.agent_name, text, None, turn.session_id)
    except Refused as exc:
        return f"Error: {exc}"
    stored = (await asyncio.to_thread(container.curator.get, proposal_id))["text"]
    turn.proposals.append({"proposal_id": proposal_id, "text": stored})
    return (
        "Pending, not saved. A card with this exact wording is shown to the user. "
        "Ask them to confirm it there, and do not say it is saved until they do."
    )
