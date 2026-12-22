"""Settings the owner changes while the server runs, kept in `<context>/settings.json`.

Today one: the reasoning level. `apply_saved` runs at boot and wins over the environment, so a
choice made in the console survives a restart. `set_reasoning` takes effect on the next message.
"""

import json
import logging
import os
import tempfile
from pathlib import Path

from src.config import AgentConfig
from src.llm import reasoning_kwargs

log = logging.getLogger(__name__)

REASONING_LEVELS = ("low", "medium", "high")


def _path(config: AgentConfig) -> Path:
    return Path(config.context_dir) / "settings.json"


def apply_saved(config: AgentConfig) -> None:
    """Load the saved settings onto the config. A missing or unreadable file changes nothing."""
    config.reasoning_default = config.reasoning_effort
    try:
        saved = json.loads(_path(config).read_text())
    except (OSError, ValueError):
        return
    if isinstance(saved, dict) and "reasoning_effort" in saved:
        level = saved["reasoning_effort"]
        if level is None or level in REASONING_LEVELS:   # null is a saved "off"
            if level != config.reasoning_effort:
                log.info("reasoning level %s from %s overrides the environment's %s",
                         level, _path(config).name, config.reasoning_effort)
            config.reasoning_effort = level


def set_reasoning(config: AgentConfig, level: str | None) -> None:
    """Set the reasoning level (low, medium, high, or None for off) and save it. ValueError if invalid."""
    if level is not None and level not in REASONING_LEVELS:
        raise ValueError(f"reasoning_effort must be one of {', '.join(REASONING_LEVELS)} or null")
    path = _path(config)
    # A new, exclusively created name in the folder: the agent owns the folder, so a
    # fixed temporary name could be a link planted for this process to write through.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps({"reasoning_effort": level}))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    config.reasoning_effort = level


def settings_body(config: AgentConfig) -> dict:
    """The setting as a client sees it; one builder for the console and the portal."""
    return {
        "level": config.reasoning_effort,            # low, medium, high, or null for off
        "levels": list(REASONING_LEVELS),
        "supported": bool(reasoning_kwargs(config.model, "low")),
        "model": config.model,
        "default": config.reasoning_default,         # the level the server started with
    }
