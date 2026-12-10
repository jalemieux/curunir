"""Run an agent's shell commands as an OS user of its own (#748).

Gating the file tools does not stop `cat` or `grep -r` in bash, which runs as the same user as
the process. In a container with several agents, started as root, each agent gets a numeric
user, one shared group, and a private context dir (mode 0700) that only it can enter. Its shell
and its skill scripts then run as that user (`subprocess.run(user=, group=, extra_groups=)`).

Not root, or one agent: nothing changes. Several agents and not root: a warning says isolation
is off. If any step fails, nothing is switched on and an error says so: half of an isolation is
no boundary, and an agent must not believe it has one.
"""

import logging
import os
import stat
from pathlib import Path

from src.config import PRIVATE_NAMES, AgentConfig, RunAs

logger = logging.getLogger(__name__)

FIRST_UID = 20000       # agents get FIRST_UID + their place in the manifest
SHARED_GID = 19999      # every agent user is in this group; the shared area is writable by it
SHARED_WRITABLE = ("workspace", "uploads")


def can_isolate() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def run_as_kwargs(config: AgentConfig) -> dict:
    """`subprocess.run` arguments that run a command as this agent's user; empty when isolation is off."""
    ra = config.run_as
    if ra is None:
        return {}
    return {"user": ra.uid, "group": ra.gid, "extra_groups": list(ra.groups)}


def _walk_owner(path: Path, uid: int, gid: int) -> None:
    """chown a tree without following symlinks."""
    os.lchown(path, uid, gid)
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        for name in dirnames + filenames:
            os.lchown(os.path.join(dirpath, name), uid, gid)


def _own(path: Path, uid: int, gid: int, mode: int) -> None:
    """Make `path` private to the user: skips the walk when it is already."""
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        raise OSError(f"{path} is a symlink: it could point outside the agent's folder")
    if st.st_uid != uid:
        _walk_owner(path, uid, gid)
    if path.is_dir() and not path.is_symlink():
        os.chmod(path, mode)


def _share(path: Path) -> None:
    """A shared folder every agent user can write into; existing files get the group too."""
    if path.is_symlink():
        raise OSError(f"{path} is a symlink: it could point outside the shared area")
    path.mkdir(parents=True, exist_ok=True)
    if os.lstat(path).st_gid != SHARED_GID:
        os.lchown(path, -1, SHARED_GID)
        for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
            for name in dirnames + filenames:
                p = os.path.join(dirpath, name)
                os.lchown(p, -1, SHARED_GID)
                if not os.path.islink(p):
                    os.chmod(p, os.lstat(p).st_mode | stat.S_IRGRP | stat.S_IWGRP |
                             (stat.S_IXGRP if os.path.isdir(p) else 0))
    os.chmod(path, 0o2770)


def apply(configs: dict[str, AgentConfig], root: Path) -> bool:
    """Switch the isolation on for these agents (name -> config, in manifest order). True when it is on.

    Sets `run_as` on every config only when every step worked.
    """
    if len(configs) < 2:
        return False
    if not can_isolate():
        logger.warning("Isolation is OFF: this container hosts %d agents but is not running as root, so an agent's "
                       "shell can read a sibling's files. Run it as root (the image's default) to turn it on.",
                       len(configs))
        return False
    root = Path(root).resolve()
    users: dict[str, RunAs] = {}
    try:
        for i, (name, cfg) in enumerate(configs.items()):
            uid = FIRST_UID + i
            ctx = (Path(cfg.repo_root) / cfg.context_dir).resolve()
            home = ctx / ".home"
            users[name] = RunAs(uid=uid, gid=SHARED_GID, groups=(SHARED_GID,), home=str(home))
            ctx.mkdir(parents=True, exist_ok=True)
            home.mkdir(exist_ok=True)
            if ctx == root:
                for item in PRIVATE_NAMES:
                    if (ctx / item).exists() or (ctx / item).is_symlink():
                        _own(ctx / item, uid, SHARED_GID, 0o700)
            else:
                _own(ctx, uid, SHARED_GID, 0o700)
            _own(home, uid, SHARED_GID, 0o700)
        # The root is the shared area (and holds the default agent's private folders): readable, not writable.
        # Its owner stays the operator's: an agent user only needs to enter it.
        mode = stat.S_IMODE(os.lstat(root).st_mode) | 0o755
        os.chmod(root, mode)
        logger.info("Isolation: container root %s is now mode %o (agent users must be able to enter it).", root, mode)
        for item in SHARED_WRITABLE:
            _share(root / item)
    except OSError as exc:
        logger.error("Isolation is OFF: could not set it up (%s). The usual cause is a bind-mounted context/ "
                     "volume that refuses chown (NFS root squash, some macOS and Windows mounts). Agents can read "
                     "each other's files through the shell.", exc)
        return False
    for name, cfg in configs.items():
        cfg.run_as = users[name]
    logger.info("Isolation is on: each of %d agents runs its shell as its own user (uids from %d).",
                len(configs), FIRST_UID)
    return True
