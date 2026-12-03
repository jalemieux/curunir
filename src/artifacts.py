"""Which session made each generated file.

Files an agent produces land under ``<shared>/workspace/generated/``. This
module keeps ``generated/.artifacts.jsonl``, an append-only index of
``{relpath, session_id, tool_call_id, ts}`` lines, and owns its format.
Append-only so agents sharing a container cannot lose each other's lines; the
first line for a path wins. A file with no line has no known source.

Only two tools create files: ``write`` records its exact path, and ``bash``
records every unrecorded file that changed during the call (two sessions
running ``bash`` at the same moment can be misattributed).
"""
import json
import logging
import os
import time
from pathlib import Path

from src.config import AgentConfig
from src.tools.fs_tools import _resolve
from src.turn_context import current_turn

logger = logging.getLogger(__name__)

INDEX_NAME = ".artifacts.jsonl"
_SLACK_NS = 2_000_000_000  # coarse file-system timestamps


def generated_root(config: AgentConfig) -> Path:
    # Container-shared, not per-agent (shared_dir is context_dir in the legacy layout).
    return (Path(config.shared_dir) / "workspace" / "generated").resolve()


def load_index(config: AgentConfig) -> dict[str, dict]:
    """``relpath`` -> its first recorded line. Empty when there is no index."""
    index: dict[str, dict] = {}
    try:
        lines = (generated_root(config) / INDEX_NAME).read_text().splitlines()
    except OSError:
        return index
    for line in lines:
        try:
            entry = json.loads(line)
            index.setdefault(entry["relpath"], entry)
        except (ValueError, KeyError, TypeError):
            continue
    return index


def _append(root: Path, entries: list[dict]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    with open(root / INDEX_NAME, "a") as f:
        f.write("".join(json.dumps(e) + "\n" for e in entries))


def note_tool_call(
    config: AgentConfig, name: str, args: dict, session_id: str, tool_call_id: str, since_ns: int,
) -> None:
    """Record the files a finished ``write`` or ``bash`` call made. Never raises.

    ``since_ns`` is ``time.time_ns()`` taken before the call. A sub-agent
    (``delegate``, ``ask_agent``) runs inside the user's turn, so the turn's
    session wins over the sub-agent's own throwaway id.
    """
    if name not in ("write", "bash"):
        return
    try:
        root = generated_root(config)
        turn = current_turn.get()
        session = turn.session_id if turn else session_id
        known = load_index(config)
        if name == "write":
            paths = [_resolve(args["file_path"], config).resolve()]
        elif root.is_dir():
            paths = [Path(e.path) for e in _walk(root) if e.stat().st_mtime_ns >= since_ns - _SLACK_NS]
        else:
            return
        entries = []
        for path in paths:
            if not path.is_file() or root not in path.parents:
                continue
            rel = path.relative_to(root)
            if rel.parts[0].startswith(".") or "__pycache__" in rel.parts or rel.as_posix() in known:
                continue
            entries.append({"relpath": rel.as_posix(), "session_id": session,
                            "tool_call_id": tool_call_id, "ts": time.time()})
        if entries:
            _append(root, entries)
    except Exception as e:  # an index failure must never fail the tool call
        logger.warning("artifact index: %s", e)


def _walk(root: str | Path):
    with os.scandir(root) as it:
        for entry in it:
            if entry.name.startswith(".") or entry.name == "__pycache__":
                continue
            if entry.is_dir(follow_symlinks=False):
                yield from _walk(entry.path)
            elif entry.is_file(follow_symlinks=False):
                yield entry
