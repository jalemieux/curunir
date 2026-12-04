"""One command for the evals: `python -m eval list` and `python -m eval run SUITE`.

`run` does for each model what used to take several steps: it boots the server on
a free port with a private state directory (so your memory is never touched),
runs the suite against it, stops that server, and moves on to the next model.
Anything after the suite name that `run` does not know goes to the suite
(`--id`, `--tag`, `--fixture`, `--no-grade`, `--list`, `-v`).

    python -m eval list
    python -m eval models glm --tools --max-price 2 --save   # find models, save a choice
    python -m eval run default --model openrouter/z-ai/glm-5.2
    python -m eval run finance --id R6,F9                    # models from eval/model_sweep_models.txt
    python -m eval run dialogue --model a@baidu/fp8 --model b
"""

import argparse
import asyncio
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

try:
    from dotenv import load_dotenv

    load_dotenv(REPO_ROOT / ".env")  # the judge's key; the server reads .env itself
except ImportError:
    pass

from eval.suites import SUITES  # noqa: E402

MODELS_FILE = Path(__file__).parent / "model_sweep_models.txt"
LOG_DIR = Path(tempfile.gettempdir()) / "curunir-eval-logs"  # cmd_run swaps in a private (0700) one
BOOT_SECONDS = 90
SERVER_CMD = [sys.executable, "run.py"]  # a test swaps in a stub

# Channels and background loops that would act on their own during a run.
QUIET_SERVER = {
    "EMAIL_ENABLED": "false", "LOCAL_UI_ENABLED": "false",
    "CURUNIR_PORTAL_URL": "", "CURUNIR_PORTAL_TOKEN": "",
    "CURUNIR_CONTAINER": "",       # the suite's persona, not the owner's multi-agent manifest
    "WS_HOST": "127.0.0.1",        # a model with a shell must not listen on every interface
    "MEMORY_EXTRACTION_ENABLED": "false", "DREAMING_ENABLED": "false", "SCHEDULER_ENABLED": "false",
}


def parse_models(lines) -> list[tuple[str, str]]:
    """Entries as (model id, OpenRouter provider or ""). A file line is `id [provider]`;
    a flag value is `id@provider`. Blank lines and # comments are ignored."""
    out = []
    for line in lines:
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        if "@" in line:
            model, _, provider = line.partition("@")
        else:
            model, _, provider = line.partition(" ")
        out.append((model.strip(), provider.strip()))
    return out


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def server_env(suite, model: str, provider: str, root: Path, port: int, base=None) -> dict:
    """The environment for one model's server. MODEL and the provider go to the server
    only, so the judge keeps its own model across the whole run."""
    env = dict(os.environ if base is None else base)
    env.update(QUIET_SERVER)
    env.update({
        "MODEL": model, "OPENROUTER_PROVIDER": provider,
        "CURUNIR_PERSONA": suite.persona,
        "CURUNIR_CONTEXT_ROOT": str(root), "WS_PORT": str(port),
    })
    return env


def wait_for_port(port: int, proc, seconds: int = BOOT_SECONDS) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and proc.poll() is None:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True
        except OSError:
            time.sleep(0.5)
    return False


