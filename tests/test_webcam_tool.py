"""The webcam tool (src/tools/webcam_tool.py): capture and describe in the main process.

Capture is driven with a fake ffmpeg runner and description with a fake describer, so
no test touches a camera, ffmpeg or the network.
"""
import json
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from src.config import RunAs
from src.tools import webcam_tool as wt
from src.tools.dispatcher import execute_tool_call
from src.tools.schemas import ALL_TOOL_SCHEMAS, get_tool_schemas


def _ok_runner(cmd):
    Path(cmd[-1]).write_bytes(b"\xff\xd8jpeg")
    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")


class Describer:
    def __init__(self):
        self.calls = []

    async def __call__(self, model, path, mime, prompt, api_base=None, openrouter_provider=None):
        self.calls.append((model, path, mime, prompt, api_base))
        return "an empty chair"


@pytest.fixture
def cfg(tmp_path, agent_config, monkeypatch):
    agent_config.shared_dir = tmp_path / "shared"
    agent_config.vision_model = "gemini/flash"
    monkeypatch.setenv("WEBCAM_DEVICE", "http://cam/snap")
    monkeypatch.delenv("WEBCAM_RESOLUTION", raising=False)
    monkeypatch.setattr(wt.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    return agent_config


NOW = datetime(2026, 12, 10, 14, 15, 2)


async def test_capture_save_and_describe(tmp_path, cfg):
    d = Describer()
    out = json.loads(await wt.exec_webcam({"prompt": "anyone there?"}, cfg, runner=_ok_runner, describer=d, now=NOW))
    path = tmp_path / "shared" / "workspace" / "generated" / "webcam-2026-12-10_141502.jpg"
    assert out == {"path": str(path), "device": "http://cam/snap", "model": "gemini/flash", "description": "an empty chair"}
    assert path.read_bytes() == b"\xff\xd8jpeg"
    called = Path(d.calls[0][1])
    assert (d.calls[0][0], d.calls[0][2]) == ("gemini/flash", "image/jpeg") and d.calls[0][3] == "anyone there?"
    assert tmp_path / "shared" not in called.parents and called != path   # the private copy, not the saved name


async def test_describe_false_skips_the_model(tmp_path, cfg):
    d = Describer()
    out = json.loads(await wt.exec_webcam({"describe": False}, cfg, runner=_ok_runner, describer=d, now=NOW))
    assert "description" not in out and d.calls == []


async def test_the_model_cannot_choose_the_device(tmp_path, cfg):
    seen = []

    def runner(cmd):
        seen.append(cmd)
        return _ok_runner(cmd)
    await wt.exec_webcam({"device": "/etc/shadow", "resolution": "1x1", "out_dir": "/etc"}, cfg,
                         runner=runner, describer=Describer(), now=NOW)
    assert "/etc/shadow" not in seen[0] and "http://cam/snap" in seen[0]


async def test_ffmpeg_writes_in_a_private_folder_not_in_the_workspace(tmp_path, cfg):
    seen = []

    def runner(cmd):
        seen.append(Path(cmd[-1]))
        return _ok_runner(cmd)
    await wt.exec_webcam({}, cfg, runner=runner, describer=Describer(), now=NOW)
    assert tmp_path / "shared" not in seen[0].parents


@pytest.mark.parametrize("warmup,frames", [(3, "4"), (-5, "1"), (10_000, str(wt.MAX_WARMUP + 1))])
async def test_warmup_is_clamped(cfg, warmup, frames):
    seen = []

    def runner(cmd):
        seen.append(cmd)
        return _ok_runner(cmd)
    await wt.exec_webcam({"warmup": warmup}, cfg, runner=runner, describer=Describer(), now=NOW)
    assert seen[0][seen[0].index("-frames:v") + 1] == frames


async def test_missing_ffmpeg_and_device_are_clear_errors(cfg, monkeypatch):
    monkeypatch.setattr(wt.shutil, "which", lambda name: None)
    assert "ffmpeg not found" in json.loads(await wt.exec_webcam({}, cfg, runner=_ok_runner))["error"]
    monkeypatch.setattr(wt.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    monkeypatch.setenv("WEBCAM_DEVICE", "/dev/video-does-not-exist")
    assert "not found" in json.loads(await wt.exec_webcam({}, cfg, runner=_ok_runner))["error"]


async def test_ffmpeg_failure_and_timeout(cfg):
    def bad(cmd):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Permission denied")

    def slow(cmd):
        raise subprocess.TimeoutExpired(cmd, wt.CAPTURE_TIMEOUT)

    def empty(cmd):
        Path(cmd[-1]).write_bytes(b"")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    assert "Permission denied" in json.loads(await wt.exec_webcam({}, cfg, runner=bad))["error"]
    assert "timed out" in json.loads(await wt.exec_webcam({}, cfg, runner=slow))["error"]
    assert "failed to capture" in json.loads(await wt.exec_webcam({}, cfg, runner=empty))["error"]


async def test_no_vision_model_is_an_error_and_nothing_is_captured(cfg):
    cfg.vision_model = None
    cfg.main_model_supports_vision = False
    ran = []
    out = json.loads(await wt.exec_webcam({}, cfg, runner=lambda c: ran.append(c)))
    assert "no vision-capable model" in out["error"] and ran == []
    cfg.main_model_supports_vision = True     # the main model takes images: it is used
    assert json.loads(await wt.exec_webcam({}, cfg, runner=_ok_runner, describer=Describer(), now=NOW))["model"] == cfg.model


async def test_a_provider_error_keeps_the_photo(tmp_path, cfg):
    async def boom(*a, **k):
        raise RuntimeError("quota")
    out = json.loads(await wt.exec_webcam({}, cfg, runner=_ok_runner, describer=boom, now=NOW))
    assert "quota" in out["error"] and "saved at" in out["error"]
    assert (tmp_path / "shared" / "workspace" / "generated" / "webcam-2026-12-10_141502.jpg").exists()


async def test_a_link_planted_at_the_target_is_not_followed_with_isolation_on(tmp_path, cfg, monkeypatch):
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()
    cfg.run_as = RunAs(uid=12345, gid=12345)
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    gen = tmp_path / "shared" / "workspace" / "generated"
    gen.mkdir(parents=True)
    (gen / "webcam-2026-12-10_141502.jpg").symlink_to(victim)
    out = json.loads(await wt.exec_webcam({}, cfg, runner=_ok_runner, describer=Describer(), now=NOW))
    assert "error" in out and victim.read_text() == "keep"


def test_the_tool_is_opt_in_and_the_skill_loads_it():
    assert "webcam" in ALL_TOOL_SCHEMAS
    assert all(s["function"]["name"] != "webcam" for s in get_tool_schemas())
    text = (Path(__file__).resolve().parents[1] / "skills" / "webcam" / "SKILL.md").read_text()
    assert "\ntools: webcam\n" in text and not (Path(__file__).resolve().parents[1] / "skills" / "webcam" / "snapshot.py").exists()


async def test_dispatcher_routes_webcam(cfg, monkeypatch):
    async def fake(args, config, on_tool_call=None):
        return "routed"
    monkeypatch.setattr(wt, "exec_webcam", fake)
    assert await execute_tool_call("webcam", {}, cfg) == "routed"


def test_write_bytes_checked_does_not_follow_a_link_with_isolation_on(tmp_path, cfg, monkeypatch):
    from src.tools.fs_tools import write_bytes_checked
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()
    cfg.run_as = RunAs(uid=12345, gid=12345)
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    gen = tmp_path / "shared" / "workspace" / "generated"
    gen.mkdir(parents=True)
    (gen / "a.jpg").symlink_to(victim)
    with pytest.raises(OSError):
        write_bytes_checked(gen / "a.jpg", b"x", cfg)
    assert victim.read_text() == "keep"
    cfg.run_as = None
    write_bytes_checked(gen / "sub" / "b.jpg", b"y", cfg)
    assert (gen / "sub" / "b.jpg").read_bytes() == b"y"


async def test_the_webcam_describes_with_the_vision_routing_not_the_main_models(cfg):
    cfg.vision_model = "openrouter/google/gemini-3.8-flash"
    cfg.api_base = "http://main-model:1234"
    cfg.vision_openrouter_provider = "google-vertex"
    seen = {}

    async def describer(model, path, mime, prompt, **kw):
        seen.update(kw)
        return "d"

    await wt.exec_webcam({}, cfg, runner=_ok_runner, describer=describer, now=NOW)
    assert seen == {"api_base": None, "openrouter_provider": "google-vertex"}
