"""A portal page must drop a frame type it does not handle before it can reach
a reply renderer: otherwise a reasoning_delta frame (#670) overwrites the answer (#691).

A reasoning_delta frame has `content` and no `delta` flag, so renderAgentChunk
replaces the answer body with it. A static guard, since the front end has no
browser test: inside onServerMessage, the guard comes after the handled types
and before the first reply renderer.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _dispatch_body(text: str) -> str:
    """The text of onServerMessage, up to the next top-level function."""
    start = text.index("function onServerMessage(")
    end = re.search(r"\n(?:async )?function |\n// ===", text[start + 1:])
    return text[start: start + 1 + end.start()] if end else text[start:]


@pytest.mark.parametrize("path", ["portal/static/index.html", "portal/static/mobile.html"])
def test_unknown_frame_types_are_dropped_before_the_reply_renderer(path):
    body = _dispatch_body((ROOT / path).read_text())
    guard = re.search(r"if \(msg\.type\) return;", body)
    assert guard, f"{path}: onServerMessage has no guard for unknown frame types"
    assert body.index("conversations_snapshot") < guard.start()
    renders = [i for i in (body.find("renderAgentChunk(msg)"), body.find("renderScratchChunk(msg)")) if i != -1]
    assert renders and guard.start() < min(renders)