def stop(proc) -> None:
    """Stop the server and anything it started: it runs in its own process group."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if proc.poll() is not None:   # reaped: the pid may belong to another process now
            break
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            break
        try:
            proc.wait(timeout=10)
            break
        except subprocess.TimeoutExpired:
            continue


def run_suite(suite, port: int, extra: list[str]) -> int:
    """Run the suite against the server on `port`, in this process."""
    if suite.kind == "capture":
        if extra:
            print(f"The {suite.name} suite takes no extra flags, got: {' '.join(extra)}")
            return 2
        from eval import run_evals

        asyncio.run(run_evals.run("localhost", port, suite.prompts))
        return 0
    from eval.harness import runner

    argv = ["--port", str(port), *extra]
    if suite.fixture and not any(a == "--fixture" or a.startswith("--fixture=") for a in extra):
        argv += ["--fixture", suite.fixture]
    try:
        runner.main(suite.config(), argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 1
    return 0


def run_model(suite, model: str, provider: str, extra: list[str]) -> str:
    """Boot, run, stop, clean up for one model. Returns the summary line."""
    label = f"{model}{f' [{provider}]' if provider else ''}"
    LOG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    log = LOG_DIR / f"server-{(model + provider).replace('/', '_').replace(':', '_').replace('@', '_')}.log"
    root = Path(tempfile.mkdtemp(prefix="curunir-eval-"))
    # An onboarded baseline (identity.md and an empty memory), so the first turn is not onboarding.
    shutil.copytree(REPO_ROOT / "context.eval", root, dirs_exist_ok=True, ignore=shutil.ignore_patterns("README.md"))
    port = free_port()
    print(f"\n=========== MODEL: {label} (persona {suite.persona}, port {port}) ===========")
    with open(log, "w") as logf:
        proc = subprocess.Popen(SERVER_CMD, cwd=REPO_ROOT, stdout=logf, stderr=subprocess.STDOUT, start_new_session=True,
                                env=server_env(suite, model, provider, root, port))
    previous = os.environ.get("CURUNIR_CONTEXT_ROOT")
    try:
        if not wait_for_port(port, proc):
            return f"SKIP  {label}  (the server did not start, see {log})"
        time.sleep(3)  # the skill manifest and welcome frame
        os.environ["CURUNIR_CONTEXT_ROOT"] = str(root)  # the client reads the pairing token here
        code = run_suite(suite, port, extra)
        return f"RAN   {label}  ({'ok' if code == 0 else f'exit {code}'})"
    finally:
        if previous is None:
            os.environ.pop("CURUNIR_CONTEXT_ROOT", None)
        else:
            os.environ["CURUNIR_CONTEXT_ROOT"] = previous
        stop(proc)
        shutil.rmtree(root, ignore_errors=True)


def cmd_list(_args, _extra) -> int:
    print(f"{'suite':<16}{'persona':<11}{'kind':<9}what it checks")
    for s in SUITES.values():
        print(f"{s.name:<16}{s.persona:<11}{s.kind:<9}{s.about}")
    return 0


def cmd_run(args, extra) -> int:
    suite = SUITES.get(args.suite)
    if suite is None:
        print(f"Unknown suite {args.suite!r}. Run `python -m eval list`.")
        return 2
    if "--list" in extra:  # the suite's own task listing needs no server
        from eval.harness import runner

        runner.main(suite.config(), extra) if suite.kind == "graded" else print(suite.prompts.read_text())
        return 0
    models = parse_models(args.model) or (parse_models(MODELS_FILE.read_text().splitlines())
                                          if MODELS_FILE.exists() else [])
    if not models:
        print(f"No models. Pass --model <id> (or <id>@<provider>), or list them in {MODELS_FILE.name}.")
        return 2
    global LOG_DIR
    LOG_DIR = Path(tempfile.mkdtemp(prefix="curunir-eval-logs-"))  # mkdtemp is 0700, and not guessable
    summary = [run_model(suite, m, p, extra) for m, p in models]
    print("\n=========== summary ===========")
    print("\n".join(summary))
    print(f"server logs in {LOG_DIR}")
    return 1 if any(line.startswith("SKIP") or "(exit " in line for line in summary) else 0


def cmd_models(args, _extra) -> int:
    from eval import models

    return models.run(args)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m eval", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="the suites").set_defaults(fn=cmd_list)
    r = sub.add_parser("run", help="run a suite on one or more models")
    r.add_argument("suite")
    r.add_argument("--model", action="append", default=[], metavar="ID[@PROVIDER]",
                   help=f"a model to run; repeat for several (default: the models in {MODELS_FILE.name})")
    r.set_defaults(fn=cmd_run)
    m = sub.add_parser("models", help="search OpenRouter's models and save a choice")
    m.add_argument("words", nargs="*", help="words the model id or name must contain")
    m.add_argument("--tools", action="store_true", help="only models that support tool calls")
    m.add_argument("--vision", action="store_true", help="only models that take images")
    m.add_argument("--min-context", type=int, default=0, metavar="TOKENS")
    m.add_argument("--max-price", type=float, default=None, metavar="USD", help="most you pay per million input tokens")
    m.add_argument("--limit", type=int, default=40, help="rows to show (default 40)")
    m.add_argument("--save", action="store_true", help="save the models you pick as the default list")
    m.add_argument("--pick", metavar="N,N-N", help="row numbers to save, without the prompt")
    m.set_defaults(fn=cmd_models)
    args, extra = p.parse_known_args(argv)
    return args.fn(args, [a for a in extra if a != "--"])


if __name__ == "__main__":
    sys.exit(main())
