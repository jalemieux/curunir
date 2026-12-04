"""A portal page must drop a frame type it does not handle before it can reach
renderAgentChunk: otherwise a reasoning_delta frame (#670) overwrites the answer (#691).

A static guard, since the front end has no browser test.
"""
from pathlib import Path

import re

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("path", ["portal/static/index.html", "portal/static/mobile.html"])
def test_unknown_frame_types_are_dropped_before_the_reply_renderer(path):
    text = (ROOT / path).read_text()
    guard = re.search(r"if \(msg\.type\) return;", text).start()
    # the guard comes after the handled types and before the first reply renderer call
    assert text.index("conversations_snapshot") < guard
    first_render = min(i for i in (text.find("renderAgentChunk(msg)"), text.find("renderScratchChunk(msg)")) if i != -1)
    assert guard < first_render
