# src/tools/delegate.py
import asyncio
import base64
import logging
import mimetypes
from uuid import uuid4

from src.agent.agent import Agent
from src.config import AgentConfig
from src.llm import classify_provider_error

logger = logging.getLogger(__name__)

# Tools available to sub-agents (everything except delegate — no recursive spawning)
_SUB_AGENT_TOOLS = ["glob", "grep", "read", "edit", "write", "bash", "load_skill", "web_fetch"]

# Sub-agent timeout in seconds
_TIMEOUT = 1200

# web_research sub-agents only read: no write/edit, no recursion
_RESEARCH_TOOLS = ["glob", "grep", "read", "bash", "web_fetch"]


async def exec_delegate(args: dict, config: AgentConfig, on_tool_call=None) -> str:
    """Spawn a sub-agent with a clean context window and return its response."""
    task = args.get("task", "")
    if not task:
        return "Error: 'task' is required"
    context = args.get("context", "")
    if context:
        task = f"Context from the calling agent:\n{context}\n\nTask:\n{task}"
    return await _run_sub_agent(task, args, config, _SUB_AGENT_TOOLS, on_tool_call)


async def exec_web_research(args: dict, config: AgentConfig, on_tool_call=None) -> str:
    """Fetch URLs in a sub-agent and return a concise answer, not the raw pages."""
    question = args.get("question", "")
    urls = args.get("urls", [])
    if isinstance(urls, str):
        urls = [urls]
    if not question or not urls:
        return "Error: 'question' and 'urls' are required"
    task = (
        f"Fetch each of these URLs with web_fetch:\n{chr(10).join(urls)}\n\n"
        f"Then answer this question: {question}\n\n"
        "Reply with a short answer (under 300 words), then a list of key facts, "
        "then the source URLs used. Do not paste raw page content."
    )
    return await _run_sub_agent(task, args, config, _RESEARCH_TOOLS, on_tool_call)


async def _run_sub_agent(task: str, args: dict, config: AgentConfig, tools: list[str], on_tool_call) -> str:

    image_paths = args.get("image_paths", [])
    # Guard against LLM sending a string instead of a list
    if isinstance(image_paths, str):
        image_paths = [image_paths]

    # Build the sub-agent's input: text, or multimodal blocks if images
    if image_paths:
        logger.info("Delegate image_paths: %s", image_paths)
        content = _build_multimodal_content(task, image_paths)
    else:
        content = task

    sub_agent = Agent(config, tools=tools)
    session_id = str(uuid4())

    logger.info("Spawning sub-agent %s: %.80s", session_id[:8], task)
    try:
        result = await asyncio.wait_for(
            sub_agent.handle(content, session_id, on_tool_call=on_tool_call),
            timeout=_TIMEOUT,
        )
        logger.info("Sub-agent %s completed", session_id[:8])
        return result
    except asyncio.TimeoutError:
        logger.warning("Sub-agent %s timed out after %ds", session_id[:8], _TIMEOUT)
        return (
            f"Sub-agent hit the hard {_TIMEOUT}s time limit and was terminated. "
            "All of its in-progress work was discarded — no partial results are "
            "available. Do NOT re-delegate this task verbatim: it will time out "
            "again the same way. Instead, either (a) split it into smaller, "
            "narrower sub-tasks delegated separately, (b) reduce its scope "
            "(fewer sources, fewer sections), or (c) do the remaining work "
            "directly in this agent without delegating."
        )
    except Exception as e:
        logger.error("Sub-agent %s failed: %s", session_id[:8], e)
        classified = classify_provider_error(e)
        if classified is not None:
            _, user_message = classified
            return f"Sub-agent could not run: {user_message}"
        return f"Sub-agent error: {e}"


def _build_multimodal_content(task: str, image_paths: list[str]) -> list[dict]:
    """Build multimodal content blocks with base64-encoded images."""
    blocks: list[dict] = [{"type": "text", "text": task}]

    for path in image_paths:
        try:
            with open(path, "rb") as f:
                data = base64.b64encode(f.read()).decode("ascii")
            mime = mimetypes.guess_type(path)[0] or "image/png"
            blocks.append({
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{data}"},
            })
        except Exception as e:
            logger.warning("Failed to read image %s: %s", path, e)
            blocks.append({"type": "text", "text": f"(Could not read image: {path})"})

    return blocks
