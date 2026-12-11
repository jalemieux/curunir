"""One OS user for each agent's shell (#748)."""
import logging
import os
import stat
from pathlib import Path
from unittest.mock import patch

import pytest

from src import isolation
from src.config import AgentConfig, RunAs
from src.tools import bash_tool, fs_tools


def _configs(root: Path, names=("everyday", "finance")) -> dict[str, AgentConfig]:
    out = {}
    for i, n in enumerate(names):
        ctx = root if i == 0 else root / "agents" / n
        ctx.mkdir(parents=True, exist_ok=True)
        out[n] = AgentConfig.for_agent(n, ctx, root, is_default=i == 0, repo_root=root)
    return out


class Fs:
    """Records chown and chmod instead of doing them (the tests do not run as root)."""

    def __init__(self):
        self.owner: dict[str, tuple[int, int]] = {}
        self.mode: dict[str, int] = {}

    def install(self, monkeypatch):
        monkeypatch.setattr(isolation, "can_isolate", lambda: True)
        monkeypatch.setattr(os, "lchown", lambda p, u, g: self.owner.__setitem__(str(p), (u, g)))
        monkeypatch.setattr(os, "chmod", lambda p, m: self.mode.__setitem__(str(p), stat.S_IMODE(m)))
        real = os.lstat

        def lstat(p):
            st = real(p)
            uid, gid = self.owner.get(str(p), (st.st_uid, st.st_gid))
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, uid, gid, st.st_size,
                                   st.st_atime, st.st_mtime, st.st_ctime))
        monkeypatch.setattr(os, "lstat", lstat)
        return self


def test_a_shell_command_runs_as_the_agents_user_and_group(tmp_path):
    cfg = AgentConfig(repo_root=tmp_path, run_as=RunAs(uid=20001, gid=19999, groups=(19999,), home=str(tmp_path / ".home")))
    with patch.object(bash_tool.subprocess, "run") as run:
        run.return_value.stdout, run.return_value.stderr, run.return_value.returncode = "ok", "", 0
        assert bash_tool.exec_bash({"command": "id"}, cfg) == "ok"
    kw = run.call_args.kwargs
    assert (kw["user"], kw["group"], kw["extra_groups"]) == (20001, 19999, [19999])
    assert kw["env"]["HOME"] == str(tmp_path / ".home")
    assert kw["env"]["CURUNIR_CONTEXT_DIR"] and kw["env"]["CURUNIR_SHARED_DIR"]  # kept as before


def test_a_single_agent_runs_commands_as_before(tmp_path):
    cfg = AgentConfig(repo_root=tmp_path)
    with patch.object(bash_tool.subprocess, "run") as run:
        run.return_value.stdout, run.return_value.stderr, run.return_value.returncode = "ok", "", 0
        bash_tool.exec_bash({"command": "id"}, cfg)
    assert not {"user", "group", "extra_groups"} & set(run.call_args.kwargs)
    assert run.call_args.kwargs["env"]["HOME"] == os.environ.get("HOME", run.call_args.kwargs["env"].get("HOME"))


def test_grep_runs_as_the_agents_user_too(tmp_path):
    cfg = AgentConfig(repo_root=tmp_path, run_as=RunAs(uid=20002, gid=19999, groups=(19999,)))
    with patch.object(fs_tools, "_find_rg", return_value="/usr/bin/rg"), patch.object(fs_tools.subprocess, "run") as run:
        run.return_value.stdout = "hit"
        assert fs_tools.exec_grep({"pattern": "a", "path": "."}, cfg) == "hit"
    assert run.call_args.kwargs["user"] == 20002 and run.call_args.kwargs["group"] == 19999


def test_several_agents_as_root_get_their_own_users_and_private_dirs(tmp_path, monkeypatch):
    fs = Fs().install(monkeypatch)
    cfgs = _configs(tmp_path, ("everyday", "finance", "medical"))
    (tmp_path / "memory").mkdir()
    (tmp_path / "conversations").mkdir()
    assert isolation.apply(cfgs, tmp_path) is True
    uids = [c.run_as.uid for c in cfgs.values()]
    assert uids == [20000, 20001, 20002] and all(c.run_as.gid == isolation.SHARED_GID for c in cfgs.values())
    for name in ("finance", "medical"):  # a whole private dir each, mode 0700
        d = str((tmp_path / "agents" / name).resolve())
        assert fs.owner[d][0] == cfgs[name].run_as.uid and fs.mode[d] == 0o700
    # the legacy agent keeps the root: only its own folders are private, the root stays shared
    assert fs.owner[str((tmp_path / "memory").resolve())][0] == 20000
    assert fs.mode[str((tmp_path / "memory").resolve())] == 0o700
    assert str(tmp_path.resolve()) not in fs.owner and fs.mode[str(tmp_path.resolve())] & 0o755 == 0o755  # owner kept, enterable
    assert fs.mode[str((tmp_path / "workspace").resolve())] == 0o2770  # shared and group-writable
    assert fs.mode[str((tmp_path / "uploads").resolve())] == 0o2770


def test_one_agent_changes_nothing(tmp_path, monkeypatch):
    fs = Fs().install(monkeypatch)
    cfgs = _configs(tmp_path, ("only",))
    assert isolation.apply(cfgs, tmp_path) is False
    assert cfgs["only"].run_as is None and not fs.owner and not fs.mode


