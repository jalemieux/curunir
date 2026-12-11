"""Proposals table, merged-entries repository and the published file."""

import asyncio
import hashlib
import logging
import os
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from src import sqlite_util
from src.curator.validate import MAX_FILE_BYTES, validate

logger = logging.getLogger(__name__)

PENDING, CONFIRMED, MERGED, REJECTED = "pending", "confirmed", "merged", "rejected"
ADD, RETIRE = "add", "retire"      # the two kinds of proposal
RETENTION_SECONDS = 24 * 3600     # pending, confirmed-but-unmerged and rejected text is purged after this
MAX_PENDING_PER_AGENT = 10
MAX_ENTRIES = 100
PUBLISHED_NAME = "common-corpus.txt"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent TEXT NOT NULL,
    text TEXT NOT NULL,
    state TEXT NOT NULL,
    created REAL NOT NULL,
    decided REAL,
    confirmed_sha TEXT,
    kind TEXT NOT NULL DEFAULT 'add',
    entry_id INTEGER,
    session_id TEXT NOT NULL DEFAULT ''
)
"""


class Refused(ValueError):
    """A proposal that may not be stored or merged; the message says why."""


def curator_dir(root: Path) -> Path:
    """The curator's private directory under the container root."""
    return Path(root) / ".curator"


def require_isolation(configs: dict, root: Path) -> None:
    """Refuse to start the curator unless isolation is on for every agent.

    Two parts: every agent's fs tools refuse the curator directory, and every
    agent's shell runs as its own OS user (``run_as``). A one-agent container
    never has ``run_as``, so it cannot run the curator.
    """
    open_agents = [n for n, c in configs.items() if curator_dir(root) not in c.refused_roots]
    if open_agents:
        raise RuntimeError(
            f"curator: the fs gate does not refuse the curator directory for {open_agents}"
        )
    shared_shell = [n for n, c in configs.items() if c.run_as is None]
    if shared_shell:
        raise RuntimeError(
            f"curator: the shell of {shared_shell} does not run as its own OS user "
            "(isolation is off: one agent, or not root), so it could read the curator's directory"
        )


