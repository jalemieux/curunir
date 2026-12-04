"""The portal chat page must ignore frames of a type it does not know (#691).

A reasoning_delta frame has `content` and no `delta` flag, so without the guard
it replaces the answer body. A static check, as there is no browser test: in
onServerMessage, the guard comes before the scratchpad route and before the
call that renders a reply chunk.
"""
from pathlib import Path

PAGE = Path(__file__).resolve().parent.parent / "portal/static/index.html"


def test_unknown_frame_types_are_ignored_before_any_chunk_is_rendered():
    text = PAGE.read_text()
    body = text[text.index("function onServerMessage("):]
    guard = body.index("if (msg.type) return;")
    assert guard < body.index("renderScratchChunk(msg)")
    assert guard < body.index("renderAgentChunk(msg)")