def test_several_agents_not_root_warns_and_changes_nothing(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(isolation, "can_isolate", lambda: False)
    cfgs = _configs(tmp_path)
    with caplog.at_level(logging.WARNING, logger="src.isolation"):
        assert isolation.apply(cfgs, tmp_path) is False
    assert "Isolation is OFF" in caplog.text and "not running as root" in caplog.text
    assert all(c.run_as is None for c in cfgs.values())


def test_a_chown_that_fails_switches_nothing_on_and_says_so(tmp_path, monkeypatch, caplog):
    Fs().install(monkeypatch)
    def boom(p, u, g):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(os, "lchown", boom)
    cfgs = _configs(tmp_path)
    with caplog.at_level(logging.ERROR, logger="src.isolation"):
        assert isolation.apply(cfgs, tmp_path) is False
    assert "Isolation is OFF" in caplog.text and "bind-mounted" in caplog.text
    assert all(c.run_as is None for c in cfgs.values())  # never half on


@pytest.mark.skipif(not (hasattr(os, "geteuid") and os.geteuid() == 0), reason="needs root to switch users")
def test_one_agents_shell_cannot_read_a_siblings_file(tmp_path):
    """Root-only: the real thing. Skipped in a normal run."""
    tmp_path.chmod(0o755)
    cfgs = _configs(tmp_path)
    (tmp_path / "agents" / "finance" / "secret.txt").write_text("positions")
    (tmp_path / "memory").mkdir()
    (tmp_path / "memory" / "mine.txt").write_text("mine")
    assert isolation.apply(cfgs, tmp_path)
    a, b = cfgs["everyday"], cfgs["finance"]
    assert "Permission denied" in bash_tool.exec_bash({"command": f"cat {tmp_path}/agents/finance/secret.txt"}, a)
    assert "positions" not in bash_tool.exec_bash({"command": f"grep -r positions {tmp_path}/agents"}, a)
    assert bash_tool.exec_bash({"command": f"cat {tmp_path}/agents/finance/secret.txt"}, b).strip() == "positions"
    assert "mine" not in bash_tool.exec_bash({"command": f"cat {tmp_path}/memory/mine.txt"}, b)
    assert bash_tool.exec_bash({"command": "touch " + str(tmp_path / "workspace" / "x") + " && echo ok"}, a).strip() == "ok"


def test_a_symlink_where_a_private_folder_should_be_switches_nothing_on(tmp_path, monkeypatch, caplog):
    Fs().install(monkeypatch)
    cfgs = _configs(tmp_path)
    outside = tmp_path.parent / "elsewhere"
    outside.mkdir(exist_ok=True)
    (tmp_path / "memory").symlink_to(outside)  # the legacy agent's memory folder, pointing out
    with caplog.at_level(logging.ERROR, logger="src.isolation"):
        assert isolation.apply(cfgs, tmp_path) is False
    assert "symlink" in caplog.text and all(c.run_as is None for c in cfgs.values())


def test_the_private_names_are_the_one_list_in_config():
    from src.config import PRIVATE_NAMES
    assert isolation.PRIVATE_NAMES is PRIVATE_NAMES


# --- the pairing token: root only, and an agent's shell cannot use the port without it (#766) ---------------

_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0
_CLIENT = """
import asyncio, json, sys, websockets
async def main():
    async with websockets.connect("ws://127.0.0.1:%d") as ws:
        await ws.send(json.dumps({"type": "hello"}))      # no token
        try:
            print("RECEIVED", await asyncio.wait_for(ws.recv(), 3))
        except websockets.exceptions.ConnectionClosed as e:
            print("CLOSED", e.rcvd.code if e.rcvd else None)
asyncio.run(main())
"""


@pytest.mark.skipif(not _ROOT, reason="needs root to switch users")
async def test_an_agents_shell_cannot_read_the_token_nor_open_the_websocket_without_it(tmp_path):
    """Root-only: the pairing token is mode 0600 and root's; a shell as an agent user is turned away."""
    import asyncio
    import socket
    import sys

    from run import _ensure_ws_token
    from src.channels.ws import WebSocketChannel

    tmp_path.chmod(0o755)
    cfgs = _configs(tmp_path)
    token_path = tmp_path / ".ws-token"
    token = _ensure_ws_token(token_path)
    assert stat.S_IMODE(token_path.stat().st_mode) == 0o600 and token_path.stat().st_uid == 0
    assert isolation.apply(cfgs, tmp_path)
    assert stat.S_IMODE(token_path.stat().st_mode) == 0o600 and token_path.stat().st_uid == 0   # still root's
    for cfg in cfgs.values():        # the default agent's folder is the root, which holds the token
        out = await asyncio.to_thread(bash_tool.exec_bash, {"command": f"cat {token_path}"}, cfg)
        assert "Permission denied" in out and token not in out

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    channel = WebSocketChannel(asyncio.Queue(), host="127.0.0.1", port=port, pairing_token=token)
    server = asyncio.create_task(channel.start())
    try:
        await asyncio.sleep(0.5)
        agent = cfgs["finance"]
        probe = await asyncio.to_thread(
            bash_tool.exec_bash, {"command": f"{sys.executable} -c 'import websockets; print(1)'"}, agent)
        if probe.strip() != "1":
            pytest.skip(f"the agent user cannot run this Python ({probe.strip()[:80]})")
        out = await asyncio.to_thread(
            bash_tool.exec_bash, {"command": f"{sys.executable} -c '{_CLIENT % port}'"}, agent)
        assert "CLOSED 1008" in out and "RECEIVED" not in out
    finally:
        server.cancel()


def test_an_old_token_file_with_mode_0644_still_starts_and_becomes_0600(tmp_path):
    from run import _ensure_ws_token
    path = tmp_path / ".ws-token"
    path.write_text("old-token\n")
    path.chmod(0o644)
    assert _ensure_ws_token(path) == "old-token"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
