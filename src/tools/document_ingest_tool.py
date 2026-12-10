"""document_ingest: card a big document. The model call runs here, in the main
process, so the agent's shell never needs the provider key."""

from functools import partial

from src.config import AgentConfig
from src.document_ingest import DocumentIngestError, card_path, ingest_document
from src.tools.fs_tools import _resolve, _write_refusal, read_bytes_checked, write_text_checked


async def exec_document_ingest(args: dict, config: AgentConfig, agent=None, on_tool_call=None) -> str:
    """Write ``<path>.card.md`` next to the document and return the card."""
    shown = args.get("path")
    if not shown or not isinstance(shown, str):
        return "Error: 'path' is required"
    try:
        path = _resolve(shown, config)   # the fs gate: a sibling's private data is refused
        # Before the model call is paid for: with isolation on, the card must be writable here.
        refusal = _write_refusal(card_path(path), shown, config)
        if refusal:
            return refusal
        return await ingest_document(
            path, config,
            usage_store=getattr(agent, "usage_store", None),
            write=partial(_write, config=config),
            read=partial(_read, config=config),
            read_card=partial(_read_card, config=config),
        )
    except DocumentIngestError as exc:
        return f"Error: {exc}"
    except Exception as exc:  # noqa: BLE001 - a tool never raises to the loop
        return f"Error: {exc}"


def _write(path, text, config):
    write_text_checked(path, text, config)


def _read(path, config):
    return read_bytes_checked(path, config)


def _read_card(path, config):
    return read_bytes_checked(path, config, own_files=True)
