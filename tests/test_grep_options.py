"""The grep tool never lets the model's text act as a ripgrep option (issue 775)."""
import os
import shutil
from unittest.mock import patch

import pytest

from src.config import AgentConfig
from src.tools import fs_tools
from src.tools.fs_tools import exec_grep

needs_rg = pytest.mark.skipif(not shutil.which("rg"), reason="ripgrep not installed")


@pytest.fixture
def cfg(tmp_path):
    (tmp_path / "f.txt").write_text("hello needle\n")
    return AgentConfig(repo_root=tmp_path)


@needs_rg
def test_a_pattern_that_looks_like_pre_does_not_run_a_program(cfg, tmp_path):
    marker = tmp_path / "ran"
    script = tmp_path / "pre.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\ncat\n")
    script.chmod(0o755)
    exec_grep({"pattern": f"--pre={script}", "path": "."}, cfg)
    exec_grep({"pattern": "--pre", "path": "."}, cfg)
    assert not marker.exists()


@needs_rg
def test_a_pattern_starting_with_a_dash_is_searched_for(cfg, tmp_path):
    (tmp_path / "f.txt").write_text("a --needle b\n")
    assert "--needle" in exec_grep({"pattern": "--needle", "path": "."}, cfg)


@needs_rg
def test_a_path_starting_with_a_dash_is_a_path(cfg, tmp_path):
    d = tmp_path / "-dir"
    d.mkdir()
    (d / "g.txt").write_text("needle in dash dir\n")
    assert "needle in dash dir" in exec_grep({"pattern": "needle", "path": "-dir"}, cfg)


@needs_rg
def test_a_glob_that_looks_like_an_option_stays_a_glob(cfg, tmp_path):
    marker = tmp_path / "ran"
    script = tmp_path / "pre.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\ncat\n")
    script.chmod(0o755)
    exec_grep({"pattern": "needle", "path": ".", "glob": f"--pre={script}"}, cfg)
    assert not marker.exists()


def test_the_call_has_a_clean_environment(cfg, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setenv("PORTAL_TOKEN", "tok")
    with patch.object(fs_tools.subprocess, "run") as run, \
         patch.object(fs_tools, "_find_rg", return_value="/usr/bin/rg"):
        run.return_value.stdout = ""
        exec_grep({"pattern": "x", "path": "."}, cfg)
    env = run.call_args.kwargs["env"]
    assert set(env) == {"PATH"}
    cmd = run.call_args.args[0]
    assert cmd[-4:] == ["-e", "x", "--", "."]


@needs_rg
def test_a_pre_program_would_see_no_keys(cfg, tmp_path, monkeypatch):
    """Even if a program did run, its environment holds no secrets (ripgrep given --pre by hand)."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    import subprocess
    script = tmp_path / "e.sh"
    script.write_text("#!/bin/sh\nenv\n")
    script.chmod(0o755)
    out = subprocess.run(["rg", f"--pre={script}", "-e", "OPENAI", "--", "."], cwd=tmp_path,
                         capture_output=True, text=True, env=fs_tools._rg_env()).stdout
    assert "sk-secret" not in out


@needs_rg
def test_context_must_be_a_number(cfg, tmp_path):
    marker = tmp_path / "ran"
    script = tmp_path / "pre.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\ncat\n")
    script.chmod(0o755)
    out = exec_grep({"pattern": "needle", "path": ".", "context": f"--pre={script}"}, cfg)
    assert out.startswith("Error") and not marker.exists()
    assert "needle" in exec_grep({"pattern": "needle", "path": ".", "context": 1}, cfg)
