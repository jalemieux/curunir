import asyncio

from src.config import AgentConfig
from src.tools.attach import exec_attach
from src.tools.bash_tool import exec_bash
from src.tools.fs_tools import exec_edit, exec_glob, exec_grep, exec_read, exec_write
from src.tools.crm_tool import exec_crm
from src.tools.portfolio_tool import exec_portfolio
from src.tools.skill_tool import exec_load_skill
from src.tools.schedule_tool import exec_schedule
from src.tools.web_fetch import exec_web_fetch

# Sync executors — wrapped in asyncio.to_thread at call time
_SYNC_EXECUTORS = {
    "glob": exec_glob,
    "grep": exec_grep,
    "read": exec_read,
    "edit": exec_edit,
    "write": exec_write,
    "bash": exec_bash,
    "load_skill": exec_load_skill,
    "web_fetch": exec_web_fetch,
    "attach": exec_attach,
    "schedule": exec_schedule,
    "portfolio": exec_portfolio,
    "crm": exec_crm,
}


def _get_native_async_executor(name: str):
    """Lazily import native async executors to avoid circular dependencies."""
    if name == "delegate":
        from src.tools.delegate import exec_delegate
        return exec_delegate
    if name == "to_audio":
        from src.tools.to_audio import exec_to_audio
        return exec_to_audio
    if name == "propose_shared_fact":
        from src.tools.shared_fact_tool import exec_propose_shared_fact
        return exec_propose_shared_fact
    if name == "send_email":
        from src.tools.send_email import exec_send_email
        return exec_send_email
    if name == "document_ingest":
        from src.tools.document_ingest_tool import exec_document_ingest
        return exec_document_ingest
    if name == "ask_agent":
        from src.tools.ask_agent import exec_ask_agent
        return exec_ask_agent
    if name == "handoff":
        from src.tools.handoff import exec_handoff
        return exec_handoff
    if name == "webcam":
        from src.tools.webcam_tool import exec_webcam
        return exec_webcam
    return None


# Async executors that need the mutable attachments list.
_ASYNC_EXECUTORS_WITH_ATTACHMENTS = {"to_audio"}

# Async executors that need the calling Agent (to reach its container).
_ASYNC_EXECUTORS_WITH_AGENT = {"ask_agent", "handoff", "document_ingest", "propose_shared_fact"}


def tool_key(name: str) -> str:
    """The one way a tool name is normalised: the dispatcher picks the executor by it,
    and the agent loop checks that the tool was offered by it."""
    return name.lower()


async def execute_tool_call(
    name: str, args: dict, config: AgentConfig,
    attachments: list[dict] | None = None,
    on_tool_call=None,
    agent=None,
) -> str:
    """Dispatch a tool call. Sync tools run in a thread, async tools are awaited directly.

    ``agent`` is the calling ``Agent`` (``ask_agent`` and ``handoff`` use it
    to reach ``agent.container``); it is optional so existing callers and
    tests need no change.
    """
    key = tool_key(name)

    # Check native async executors first (e.g. delegate)
    async_executor = _get_native_async_executor(key)
    if async_executor:
        if key in _ASYNC_EXECUTORS_WITH_ATTACHMENTS:
            return await async_executor(
                args, config, attachments=attachments, on_tool_call=on_tool_call,
            )
        if key in _ASYNC_EXECUTORS_WITH_AGENT:
            return await async_executor(
                args, config, agent=agent, on_tool_call=on_tool_call,
            )
        return await async_executor(args, config, on_tool_call=on_tool_call)

    # Sync executors run in a thread to avoid blocking the event loop
    sync_executor = _SYNC_EXECUTORS.get(key)
    if sync_executor:
        # Pass attachments list to tools that accept it (e.g. attach)
        if key == "attach":
            result = await asyncio.to_thread(sync_executor, args, config, attachments)
        else:
            result = await asyncio.to_thread(sync_executor, args, config)

        return result

    return f"Unknown tool: {name}"
