import contextlib
import glob as glob_module
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

from src.config import PRIVATE_NAMES, AgentConfig
from src.isolation import run_as_kwargs


def _under_refused_root(path: Path, config: AgentConfig) -> Path | None:
    """The refused root that holds ``path`` once ``..`` and symlinks are resolved."""
    if not config.refused_roots and not config.refuse_env_files:
        return None
    target = path.resolve()
    if config.refuse_env_files and (target.name.endswith(".env") or ".env." in target.name):
        return target
    for root in config.refused_roots:
        root = Path(config.repo_root, root).resolve()
        if target == root or root in target.parents:
            return root
    return None


def _resolve(path: str | Path, config: AgentConfig) -> Path:
    """Anchor a relative tool path at ``config.repo_root``.

    Every config path (``./context``, ``./skills``) is relative to the repo
    root, and the bash tool already pins its cwd there; the fs tools do the
    same so a relative ``file_path`` means the same thing regardless of the
    host process's cwd. Absolute paths pass through untouched.

    The one gate of the fs tools: a path inside ``config.refused_roots`` (a
    sibling agent's private data) raises ``ValueError``, which every tool
    returns as an ``Error:`` string. Bash is not covered.
    """
    p = Path(path)
    p = p if p.is_absolute() else Path(config.repo_root) / p
    if _under_refused_root(p, config):
        raise ValueError(f"{path} is another agent's private data; this agent may not use it")
    return p


def exec_glob(args: dict, config: AgentConfig) -> str:
    """Find files matching a glob pattern."""
    try:
        pattern = args["pattern"]
        root = _resolve(args.get("path", "."), config)
        # Strip leading slashes so patterns are always relative to root_dir.
        # An absolute pattern like "/**/*.py" would bypass root_dir and scan
        # the entire filesystem, hanging the process.
        pattern = pattern.lstrip("/")
        if not pattern:
            return "Error: empty glob pattern"
        matches = glob_module.glob(pattern, root_dir=root, recursive=True)
        matches = [m for m in matches if not _under_refused_root(root / m, config)]
        matches = sorted(matches)[:1000]
        return "\n".join(matches)
    except Exception as e:
        return f"Error: {e}"


def _rg_env() -> dict[str, str]:
    """What ripgrep runs with: no keys or tokens, only what it needs to start."""
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}


def _find_rg() -> str | None:
    """Find the ripgrep binary path."""
    import shutil
    return shutil.which("rg")


def exec_grep(args: dict, config: AgentConfig) -> str:
    """Search file contents using ripgrep if available, else pure Python."""
    pattern = args["pattern"]
    path = args.get("path", ".")
    glob_filter = args.get("glob")
    output_mode = args.get("output_mode", "content")
    context_lines = args.get("context", 0)

    try:
        search_root = _resolve(path, config)
    except Exception as e:
        return f"Error: {e}"

    # ripgrep cannot skip a subtree by an absolute path, so a search that
    # could reach a refused root uses the Python walk, which prunes it.
    resolved_search = search_root.resolve()
    may_reach_refused = config.refuse_env_files or any(
        resolved_search in Path(config.repo_root, r).resolve().parents
        for r in config.refused_roots
    )
    rg_path = None if may_reach_refused else _find_rg()
    if rg_path:
        try:
            cmd = [rg_path, "--no-heading"]
            if glob_filter:
                cmd.append(f"--glob={glob_filter}")   # one word: a value that starts with "-" stays a value
            if output_mode == "files_with_matches":
                cmd.append("--files-with-matches")
            elif output_mode == "count":
                cmd.append("--count")
            if context_lines:
                cmd.append(f"--context={int(context_lines)}")   # an int, never model text as an option
            # -e and -- keep the model's pattern and path from being read as options
            # (--pre=<program> would run a program per file).
            cmd.extend(["-e", pattern, "--", path])
            # cwd pins relative ``path`` at the repo root while keeping rg's
            # output paths relative (an absolute path arg would make them
            # absolute), so the model sees the same shape as before.
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=30,
                cwd=config.repo_root, env=_rg_env(), **run_as_kwargs(config),
            )
            return result.stdout if result.stdout else ""
        except Exception as e:
            return f"Error: {e}"

    # Pure Python fallback
    try:
        regex = re.compile(pattern)
        root = search_root

        # Collect files to search
        if root.is_file():
            files = [root]
        else:
            files = []
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [
                    d for d in dirnames
                    if not _under_refused_root(Path(dirpath, d), config)
                ]
                files.extend(
                    f for f in (Path(dirpath, n) for n in filenames)
                    if not _under_refused_root(f, config)
                )
            if glob_filter:
                allowed = set(root.glob(glob_filter))
                files = [f for f in files if f in allowed]

        output_lines = []
        for filepath in sorted(files):
            try:
                text = filepath.read_text(errors="replace")
            except Exception:
                continue

            lines = text.splitlines()
            matching_indices = [i for i, line in enumerate(lines) if regex.search(line)]

            if not matching_indices:
                continue

            if output_mode == "files_with_matches":
                output_lines.append(str(filepath))
            elif output_mode == "count":
                output_lines.append(f"{filepath}:{len(matching_indices)}")
            else:
                # content mode with optional context
                shown: set[int] = set()
                for idx in matching_indices:
                    for j in range(max(0, idx - context_lines), min(len(lines), idx + context_lines + 1)):
                        shown.add(j)
                for j in sorted(shown):
                    output_lines.append(f"{filepath}:{j + 1}:{lines[j]}")

        return "\n".join(output_lines)
    except Exception as e:
        return f"Error: {e}"


