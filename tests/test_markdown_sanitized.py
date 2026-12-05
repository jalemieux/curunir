"""Agent text and memory files are untrusted: every page that turns Markdown
into HTML must sanitize it before it reaches innerHTML (#671).

A static guard, since the front end has no browser test: a bare
``marked.parse(...)`` fails here, and each page must load DOMPurify and marked
with an integrity hash.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PAGES = ["portal/static/index.html", "portal/static/mobile.html", "portal/static/next.html", "src/local_ui/static/index.html"]
SCRIPTS = PAGES + ["portal/static/chat/chat.js"]


@pytest.mark.parametrize("path", SCRIPTS)
def test_every_markdown_render_is_sanitized(path):
    text = (ROOT / path).read_text()
    for m in re.finditer(r"marked\.parse\(", text):
        assert re.search(r"DOMPurify\.sanitize\((window\.)?$", text[: m.start()]), f"{path}: unsanitized marked.parse near offset {m.start()}"


@pytest.mark.parametrize("path", PAGES)
def test_libraries_load_with_integrity_hashes(path):
    text = (ROOT / path).read_text()
    for lib in ("marked", "dompurify", "highlight"):
        tag = re.search(rf'<script[^>]*{lib}[^>]*>', text)
        assert tag, f"{path}: no {lib} script"
        assert "integrity=" in tag.group(0) and "crossorigin" in tag.group(0), f"{path}: {lib} has no SRI"
