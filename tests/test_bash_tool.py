import pytest
from src.tools.bash_tool import exec_bash


class TestExecBash:
    def test_simple_command(self, agent_config):
        result = exec_bash({"command": "echo hello"}, agent_config)
        assert "hello" in result

    def test_captures_stderr(self, agent_config):
        result = exec_bash({"command": "echo err >&2"}, agent_config)
        assert "err" in result

    def test_timeout(self, agent_config):
        result = exec_bash({"command": "sleep 10", "timeout": 1}, agent_config)
        assert "timeout" in result.lower() or "timed out" in result.lower()

    def test_nonzero_exit(self, agent_config):
        # A command that fails with no output must surface a marker rather than
        # the bare "" that is indistinguishable from a successful no-output run.
        result = exec_bash({"command": "exit 7"}, agent_config)
        assert isinstance(result, str)
        assert "status 7" in result

    def test_silent_failure_surfaces_marker(self, agent_config):
        # Reproduces #413: a verification CLI that can't be found, with stderr
        # discarded, used to return "" and "pass" the gate silently. It must
        # now return a non-empty failure marker.
        result = exec_bash(
            {"command": "python skills/does-not-exist.py 2>/dev/null"},
            agent_config,
        )
        assert result != ""
        assert "no output" in result.lower()
        assert "status" in result.lower()

    def test_nonzero_exit_with_output_unchanged(self, agent_config):
        # A non-zero exit that DOES produce output (e.g. grep-style usage) must
        # surface that output unchanged — no marker, no regression.
        result = exec_bash(
            {"command": "echo found; exit 1"},
            agent_config,
        )
        assert "found" in result
        assert "no output" not in result.lower()

    def test_runs_from_repo_root(self, agent_config, tmp_path, monkeypatch):
        # The subprocess cwd is pinned to config.repo_root, so a repo-relative
        # command succeeds regardless of where the test process is running.
        monkeypatch.chdir(tmp_path)
        result = exec_bash({"command": "ls skills"}, agent_config)
        assert "no output" not in result.lower()
        assert "fact-checker" in result

    def test_repo_root_pwd(self, agent_config, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = exec_bash({"command": "pwd"}, agent_config)
        assert str(agent_config.repo_root) in result


class TestScriptEnv:
    """The bash tool exports the agent's dirs so skill scripts default to them."""

    def test_exports_context_and_shared_dirs(self, tmp_path):
        from src.config import AgentConfig

        ctx = tmp_path / "agents" / "fin"
        cfg = AgentConfig.for_agent("fin", ctx, tmp_path)
        out = exec_bash({"command": 'echo "$CURUNIR_CONTEXT_DIR|$CURUNIR_SHARED_DIR"'}, cfg)
        assert out.strip() == f"{ctx.resolve()}|{tmp_path.resolve()}"

    def test_legacy_config_exports_repo_context_dir(self, agent_config):
        from src.config import AgentConfig

        cfg = AgentConfig()  # legacy layout: both are ./context under repo_root
        out = exec_bash({"command": 'echo "$CURUNIR_CONTEXT_DIR|$CURUNIR_SHARED_DIR"'}, cfg)
        expected = str((cfg.repo_root / "context").resolve())
        assert out.strip() == f"{expected}|{expected}"

    def test_process_env_is_not_inherited(self, agent_config, monkeypatch):
        monkeypatch.setenv("CURUNIR_TEST_MARKER", "present")
        out = exec_bash({"command": "echo [$CURUNIR_TEST_MARKER]"}, agent_config)
        assert out.strip() == "[]"

    def test_the_shell_sees_none_of_the_secrets_of_a_plain_persona(self, agent_config, monkeypatch):
        secrets = ["CURUNIR_PORTAL_TOKEN", "CURUNIR_WS_TOKEN", "PEER_TOKEN_FINANCE", "ANTHROPIC_API_KEY",
                   "OPENROUTER_API_KEY", "FASTMAIL_PASSWORD", "FASTMAIL_USER", "BRAVE_API_KEY", "OPENAI_API_KEY"]
        for name in secrets:
            monkeypatch.setenv(name, "s3cret")
        out = exec_bash({"command": "env"}, agent_config)
        assert "s3cret" not in out
        assert "PATH=" in out

    def test_variables_that_change_what_a_shell_runs_are_not_passed(self, agent_config, monkeypatch):
        names = ["LD_PRELOAD", "LD_LIBRARY_PATH", "BASH_ENV", "ENV", "PYTHONPATH", "PYTHONSTARTUP", "GH_TOKEN",
                 "WEBCAM_DEVICE"]  # (a plain persona lists none of them)
        for name in names:
            monkeypatch.setenv(name, "s3cret")
        assert "s3cret" not in exec_bash({"command": "env"}, agent_config)

    def test_a_declared_key_is_passed_by_name(self, agent_config, monkeypatch):
        monkeypatch.setenv("BRAVE_API_KEY", "brave-value")
        monkeypatch.setenv("XAI_API_KEY", "xai-value")
        agent_config.env_keys = ["BRAVE_API_KEY"]
        out = exec_bash({"command": "echo $BRAVE_API_KEY $XAI_API_KEY"}, agent_config)
        assert out.strip() == "brave-value"

    def test_llm_api_key_passes_the_provider_key_of_the_model(self, agent_config, monkeypatch):
        monkeypatch.setenv("OPENROUTER_API_KEY", "or-value")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "an-value")
        monkeypatch.setenv("MODEL", "openrouter/some-model")
        agent_config.env_keys = ["LLM_API_KEY"]
        out = exec_bash({"command": "echo $OPENROUTER_API_KEY $ANTHROPIC_API_KEY $MODEL"}, agent_config)
        assert out.split() == ["or-value", "openrouter/some-model"]

    @pytest.mark.parametrize("model,key", [
        ("openrouter/x/y", "OPENROUTER_API_KEY"), ("anthropic/claude-3", "ANTHROPIC_API_KEY"),
        ("gpt-4o-mini", "OPENAI_API_KEY"), ("not-a-model", None), (None, None),
    ])
    def test_provider_key_follows_litellm(self, model, key):
        from src.tools.bash_tool import _provider_key
        assert _provider_key(model) == key

    def test_proxy_variables_are_not_passed(self, agent_config, monkeypatch):
        monkeypatch.setenv("HTTPS_PROXY", "http://user:pw@proxy:3128")
        assert "pw@" not in exec_bash({"command": "env"}, agent_config)

    def test_the_personas_keys_reach_the_config(self, tmp_path):
        from src.container import build_agent_config, synthesize_container
        cfg = build_agent_config(synthesize_container("default").default_agent, tmp_path)
        for name in ("BRAVE_API_KEY", "XAI_API_KEY", "GEMINI_API_KEY", "FRED_API_KEY", "WEBCAM_DEVICE", "WEBCAM_RESOLUTION"):
            assert name in cfg.env_keys
        assert "CURUNIR_PORTAL_TOKEN" not in cfg.env_keys and "GH_TOKEN" not in cfg.env_keys