def _read_pdf(path: Path) -> str:
    # pypdf, not pymupdf: it's the PDF engine the attachment path
    # (document_text.py) already depends on — one extractor repo-wide, and
    # no native wheel. pymupdf was never in requirements.txt, so this
    # reader was a latent ModuleNotFoundError in every environment.
    from pypdf import PdfReader
    reader = PdfReader(str(path))
    pages = []
    for i, page in enumerate(reader.pages, 1):
        text = page.extract_text() or ""
        if text.strip():
            pages.append(f"--- Page {i} ---\n{text}")
    return "\n".join(pages) if pages else "(no text content found in PDF)"


def _read_docx(path: Path) -> str:
    import docx
    doc = docx.Document(str(path))
    return "\n".join(p.text for p in doc.paragraphs)


def _read_xlsx(path: Path) -> str:
    import openpyxl
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    parts = []
    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        rows = []
        for row in ws.iter_rows(values_only=True):
            rows.append("\t".join(str(c) if c is not None else "" for c in row))
        if rows:
            parts.append(f"--- Sheet: {sheet_name} ---\n" + "\n".join(rows))
    wb.close()
    return "\n".join(parts) if parts else "(empty spreadsheet)"


def _read_csv(path: Path) -> str:
    import csv
    with open(path, newline="", errors="replace") as f:
        reader = csv.reader(f)
        rows = ["\t".join(row) for row in reader]
    return "\n".join(rows)


_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".svg", ".ico"}

_BINARY_READERS: dict[str, callable] = {
    ".pdf": _read_pdf,
    ".docx": _read_docx,
    ".xlsx": _read_xlsx,
    ".xls": _read_xlsx,
    ".csv": _read_csv,
}


# Head lines shown when a gated read has no document card to return.
_READ_GATE_PREVIEW_LINES = 50


def _sibling_card(path: Path) -> str | None:
    """Content of the document card written by src.document_ingest, if any."""
    try:
        card = Path(str(path) + ".card.md").read_text()
    except OSError:
        return None
    return card if card.strip() else None


def _gated_preview(path: Path, lines: list[str], size: int) -> str:
    """Structural preview for a gated read: numbered head + routing marker."""
    shown = lines[:_READ_GATE_PREVIEW_LINES]
    numbered = "\n".join(f"{i}\t{line}" for i, line in enumerate(shown, 1))
    return (
        f"{numbered}\n\n"
        f"[read gated: {path.name} is {len(lines)} lines / {size} bytes — "
        f"showing lines 1-{len(shown)}. Use offset/limit for a specific "
        f"range, grep to locate content, or create a document card for "
        f"navigation: the document_ingest tool with path {path} "
        f"(document-ingest skill).]"
    )


def exec_read(args: dict, config: AgentConfig) -> str:
    """Read a file. Handles text, PDF, DOCX, XLSX, and CSV.

    Output is line-numbered (``N<TAB>line``) for every format — binary
    formats are numbered over their *extracted* text, the same numbering
    document cards cite — and honors 1-based ``offset``/``limit``.

    Large-document pre-gate (docs/document-ingestion.md): a read with no
    explicit ``limit`` on a file larger than ``config.read_gate_bytes``
    returns the sibling document card when one exists, else a structural
    preview (numbered head + totals + routing marker) — never the full body.
    An explicit ``limit`` always bypasses the gate: it is the model saying
    how much it wants.
    """
    try:
        path = _resolve(args["file_path"], config)
        if not path.exists():
            return f"Error: File not found: {args['file_path']}"

        suffix = path.suffix.lower()
        if suffix in _IMAGE_EXTENSIONS:
            return f"This is an image file ({suffix}). Image content was already provided inline when the email was received. Use the information from the original message to respond."

        gate = getattr(config, "read_gate_bytes", 0) or 0
        gated = (
            gate > 0
            and args.get("limit") is None
            and path.stat().st_size > gate
        )
        if gated:
            card = _sibling_card(path)
            if card:
                return (
                    f"[Large document — returning its document card instead "
                    f"of the full text. The raw file is at {path}; card line "
                    f"references are line numbers in that file. Use read "
                    f"with offset/limit (or grep) for exact wording.]\n{card}"
                )

        reader = _BINARY_READERS.get(suffix)
        text = reader(path) if reader else path.read_text()
        lines = text.splitlines()

        if gated:
            return _gated_preview(path, lines, path.stat().st_size)

        offset = args.get("offset", 1)
        limit = args.get("limit", len(lines))

        # offset is 1-based
        start = max(0, offset - 1)
        end = start + limit
        selected = lines[start:end]

        numbered = []
        for i, line in enumerate(selected, start=start + 1):
            numbered.append(f"{i}\t{line}")
        return "\n".join(numbered)
    except Exception as e:
        return f"Error: {e}"


