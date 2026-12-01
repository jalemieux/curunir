"""Background loops that extract learnings and run the dreaming skill."""

import asyncio
import logging
import logging.handlers
from pathlib import Path

import time


from src.agent import conversation_store
from src.agent.agent import Agent
from src.memory_extractor import extract_learnings
from src.skills import load_skill


logger = logging.getLogger(__name__)


_MAX_EXTRACT_ATTEMPTS = 3


async def _extract_conversation(agent: Agent, session_id: str) -> None:
    """Run memory extraction for one persisted conversation.

    Reads the transcript from context/conversations/ — so a conversation no
    longer has to be live in ``agent.sessions`` to be summarized — reuses its
    recorded archive path if any, and stamps the extraction metadata back so
    the conversation is not re-extracted until it grows again.
    """
    record = conversation_store.load(agent.config.context_dir, session_id)
    if record is None:
        return
    archive_path = record.get("archive_path")
    try:
        written = await extract_learnings(
            agent.config, record["history"],
            archive_path=Path(archive_path) if archive_path else None,
            channel=record.get("channel"),
            strict=True,
        )
    except Exception:
        # Leave it unstamped so the next pass retries; give up after a few
        # attempts so one bad transcript does not retry every pass forever.
        failures = conversation_store.add_extract_failure(
            agent.config.context_dir, session_id)
        if failures < _MAX_EXTRACT_ATTEMPTS:
            return
        logger.error("giving up extracting %s after %d attempts", session_id, failures)
        written = None
    conversation_store.set_extracted(
        agent.config.context_dir, session_id,
        str(written) if written is not None else archive_path,
    )



_SESSION_IDLE_SEC = 3600  # an idle session leaves memory; its transcript reloads from disk


async def _run_extraction_pass(agent: Agent) -> None:
    """One disk-driven extraction pass.

    Summarizes every persisted conversation whose transcript has settled and
    grown since its last extraction (see conversation_store.due_for_extraction).
    """
    for session_id in conversation_store.due_for_extraction(agent.config.context_dir):
        await _extract_conversation(agent, session_id)
    agent.evict_idle_sessions(_SESSION_IDLE_SEC)


async def periodic_extraction(agents: list[Agent], interval_sec: int):
    """Periodically extract learnings from settled conversations on disk.

    One loop per container: each tick visits every agent in turn (its own
    conversations/ → its own memory/), so the LLM calls are serialized
    instead of N loops waking together, and shared files have one writer.
    """
    while True:
        await asyncio.sleep(interval_sec)
        for agent in agents:
            try:
                await _run_extraction_pass(agent)
            except Exception as e:
                logger.exception(
                    "extraction pass failed for agent %s: %s",
                    agent.config.agent_name, e,
                )


async def _dreaming_pass(agent: Agent) -> None:
    skill_content = load_skill("dreaming", agent.config.skill_dirs,
                               paths=agent.config.path_vars)
    if skill_content.startswith("Skill not found"):
        logger.warning("Dreaming skill not found; skipping")
        return
    session_id = f"system:dreaming:{int(time.time())}"
    logger.info(
        "Firing dreaming pass for agent %s (session %s)",
        agent.config.agent_name, session_id,
    )
    await agent.handle(
        message="",
        session_id=session_id,
        system_task_prompt=skill_content,
    )


async def periodic_dreaming(agents: list[Agent], interval_sec: int):
    """Periodically run the dreaming skill to keep each agent's memory tidy.

    One loop per container, visiting each agent in turn. Sleep-first so a
    container restart doesn't trigger a dreaming pass.
    """
    while True:
        await asyncio.sleep(interval_sec)
        for agent in agents:
            try:
                await _dreaming_pass(agent)
            except Exception as e:
                logger.exception(
                    "Dreaming task failed for agent %s: %s",
                    agent.config.agent_name, e,
                )
