"""One way for the main process to write one of its own files atomically.

A new temp file is made in the file's folder with ``tempfile.mkstemp`` (a name that
did not exist, opened exclusively), written, and renamed over the target. Never a
fixed temp name: an agent owns its folder, and a link planted at a fixed name would
make this process, which may run as root, write through it (#824, #826).

This is for files the main process writes. The agent's ``write`` and ``edit`` tools
are different: they truncate in place and go through the write allow list
(``src/tools/fs_tools.py``).
"""
import os
import tempfile
from pathlib import Path


def atomic_write(path: Path, data: str | bytes, *, mode: int | None = None,
                 keep_owner_of: Path | None = None) -> None:
    """Replace ``path`` with ``data`` (text is UTF-8) in one rename.

    The folder must exist. ``mode`` sets the new file's permission bits.
    ``keep_owner_of`` gives the new file that file's mode and owner (the owner is
    copied only when this process may: as root); it overrides ``mode``. On any
    failure the temp file is removed and the error is raised, and the old file is
    untouched.
    """
    path = Path(path)
    payload = data.encode("utf-8") if isinstance(data, str) else data
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        if keep_owner_of is not None:
            st = Path(keep_owner_of).stat()
            os.fchmod(fd, st.st_mode & 0o7777)
            try:
                os.fchown(fd, st.st_uid, st.st_gid)
            except PermissionError:
                pass   # not root: the file is already ours, as the original was
        elif mode is not None:
            os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