def _shared_state_refusal(path: Path, shown: str, config: AgentConfig) -> str | None:
    """Refuse a sibling agent's write to a shared state file.

    Shared state files (``config.shared_state_files``, today the user
    profile) have two writers: the container's extraction loop and the
    default agent. Any other agent reads them only. Bash is not gated; this
    is the tool-level backstop to the skills' own instructions.
    """
    if config.is_default:
        return None
    target = path.resolve()
    for state_file in config.shared_state_files:
        if target == _resolve(state_file, config).resolve():
            return (
                f"Error: {shown} is shared across this container's agents and "
                f"only the default agent '{config.default_agent_name}' may "
                f"change it. Ask the user to make this change from "
                f"'{config.default_agent_name}'."
            )
    return None


def _write_roots(config: AgentConfig) -> list[Path]:
    """Where ``write`` and ``edit`` may put a file when isolation is on."""
    base = Path(config.repo_root)
    ctx, shared = (Path(base, p).resolve() for p in (config.context_dir, config.shared_dir))
    # When the agent's folder is the container root (the legacy agent), the root also
    # holds the curator's folders, tokens and databases: allow only its private names.
    own = [ctx] if ctx != shared else [ctx / n for n in PRIVATE_NAMES]
    roots = [*own, shared / "workspace", shared / "uploads",
             Path(base, config.attachment_dir).resolve(), Path(tempfile.gettempdir()).resolve()]
    if config.is_default:
        roots += [Path(base, f).resolve() for f in config.shared_state_files]
    return roots


def _may_write(target: Path, config: AgentConfig) -> bool:
    return any(target == r or r in target.parents for r in _write_roots(config))


def _outside(shown: str) -> str:
    return (
        f"Error: {shown} is outside the folders this agent may write to "
        f"(its own folder, workspace, uploads, the temporary folder)."
    )


def _write_refusal(path: Path, shown: str, config: AgentConfig) -> str | None:
    """With isolation on, refuse a write outside the agent's own folders.

    Root runs these tools in the main process, so any absolute path would
    otherwise be writable: ``src/``, ``run.py``, ``/etc/cron.d``. Isolation off
    (one agent, or not root): no change. This is the early answer; the check
    that cannot be raced is ``_open_for_write``.
    """
    if config.run_as is None or _may_write(path.resolve(), config):
        return None
    return _outside(shown)


def _open_for_write(path: Path, shown: str, config: AgentConfig, flags: int, make_parents: bool = False) -> int:
    """Open ``path`` for writing inside the allow list; see ``_open_walked``."""
    return _open_walked(path, shown, config, flags, lambda t: _may_write(t, config), make_parents)


def _open_walked(path: Path, shown: str, config: AgentConfig, flags: int, allowed, make_parents: bool = False,
                 refusal: str | None = None, single_link: bool = False) -> int:
    """Open ``path`` for writing without following any link, checking where it lands.

    The agent's shell can swap a symlink into a group-writable folder at any
    moment, so nothing is checked and then used by name. The path is resolved
    once, then walked from ``/`` one folder at a time with ``O_NOFOLLOW`` (a link
    swapped in later makes the open fail). Before a missing folder is made, and
    before the file is opened, the real location of the folder held open
    (``/proc/self/fd``) is checked against the allow list. The file is opened
    inside that folder by name, must be a regular file, and is only then truncated.
    """
    if path.name in ("", ".", ".."):
        raise ValueError(f"{shown} is not a file path")
    deny = PermissionError((refusal or _outside(shown)).removeprefix("Error: "))
    cur = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        real = Path("/")
        for part in path.parent.resolve().parts[1:]:
            try:
                nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=cur)
            except FileNotFoundError:
                if not make_parents:
                    raise
                if not allowed(real / part):
                    raise deny
                os.mkdir(part, 0o777, dir_fd=cur)
                nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=cur)
            os.close(cur)
            cur = nxt
            real = real / part
        held = Path(os.readlink(f"/proc/self/fd/{cur}"))
        if not allowed(held / path.name):
            raise deny
        # No O_TRUNC, and O_NONBLOCK so a pipe made by the shell cannot block this
        # process: truncate only once the descriptor is known to be a regular file.
        fd = os.open(path.name, (flags & ~os.O_TRUNC) | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o666, dir_fd=cur)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            raise PermissionError(f"{shown} is not a regular file")
        if st.st_nlink > 1 and (single_link or flags & (os.O_WRONLY | os.O_RDWR)):   # a hard link may be another name for a file outside the list
            os.close(fd)
            raise PermissionError(f"{shown} has more than one hard link")
        os.set_blocking(fd, True)
        if flags & os.O_TRUNC:
            os.ftruncate(fd, 0)
        return fd
    finally:
        os.close(cur)


