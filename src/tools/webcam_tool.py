"""webcam: capture one frame from the camera and describe it with the vision model.

Runs in the main process, so the shell never holds the provider key. The camera is
the operator's setting (``WEBCAM_DEVICE``, ``WEBCAM_RESOLUTION``), not an argument:
ffmpeg runs as root here, and a model-chosen device or URL would be a way to read
any file or reach any address. ffmpeg writes into a private temporary folder, and
the frame is then copied into the agent's ``workspace/generated`` through the same
checked open as the ``write`` tool, so a link planted there is not followed.
"""
import asyncio
import json
import os
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

from src.config import AgentConfig
from src.tools.fs_tools import write_bytes_checked

DEFAULT_DEVICE = "/dev/video0"
DEFAULT_WARMUP = 10     # frames captured before the one we keep
MAX_WARMUP = 60
CAPTURE_TIMEOUT = 30    # seconds before we give up on ffmpeg


def build_ffmpeg_cmd(device: str, out_path: Path, *, warmup: int, resolution: str) -> list[str]:
    """ffmpeg argv: grab ``warmup + 1`` frames, overwriting ``out_path`` each time.

    ``-update 1`` rewrites the same file per frame, so the last (settled)
    frame is what remains. Device paths go through v4l2; URLs are passed as-is.
    """
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    if device.startswith("/dev/"):
        cmd += ["-f", "v4l2"]
        if resolution:
            cmd += ["-video_size", resolution]
    cmd += ["-i", device, "-frames:v", str(max(warmup, 0) + 1), "-update", "1", "-q:v", "2", str(out_path)]
    return cmd


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=CAPTURE_TIMEOUT)


def capture(device: str, scratch: Path, *, warmup: int, resolution: str, runner=_run) -> bytes:
    """The JPEG bytes of one frame. Raises RuntimeError on failure."""
    if shutil.which("ffmpeg") is None:
        raise RuntimeError("ffmpeg not found on PATH (rebuild the image; the Dockerfile installs it)")
    if device.startswith("/dev/") and not Path(device).exists():
        raise RuntimeError(
            f"camera device {device} not found — is the container started with the "
            "docker-compose.webcam.yml override (devices: + group_add:)?"
        )
    out_path = scratch / "frame.jpg"
    try:
        proc = runner(build_ffmpeg_cmd(device, out_path, warmup=warmup, resolution=resolution))
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"ffmpeg timed out after {CAPTURE_TIMEOUT}s reading {device}")
    if proc.returncode != 0 or not out_path.exists() or out_path.stat().st_size == 0:
        detail = (proc.stderr or "").strip() or f"exit {proc.returncode}"
        raise RuntimeError(f"ffmpeg failed to capture from {device}: {detail}")
    return out_path.read_bytes()


def resolve_vision_model(config: AgentConfig) -> str:
    """``VISION_MODEL`` first; the main model only if it accepts images."""
    if config.vision_model:
        return config.vision_model
    if config.main_model_supports_vision:
        return config.model
    raise RuntimeError("no vision-capable model configured: set VISION_MODEL in .env")


def _fail(msg: str) -> str:
    return json.dumps({"error": msg, "hint": "Check the camera device, the compose override, and VISION_MODEL; "
                       "report the error to the user rather than retrying blindly."})


async def exec_webcam(
    args: dict, config: AgentConfig, on_tool_call=None, *, runner=_run, describer=None, now=None,
) -> str:
    """Capture one frame and describe it. Returns JSON: path, device, model, description."""
    device = os.environ.get("WEBCAM_DEVICE") or DEFAULT_DEVICE
    resolution = os.environ.get("WEBCAM_RESOLUTION", "")
    try:
        warmup = min(max(int(args.get("warmup", DEFAULT_WARMUP)), 0), MAX_WARMUP)
    except (TypeError, ValueError):
        return _fail("'warmup' must be a number")
    describe = args.get("describe", True)
    try:
        model = resolve_vision_model(config) if describe else None
        with tempfile.TemporaryDirectory(prefix="webcam-") as scratch:
            data = await asyncio.to_thread(
                capture, device, Path(scratch), warmup=warmup, resolution=resolution, runner=runner)
            stamp = (now or datetime.now()).strftime("%Y-%m-%d_%H%M%S")
            out = Path(config.repo_root, config.shared_dir) / "workspace" / "generated" / f"webcam-{stamp}.jpg"
            await asyncio.to_thread(write_bytes_checked, out, data, config)
            result = {"path": str(out), "device": device}
            if describe:
                if describer is None:
                    from src.llm import describe_image  # noqa: PLC0415 — deferred so tests stay fast
                    describer = describe_image
                # The private scratch copy is described, never the saved name: the
                # agent's shell can swap that name for a link between write and read.
                try:
                    description = await describer(model, str(Path(scratch) / "frame.jpg"), "image/jpeg",
                                                  args.get("prompt", ""), api_base=config.vision_api_base,
                                                  openrouter_provider=config.vision_openrouter_provider)
                except Exception as exc:  # provider errors surface as JSON, not a traceback
                    return _fail(f"vision model {model} failed: {exc}. The photo was saved at {out}.")
                result.update(model=model, description=description)
    except (RuntimeError, OSError) as exc:
        return _fail(str(exc))
    return json.dumps(result)
