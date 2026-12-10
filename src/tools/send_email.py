"""send_email: send a NEW outbound email from the main process.

The Fastmail credentials stay in the process environment; the agent's shell
never sees them. The client enforces the recipient allowlist. File arguments
go through the fs gate (``_resolve``), so an agent cannot attach or read a
file that its fs tools refuse.
"""
import json
import os
import stat
import tempfile
from pathlib import Path

from src.channels._render import render_html
from src.channels.fastmail import FastmailError, build_client_from_env
from src.config import AgentConfig
from src.tools.fs_tools import _may_write, _resolve


def _split_addrs(value) -> list[str]:
    """Flatten a list or a comma-separated string of addresses into one list."""
    if isinstance(value, str):
        value = [value]
    return [a.strip() for v in value or [] for a in str(v).split(",") if a.strip()]


def _fail(msg: str, hint: str = "") -> str:
    return json.dumps({"error": msg, **({"hint": hint} if hint else {})})


def _read_bytes(path: str, config: AgentConfig) -> bytes:
    """The bytes of a file the agent may use in a mail.

    This process reads as root, so with isolation on (``config.run_as`` set) the
    file must lie in the folders the agent may write to (its own, workspace,
    uploads, attachments, the temporary folder): not ``.env``, a token or another
    agent's data. Nothing is checked and then used by name: the file is opened
    without following a link, and the place the open really landed is checked.
    """
    resolved = _resolve(path, config).resolve()
    if config.run_as is None:
        return resolved.read_bytes()
    fd = os.open(resolved, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"{path} is not a regular file")
        if not _may_write(Path(os.readlink(f"/proc/self/fd/{fd}")), config):
            raise ValueError(f"{path} is outside the folders this agent may mail files from")
        with os.fdopen(os.dup(fd), "rb") as f:
            return f.read()
    finally:
        os.close(fd)


async def exec_send_email(
    args: dict, config: AgentConfig, on_tool_call=None, *, client_factory=None,
) -> str:
    """Send one email. Returns ``{"sent": true, "id": ...}`` or ``{"error": ...}``."""
    to, cc, bcc = (_split_addrs(args.get(k)) for k in ("to", "cc", "bcc"))
    if not to:
        return _fail("'to' is required")
    if not args.get("subject"):
        return _fail("'subject' is required")
    if bool(args.get("body")) == bool(args.get("body_file")):
        return _fail("give exactly one of 'body' and 'body_file'")

    with tempfile.TemporaryDirectory() as scratch:
        try:
            text_body = (_read_bytes(args["body_file"], config).decode("utf-8")
                         if args.get("body_file") else args["body"])
            # An explicit html_file wins; otherwise the markdown body is rendered to
            # styled HTML. An empty render degrades to a text-only send.
            html_body = (_read_bytes(args["html_file"], config).decode("utf-8") if args.get("html_file")
                         else (render_html(text_body) or None))
            # The client reads attachments by path, so it gets copies of the bytes read here.
            attachments = []
            for i, p in enumerate(args.get("attach") or []):
                copy = Path(scratch, str(i), Path(p).name)
                copy.parent.mkdir()
                copy.write_bytes(_read_bytes(p, config))
                attachments.append(str(copy))
        except (OSError, ValueError) as e:
            return _fail(f"could not read a file: {e}")

        client = None
        try:
            client = (client_factory or build_client_from_env)()
            result = await client.send_email(
                to=to, cc=cc or None, bcc=bcc or None, subject=args["subject"],
                text_body=text_body, html_body=html_body, attachment_paths=attachments or None,
            )
        except FastmailError as e:
            return _fail(str(e), "check the Fastmail settings and the EMAIL_ALLOWED_SENDERS allowlist")
        except Exception as e:  # noqa: BLE001 — a model-visible error, not a crash
            return _fail(f"send failed: {e}")
        finally:
            if client is not None:
                await client.aclose()
    return json.dumps({"sent": True, "id": result.get("id") if isinstance(result, dict) else None})