def write_bytes_checked(path: Path, data: bytes, config: AgentConfig, shown: str | None = None) -> None:
    """Write ``data`` to ``path``, creating parent folders. With isolation on the
    write goes through the checked open (the allow list, no link followed); a
    caller that writes as root into a folder the agent can write uses this."""
    if config.run_as is not None:
        fd = _open_for_write(path, shown or str(path), config, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, make_parents=True)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def exec_edit(args: dict, config: AgentConfig) -> str:
    """Replace exact string in a file."""
    try:
        shown = args["file_path"]  # echo the path as the model gave it
        path = _resolve(shown, config)
        refusal = _write_refusal(path, shown, config) or _shared_state_refusal(path, shown, config)
        if refusal:
            return refusal
        if not path.exists():
            return f"Error: File not found: {shown}"

        with contextlib.ExitStack() as stack:
            f = None
            if config.run_as is not None:
                f = stack.enter_context(os.fdopen(_open_for_write(path, shown, config, os.O_RDWR), "r+"))
                content = f.read()
            else:
                content = path.read_text()
            old = args["old_string"]
            new = args["new_string"]
            replace_all = args.get("replace_all", False)

            count = content.count(old)
            if count == 0:
                return f"Error: old_string not found in {shown}"
            if count > 1 and not replace_all:
                return f"Error: old_string not unique in {shown} (found {count} occurrences). Use replace_all=true to replace all."

            new_content = content.replace(old, new) if replace_all else content.replace(old, new, 1)

            if f:
                f.seek(0)
                f.truncate()
                f.write(new_content)
            else:
                path.write_text(new_content)
        return f"Replaced {count if replace_all else 1} occurrence(s) in {shown}"
    except Exception as e:
        return f"Error: {e}"


def _gate_active(config: AgentConfig) -> bool:
    return bool(config.run_as is not None or config.refused_roots or config.refuse_env_files)


def read_bytes_checked(path: Path, config: AgentConfig, *, own_files: bool = False) -> bytes:
    """Read ``path`` as the fs tools would, but on an open file, so a link planted
    in the agent's folder cannot lead the root process to a refused file.

    With no gate in force (one agent, no refused roots) it is a plain read. Otherwise
    the path is walked without following links, the real location is checked, and
    the file must be a regular file. ``own_files`` (cards) also requires the
    location to be one the agent may write.
    """
    if not _gate_active(config):
        return path.read_bytes()

    def allowed(target: Path) -> bool:
        if _under_refused_root(target, config):
            return False
        return _may_write(target, config) if own_files and config.run_as is not None else True

    fd = _open_walked(path, str(path), config, os.O_RDONLY, allowed,
                      refusal=f"{path} is not a file this agent may read",
                      single_link=own_files)   # a card is the agent's own file: a second name for another file is a trick
    with os.fdopen(fd, "rb") as f:
        return f.read()


def write_text_checked(path: Path, text: str, config: AgentConfig, shown: str | None = None) -> None:
    """Write ``text`` to ``path``, creating parent folders. With isolation on the
    write goes through the checked open (the allow list, no link followed); a
    caller that writes a model-chosen path as root uses this, not ``write_text``."""
    if config.run_as is not None:
        fd = _open_for_write(path, shown or str(path), config, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, make_parents=True)
        with os.fdopen(fd, "w") as f:
            f.write(text)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def exec_write(args: dict, config: AgentConfig) -> str:
    """Write content to a file, creating parent dirs if needed."""
    try:
        path = _resolve(args["file_path"], config)
        refusal = _write_refusal(path, args["file_path"], config) or _shared_state_refusal(path, args["file_path"], config)
        if refusal:
            return refusal
        write_text_checked(path, args["content"], config, args["file_path"])
        return f"Wrote {len(args['content'])} bytes to {args['file_path']}"
    except Exception as e:
        return f"Error: {e}"
