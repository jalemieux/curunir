"""Runtime settings: the reasoning level, saved in <context>/settings.json."""
import pytest

from src import runtime_settings as rs


def test_set_saves_applies_and_reloads(agent_config):
    rs.set_reasoning(agent_config, "high")
    assert agent_config.reasoning_effort == "high"
    agent_config.reasoning_effort = None
    rs.apply_saved(agent_config)
    assert agent_config.reasoning_effort == "high"


def test_none_turns_it_off_and_the_off_state_is_saved(agent_config):
    rs.set_reasoning(agent_config, "low")
    rs.set_reasoning(agent_config, None)
    agent_config.reasoning_effort = "low"          # as if the environment set it
    rs.apply_saved(agent_config)
    assert agent_config.reasoning_effort is None   # a saved off beats the environment too


@pytest.mark.parametrize("bad", ["extreme", "", 3, "LOW"])
def test_an_invalid_level_is_refused_and_changes_nothing(agent_config, bad):
    rs.set_reasoning(agent_config, "low")
    with pytest.raises(ValueError):
        rs.set_reasoning(agent_config, bad)
    assert agent_config.reasoning_effort == "low"


def test_a_missing_or_broken_file_changes_nothing(agent_config):
    agent_config.reasoning_effort = "medium"
    rs.apply_saved(agent_config)
    (agent_config.context_dir / "settings.json").write_text("not json")
    rs.apply_saved(agent_config)
    (agent_config.context_dir / "settings.json").write_text('{"reasoning_effort": "extreme"}')
    rs.apply_saved(agent_config)
    assert agent_config.reasoning_effort == "medium"


def test_the_starting_level_is_remembered_as_the_default(agent_config):
    agent_config.reasoning_effort = "low"            # as set from REASONING_EFFORT
    rs.set_reasoning(agent_config, "high")
    agent_config.reasoning_effort = "low"
    rs.apply_saved(agent_config)
    assert agent_config.reasoning_default == "low" and agent_config.reasoning_effort == "high"


def test_a_saved_level_that_overrides_the_environment_is_logged(agent_config, caplog):
    import logging
    rs.set_reasoning(agent_config, "high")
    agent_config.reasoning_effort = "low"
    with caplog.at_level(logging.INFO, logger="src.runtime_settings"):
        rs.apply_saved(agent_config)
    assert "overrides the environment" in caplog.text


def test_set_reasoning_writes_a_fresh_exclusive_temp_file_not_a_fixed_name(agent_config, monkeypatch):
    """The agent owns the folder: a fixed `settings.json.tmp` could be a planted link written through
    between the unlink and the open. The temp file must be a new, unpredictable name."""
    import json, os
    from pathlib import Path
    folder = Path(agent_config.context_dir)
    victim = folder / "victim.txt"
    victim.write_text("keep me")
    (folder / "settings.json.tmp").symlink_to(victim)
    used = []
    real_replace = os.replace
    monkeypatch.setattr(os, "replace", lambda src, dst: (used.append(Path(src).name), real_replace(src, dst))[1])
    rs.set_reasoning(agent_config, "high")
    assert used and used[0] != "settings.json.tmp"
    assert victim.read_text() == "keep me"
    assert json.loads((folder / "settings.json").read_text()) == {"reasoning_effort": "high"}