class Curator:
    """One instance's corpus. Methods block: call them with ``asyncio.to_thread``."""

    def __init__(self, directory: Path, shared_dir: Path, container: str):
        self.dir = Path(directory)
        self.repo = self.dir / "repo"
        self.published = Path(shared_dir) / "corpus" / PUBLISHED_NAME
        self.container = container
        self._lock = threading.Lock()
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.dir.chmod(0o700)
        self.published.parent.mkdir(parents=True, exist_ok=True)
        self.published.parent.chmod(0o755)
        (self.repo / "entries").mkdir(parents=True, exist_ok=True)
        if not (self.repo / ".git").exists():
            self._git("init", "-q")
        with self._db() as con:
            con.execute(_SCHEMA)
            have = {r["name"] for r in con.execute("PRAGMA table_info(proposals)")}
            if "confirmed_sha" not in have:
                con.execute("ALTER TABLE proposals ADD COLUMN confirmed_sha TEXT")   # a store from before confirm()
            if "kind" not in have:   # a store from before retire
                con.execute("ALTER TABLE proposals ADD COLUMN kind TEXT NOT NULL DEFAULT 'add'")
                con.execute("ALTER TABLE proposals ADD COLUMN entry_id INTEGER")
            if "session_id" not in have:
                con.execute("ALTER TABLE proposals ADD COLUMN session_id TEXT NOT NULL DEFAULT ''")
        self.publish()   # a file by hand-edited history or a lost file is rebuilt at start

    # -- storage ----------------------------------------------------------

    def _db(self):
        # secure_delete: purged text is overwritten, not left in free pages.
        con = sqlite_util.connect(str(self.dir / "proposals.db"), pragmas=("secure_delete = ON",))
        return _Closing(con)

    def _git(self, *args: str) -> str:
        env = {
            "PATH": os.environ.get("PATH", ""), "HOME": str(self.dir),
            "GIT_AUTHOR_NAME": "curator", "GIT_AUTHOR_EMAIL": "curator@localhost",
            "GIT_COMMITTER_NAME": "curator", "GIT_COMMITTER_EMAIL": "curator@localhost",
        }
        done = subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "-C", str(self.repo), *args],
            capture_output=True, text=True, env=env, timeout=30, check=False,
        )
        if done.returncode:
            raise RuntimeError(f"git {args[0]} failed: {done.stderr.strip()}")
        return done.stdout

    def _entries(self) -> dict[int, str]:
        out = {}
        for f in (self.repo / "entries").iterdir():
            out[int(f.name)] = f.read_text()
        return dict(sorted(out.items()))

    # -- proposals --------------------------------------------------------

    def _check_caps(self, new_text: str, entries: dict[int, str]) -> None:
        if len(entries) + 1 > MAX_ENTRIES:
            raise Refused(f"the corpus already holds {MAX_ENTRIES} entries")
        if len(_render(1, {**entries, 0: new_text}).encode()) > MAX_FILE_BYTES:
            raise Refused(f"the corpus would pass {MAX_FILE_BYTES} bytes")

    def submit(self, agent: str, text: str, now: float | None = None, session_id: str = "") -> int:
        """Store a pending proposal and return its id, or raise ``Refused``.

        ``session_id`` is the conversation it was proposed in, so its card can be sent again there."""
        text = text.strip()
        problem = validate(text)
        if problem:
            raise Refused(problem)
        with self._lock, self._db() as con:
            pending = con.execute(
                "SELECT COUNT(*) FROM proposals WHERE agent=? AND state=?", (agent, PENDING)
            ).fetchone()[0]
            if pending >= MAX_PENDING_PER_AGENT:
                raise Refused(f"{agent} already has {MAX_PENDING_PER_AGENT} pending proposals")
            self._check_caps(text, self._entries())
            cur = con.execute(
                "INSERT INTO proposals (agent, text, state, created, session_id) VALUES (?, ?, ?, ?, ?)",
                (agent, text, PENDING, time.time() if now is None else now, session_id),
            )
            return cur.lastrowid

    def submit_retire(self, agent: str, entry_id: int, now: float | None = None) -> int:
        """Store a pending proposal to retire entry ``entry_id`` and return its id.

        The proposal's text is the entry's current wording, so the user confirms
        what is removed, byte for byte, the same way as an addition. Raises
        ``Refused`` when there is no such entry.
        """
        with self._lock, self._db() as con:
            text = self._entries().get(entry_id)
            if text is None:
                raise Refused(f"no entry {entry_id}")
            pending = con.execute(
                "SELECT COUNT(*) FROM proposals WHERE agent=? AND state=?", (agent, PENDING)
            ).fetchone()[0]
            if pending >= MAX_PENDING_PER_AGENT:
                raise Refused(f"{agent} already has {MAX_PENDING_PER_AGENT} pending proposals")
            cur = con.execute(
                "INSERT INTO proposals (agent, text, state, created, kind, entry_id) VALUES (?, ?, ?, ?, ?, ?)",
                (agent, text, PENDING, time.time() if now is None else now, RETIRE, entry_id),
            )
            return cur.lastrowid

    def get(self, proposal_id: int) -> dict | None:
        """``{agent, text, state, kind}`` of a proposal, or None when there is none."""
        with self._db() as con:
            row = con.execute("SELECT agent, text, state, kind FROM proposals WHERE id=?", (proposal_id,)).fetchone()
        return dict(row) if row else None

    def pending_for(self, agent: str, session_id: str, now: float | None = None) -> list[dict]:
        """``{proposal_id, text}`` of this agent's proposals from this conversation still waiting for the user.
        Only additions: a retire has no session, and an empty session id matches nothing."""
        cutoff = (time.time() if now is None else now) - RETENTION_SECONDS
        with self._db() as con:
            rows = con.execute(
                "SELECT id, text FROM proposals WHERE agent=? AND session_id=? AND session_id!='' AND kind=? "
                "AND state=? AND created>=? ORDER BY id",
                (agent, session_id, ADD, PENDING, cutoff),
            ).fetchall()
        return [{"proposal_id": r["id"], "text": r["text"]} for r in rows]

    def entry_texts(self) -> list[str]:
        """The merged entries, oldest first."""
        with self._lock:
            return list(self._entries().values())

    def reject(self, proposal_id: int, now: float | None = None) -> None:
        with self._lock, self._db() as con:
            con.execute(
                "UPDATE proposals SET state=?, confirmed_sha=NULL, decided=? WHERE id=? AND state IN (?, ?)",
                (REJECTED, time.time() if now is None else now, proposal_id, PENDING, CONFIRMED),
            )

    def confirm(self, proposal_id: int, text: str, now: float | None = None) -> None:
        """Record the user's approval of this exact wording.

        Only a pending proposal whose stored text equals ``text`` becomes
        ``confirmed``, with the SHA-256 of that text. ``merge`` refuses anything
        else, so the approval is enforced here, not by the caller's habit.
        Raises ``Refused`` for an unknown or non-pending proposal or a changed text.
        """
        with self._lock, self._db() as con:
            row = con.execute("SELECT text, state FROM proposals WHERE id=?", (proposal_id,)).fetchone()
            if row is None:
                raise Refused(f"no proposal {proposal_id}")
            if row["state"] != PENDING:
                raise Refused(f"proposal {proposal_id} is {row['state']}")
            if row["text"] != text:
                raise Refused("the wording changed")
            con.execute(
                "UPDATE proposals SET state=?, confirmed_sha=?, decided=? WHERE id=?",
                (CONFIRMED, _sha(text), time.time() if now is None else now, proposal_id),
            )

    def merge(self, proposal_id: int, now: float | None = None) -> bool:
        """Write the confirmed wording unchanged (or remove the entry, for a retire), commit it, publish.

        Returns False when the proposal was already merged (a repeat does
        nothing). Raises ``Refused`` for an unknown proposal, one the user has
        not confirmed, or one whose stored text no longer matches what was confirmed.
        """
        with self._lock, self._db() as con:
            row = con.execute("SELECT * FROM proposals WHERE id=?", (proposal_id,)).fetchone()
            if row is None:
                raise Refused(f"no proposal {proposal_id}")
            if row["state"] == MERGED:
                return False
            if row["state"] != CONFIRMED:
                raise Refused(f"proposal {proposal_id} is {row['state']}, not confirmed")
            if row["confirmed_sha"] != _sha(row["text"]):
                raise Refused(f"proposal {proposal_id} does not match what the user confirmed")
            entries = self._entries()
            when = datetime.fromtimestamp(time.time() if now is None else now, timezone.utc)
            note = f"id: {{}}\ndate: {when.isoformat()}\ncontainer: {self.container}"
            if row["kind"] == RETIRE:
                entry_id = row["entry_id"]
                if entry_id in entries:
                    if entries[entry_id] != row["text"]:
                        raise Refused(f"entry {entry_id} changed since it was proposed for retirement")
                    (self.repo / "entries" / str(entry_id)).unlink()
                    self._git("add", "-A", "entries")
                    self._git("commit", "-q", "-m", f"retire entry {entry_id}\n\n" + note.format(entry_id))
            elif proposal_id not in entries:
                self._check_caps(row["text"], entries)
                (self.repo / "entries" / str(proposal_id)).write_text(row["text"])
                self._git("add", "entries")
                self._git("commit", "-q", "-m", f"add entry {proposal_id}\n\n" + note.format(proposal_id))
            # Commit first, then state: a crash between them repeats harmlessly.
            con.execute(
                "UPDATE proposals SET state=?, text='', confirmed_sha=NULL, decided=? WHERE id=?",
                (MERGED, time.time() if now is None else now, proposal_id),
            )
            self.publish()
            return True

    # -- publishing and retention ------------------------------------------

    def publish(self) -> None:
        """Write the file to a temp name in its directory, then rename it."""
        version = int(self._git("rev-list", "--count", "HEAD")) if self._has_commits() else 0
        data = _render(version, self._entries())
        fd, tmp = tempfile.mkstemp(dir=self.published.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(data)
            os.chmod(tmp, 0o644)
            os.replace(tmp, self.published)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _has_commits(self) -> bool:
        try:
            self._git("rev-parse", "--verify", "-q", "HEAD")
            return True
        except RuntimeError:
            return False

    def purge(self, now: float | None = None) -> int:
        """Delete pending, confirmed-but-unmerged and rejected proposals older than the retention."""
        cutoff = (time.time() if now is None else now) - RETENTION_SECONDS
        with self._lock, self._db() as con:
            return con.execute(
                "DELETE FROM proposals WHERE state IN (?, ?, ?) AND created < ?",
                (PENDING, CONFIRMED, REJECTED, cutoff),
            ).rowcount


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _render(version: int, entries: dict[int, str]) -> str:
    return "".join([f"# common corpus v{version}\n", *(f"- {t}\n" for t in entries.values())])


class _Closing:
    """``with`` commits and closes the connection (sqlite3's own only commits)."""

    def __init__(self, con):
        self.con = con

    def __enter__(self):
        return self.con

    def __exit__(self, exc_type, *_):
        (self.con.rollback if exc_type else self.con.commit)()
        self.con.close()


async def purge_hourly(curator: Curator, interval: float = 3600) -> None:
    """Purge at start, then every ``interval`` seconds."""
    while True:
        try:
            count = await asyncio.to_thread(curator.purge)
            if count:
                logger.info("curator: purged %d expired proposals", count)
        except Exception:
            logger.exception("curator: purge failed")
        await asyncio.sleep(interval)
