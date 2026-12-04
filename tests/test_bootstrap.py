"""Tests for src/bootstrap.py — context directory bootstrapping."""

import pytest
from pathlib import Path
from onboarding.bootstrap import bootstrap_context


@pytest.fixture
def setup_dirs(tmp_path, monkeypatch):
    """Create a temporary context.default/ and context/ dir pair."""
    default_dir = tmp_path / "context.default"
    context_dir = tmp_path / "context"
    monkeypatch.setattr("onboarding.bootstrap.DEFAULT_DIR", default_dir)
    return default_dir, context_dir


def test_copies_missing_files(setup_dirs):
    default_dir, context_dir = setup_dirs
    default_dir.mkdir()
    (default_dir / "identity.md").write_text("hello")
    (default_dir / "schedules.json").write_text("[]")

    bootstrap_context(context_dir)

    assert (context_dir / "identity.md").read_text() == "hello"
    assert (context_dir / "schedules.json").read_text() == "[]"


def test_does_not_overwrite_existing(setup_dirs):
    default_dir, context_dir = setup_dirs
    default_dir.mkdir()
    (default_dir / "identity.md").write_text("default")

    context_dir.mkdir()
    (context_dir / "identity.md").write_text("customized")

    bootstrap_context(context_dir)

    assert (context_dir / "identity.md").read_text() == "customized"


def test_copies_nested_directories(setup_dirs):
    default_dir, context_dir = setup_dirs
    default_dir.mkdir()
    (default_dir / "memory").mkdir()
    (default_dir / "memory" / "README.md").write_text("# Memory")

    bootstrap_context(context_dir)

    assert (context_dir / "memory" / "README.md").read_text() == "# Memory"


def test_no_default_dir_is_noop(setup_dirs):
    _, context_dir = setup_dirs
    # default_dir not created
    bootstrap_context(context_dir)
    assert not context_dir.exists()


def test_creates_context_dir_if_missing(setup_dirs):
    default_dir, context_dir = setup_dirs
    default_dir.mkdir()
    (default_dir / "identity.md").write_text("hello")

    assert not context_dir.exists()
    bootstrap_context(context_dir)
    assert context_dir.is_dir()
    assert (context_dir / "identity.md").exists()




OLD_README = """# Memory System

Intro.

## Where to look first

Always read these in order:

1. `profile.md`
2. `recipes.md`

A single read is **not** enough.

## Taxonomy

| File | Purpose |
|---|---|
| `recipes.md` | Owner recipes |

## Workflow

1. Orient.

## Best Practice

Register files.

## Routing for the extractor

Route facts.
"""


def _old_readme(context_dir, text=OLD_README):
    memory = context_dir / "memory"
    memory.mkdir(parents=True)
    (memory / "README.md").write_text(text)
    return memory


def test_old_memory_readme_loses_rules_keeps_owner_lists(setup_dirs):
    default_dir, context_dir = setup_dirs
    default_dir.mkdir()
    memory = _old_readme(context_dir)

    bootstrap_context(context_dir)

    new = (memory / "README.md").read_text()
    assert "2. `recipes.md`" in new  # entry the agent added to the list
    assert "| `recipes.md` | Owner recipes |" in new  # row the agent added
    for gone in ("## Workflow", "## Best Practice", "## Routing", "not** enough"):
        assert gone not in new
    assert (memory / "README.md.legacy").read_text() == OLD_README


def test_memory_readme_cleanup_runs_once(setup_dirs):
    default_dir, context_dir = setup_dirs
    default_dir.mkdir()
    memory = _old_readme(context_dir)

    bootstrap_context(context_dir)
    first = (memory / "README.md").read_text()
    bootstrap_context(context_dir)

    assert (memory / "README.md").read_text() == first


def test_memory_readme_untouched_when_legacy_exists(setup_dirs):
    default_dir, context_dir = setup_dirs
    default_dir.mkdir()
    memory = _old_readme(context_dir)
    (memory / "README.md.legacy").write_text("earlier copy")

    bootstrap_context(context_dir)

    assert (memory / "README.md").read_text() == OLD_README
    assert (memory / "README.md.legacy").read_text() == "earlier copy"


def test_memory_readme_symlink_is_not_followed(setup_dirs, tmp_path):
    default_dir, context_dir = setup_dirs
    default_dir.mkdir()
    target = tmp_path / "elsewhere.md"
    target.write_text(OLD_README)
    memory = context_dir / "memory"
    memory.mkdir(parents=True)
    (memory / "README.md").symlink_to(target)

    bootstrap_context(context_dir)

    assert target.read_text() == OLD_README
    assert not (memory / "README.md.legacy").exists()


def test_memory_readme_trim_resumes_after_a_crash_before_the_replace(setup_dirs):
    default_dir, context_dir = setup_dirs
    default_dir.mkdir()
    memory = _old_readme(context_dir)
    (memory / "README.md.legacy").write_text(OLD_README)  # the dead run's copy

    bootstrap_context(context_dir)

    assert "## Workflow" not in (memory / "README.md").read_text()
    assert (memory / "README.md.legacy").read_text() == OLD_README
