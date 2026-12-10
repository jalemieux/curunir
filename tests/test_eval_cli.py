"""python -m eval: model parsing, the server's environment, and the per-model lifecycle."""
import os
import sys
import textwrap
from pathlib import Path

import pytest

import eval.__main__ as cli
from eval.suites import SUITES


def test_every_suite_names_a_persona_and_a_kind():
    assert {"default", "finance", "dialogue"} <= set(SUITES)
    for s in SUITES.values():
        assert s.kind in ("graded", "capture") and s.persona
        assert (s.prompts and s.prompts.is_file()) or s.module


def test_parse_models_reads_flags_and_file_lines():
    assert cli.parse_models(["a/b@baidu/fp8", "c/d:free", "  # comment", "", "e/f  prov # x"]) == [
        ("a/b", "baidu/fp8"), ("c/d:free", ""), ("e/f", "prov")]


def test_server_env_holds_the_model_and_a_private_root_without_touching_the_parent(tmp_path):
    base = {"MODEL": "judge-side", "EMAIL_ENABLED": "true", "KEEP": "1"}
    env = cli.server_env(SUITES["dialogue"], "m/x", "prov", tmp_path, 4321, base=base)
    assert env["MODEL"] == "m/x" and env["OPENROUTER_PROVIDER"] == "prov"
    assert env["CURUNIR_PERSONA"] == "companion" and env["CURUNIR_CONTEXT_ROOT"] == str(tmp_path)
    assert env["WS_PORT"] == "4321" and env["KEEP"] == "1"
    assert env["EMAIL_ENABLED"] == "false" and env["SCHEDULER_ENABLED"] == "false"
    base2 = {"CURUNIR_CONTAINER": "container.yaml", "WS_HOST": "0.0.0.0"}
    env2 = cli.server_env(SUITES["default"], "m/x", "", tmp_path, 1, base=base2)
    assert env2["CURUNIR_CONTAINER"] == "" and env2["WS_HOST"] == "127.0.0.1"
    assert base["MODEL"] == "judge-side"           # the caller's environment is unchanged


def test_free_port_is_usable():
    import socket
    port = cli.free_port()
    with socket.socket() as s:
        s.bind(("127.0.0.1", port))


STUB = textwrap.dedent("""
    import os, socket, time
    # Like the real server (run.py): the token is on disk before the port accepts, and it is
    # renamed into place, so a client that sees the port never sees a missing or empty file.
    root = os.environ["CURUNIR_CONTEXT_ROOT"]
    open(root + "/.ws-token.tmp", "w").write("t")
    os.replace(root + "/.ws-token.tmp", root + "/.ws-token")
    s = socket.socket(); s.bind(("127.0.0.1", int(os.environ["WS_PORT"]))); s.listen()
    time.sleep(60)
""")


def test_run_model_boots_runs_stops_and_cleans_up(tmp_path, monkeypatch):
    stub = tmp_path / "stub.py"
    stub.write_text(STUB)
    seen = {}

    def fake_run_suite(suite, port, extra):
        seen.update(port=port, extra=extra, root=os.environ["CURUNIR_CONTEXT_ROOT"],
                    token=Path(os.environ["CURUNIR_CONTEXT_ROOT"], ".ws-token").read_text(),
                    onboarded=Path(os.environ["CURUNIR_CONTEXT_ROOT"], "identity.md").is_file())
        return 0

    monkeypatch.setattr(cli, "SERVER_CMD", [sys.executable, str(stub)])
    monkeypatch.setattr(cli, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(cli, "run_suite", fake_run_suite)
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    monkeypatch.delenv("CURUNIR_CONTEXT_ROOT", raising=False)

    line = cli.run_model(SUITES["dialogue"], "m/x", "", ["--id", "G1"])

    assert line.startswith("RAN") and "m/x" in line
    assert seen["extra"] == ["--id", "G1"] and seen["token"] == "t"
    assert seen["onboarded"]                            # seeded from context.eval, so no onboarding turn
    assert not Path(seen["root"]).exists()              # the private root is removed
    assert "CURUNIR_CONTEXT_ROOT" not in os.environ     # and the client's setting restored


def test_run_model_reports_a_server_that_does_not_start(tmp_path, monkeypatch):
    dead = tmp_path / "dead.py"
    dead.write_text("raise SystemExit(1)")
    monkeypatch.setattr(cli, "SERVER_CMD", [sys.executable, str(dead)])
    monkeypatch.setattr(cli, "LOG_DIR", tmp_path / "logs")
    line = cli.run_model(SUITES["dialogue"], "m/x", "prov", [])
    assert line.startswith("SKIP") and "m/x [prov]" in line


def test_run_needs_a_model_and_a_known_suite(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "MODELS_FILE", tmp_path / "none.txt")
    assert cli.main(["run", "default"]) == 2 and "No models" in capsys.readouterr().out
    assert cli.main(["run", "nope"]) == 2


def test_run_passes_unknown_flags_to_the_suite(tmp_path, monkeypatch):
    got = []
    monkeypatch.setattr(cli, "run_model", lambda suite, m, p, extra: got.append((m, p, extra)) or f"RAN {m}")
    assert cli.main(["run", "default", "--model", "a@p", "--id", "G1", "--", "-v"]) == 0
    assert got == [("a", "p", ["--id", "G1", "-v"])]


def test_run_exits_nonzero_when_a_suite_reports_failures(monkeypatch):
    monkeypatch.setattr(cli, "run_model", lambda *a: "RAN   m  (exit 1)")
    assert cli.main(["run", "default", "--model", "m"]) == 1


def test_stop_does_not_signal_a_process_that_already_exited(monkeypatch):
    class Done:
        pid = 1
        def poll(self): return 0
        def wait(self, timeout=None): raise AssertionError("must not wait")
    monkeypatch.setattr(cli.os, "killpg", lambda *a: (_ for _ in ()).throw(AssertionError("signalled")))
    cli.stop(Done())


def test_run_logs_go_to_a_private_folder(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "run_model", lambda *a: seen.append(cli.LOG_DIR) or "RAN m (ok)")
    monkeypatch.setattr(cli, "LOG_DIR", cli.LOG_DIR)
    cli.main(["run", "default", "--model", "m"])
    assert seen and oct(seen[0].stat().st_mode & 0o777) == "0o700" and "curunir-eval-logs-" in seen[0].name
