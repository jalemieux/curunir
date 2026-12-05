"""Every persona tells the model to ask in the last part of the reply, not before a tool step."""
from pathlib import Path

import pytest

RULE = "Anything you need from them goes in the last part of the reply"
ROOT = Path(__file__).resolve().parents[1] / "personas"


@pytest.mark.parametrize("persona", sorted(p.name for p in ROOT.iterdir() if (p / "prompts").is_dir()))
def test_the_ask_rule_is_in_the_persona_prompts(persona):
    text = "\n".join(f.read_text() for f in sorted((ROOT / persona / "prompts").glob("*.md")))
    assert RULE in text and "## Where you ask" in text
