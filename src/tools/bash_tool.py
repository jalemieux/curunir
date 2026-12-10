import os
import subprocess
from pathlib import Path

from src.config import AgentConfig
from src.isolation import run_as_kwargs

DEFAULT_TIMEOUT = 30
MAX_OUTPUT_CHARS = 30_000  # ~8k tokens — prevents a single curl from blowing the context


LLM_API_KEY = "LLM_API_KEY"   # a persona key meaning "the provider key of MODEL / VISION_MODEL"

# What every shell gets: not secrets, and the same for every agent. Anything else
# comes from the persona's ``keys`` (``AgentConfig.env_keys``), by name.
_ENV_ALLOWLIST = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TZ", "TERM", "TMPDIR",
    "VIRTUAL_ENV", "PYTHONIOENCODING", "PYTHONUTF8",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    # settings some skills read; none holds a credential
    "MODEL", "VISION_MODEL", "API_BASE", "OPENROUTER_PROVIDER",
    "SEC_USER_AGENT", "INTROSPECT_REPO", "CURUNIR_CONTAINER",
})


def _provider_key(model: str | None) -> str | None:
    """The key LiteLLM reads for ``model``: its provider, upper case, plus _API_KEY."""
    if not model:
        return None
    try:
        from litellm import get_llm_provider   # the same lookup the call itself makes
        provider = get_llm_provider(model)[1]
    except Exception:
        provider = model.split("/", 1)[0] if "/" in model else None   # no guess for a bare name
    return provider.upper().replace("-", "_") + "_API_KEY" if provider else None


def _script_env(config: AgentConfig) -> dict[str, str]:
    """The environment of a shell command: an allowlist, not the process env.

    The model chooses the command, so anything in the environment can be sent
    out by it. The shell gets the fixed ``_ENV_ALLOWLIST``, the agent's
    ``env_keys`` (its persona's ``keys``, by name), and the agent's
    directories. A persona that lists ``LLM_API_KEY`` runs skills that call the
    LLM from a script, so it also gets the provider key for ``MODEL`` and ``VISION_MODEL``.

    ``CURUNIR_CONTEXT_DIR`` / ``CURUNIR_SHARED_DIR`` are the absolute
    counterparts of ``AgentConfig.path_vars``, so a script run from any cwd
    (``skills/balance-sheet/portfolio.py``, ``skills/crm/crm.py``,
    ``skills/webcam/snapshot.py``, ``skills/document-ingest/ingest.py``)
    defaults its store paths to this agent rather than to a literal
    ``context/``.
    """
    root = Path(config.repo_root)
    context_dir = Path(config.context_dir)
    shared_dir = Path(config.shared_dir)
    names = set(_ENV_ALLOWLIST) | set(config.env_keys)
    if LLM_API_KEY in config.env_keys:
        names |= {k for k in (_provider_key(os.environ.get("MODEL") or config.model),
                              _provider_key(os.environ.get("VISION_MODEL") or config.vision_model)) if k}
    env = {k: v for k, v in os.environ.items() if k in names or k.startswith("LC_")}
    env["CURUNIR_CONTEXT_DIR"] = str((root / context_dir).resolve())
    env["CURUNIR_SHARED_DIR"] = str((root / shared_dir).resolve())
    if config.run_as is not None and config.run_as.home:
        env["HOME"] = config.run_as.home  # the process's own home is not this user's to write
    return env


def exec_bash(args: dict, config: AgentConfig) -> str:
    """Execute a shell command and return stdout + stderr."""
    try:
        timeout = args.get("timeout", DEFAULT_TIMEOUT)
        result = subprocess.run(
            args["command"],
            shell=True,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=config.repo_root,
            env=_script_env(config),
            **run_as_kwargs(config),
        )
        output = result.stdout
        if result.stderr:
            output += result.stderr
        if not output:
            # A bare "" for a failed command is indistinguishable from a
            # successful no-output run — that hole let a silently-failing
            # verification command "pass" a gate (#413). Surface the exit code.
            if result.returncode != 0:
                return f"(no output; command exited with status {result.returncode})"
            return ""
        if len(output) > MAX_OUTPUT_CHARS:
            return output[:MAX_OUTPUT_CHARS] + f"\n\n... truncated ({len(output)} chars total, showing first {MAX_OUTPUT_CHARS})"
        return output
    except subprocess.TimeoutExpired:
        return f"Error: Command timed out after {args.get('timeout', DEFAULT_TIMEOUT)} seconds."
    except Exception as e:
        return f"Error: {e}"
