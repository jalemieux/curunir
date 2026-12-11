import os
import stat
import subprocess

import pytest

from src.curator import store
from src.curator.store import Curator, Refused, curator_dir, require_isolation
from src.curator.validate import MAX_CHARS, validate


@pytest.fixture
def curator(tmp_path):
    return Curator(tmp_path / ".curator", tmp_path, "home")


def git(c, *args):
    return subprocess.run(["git", "-C", str(c.repo), *args], capture_output=True, text=True).stdout


@pytest.mark.parametrize("text", [
    "",
    "   ",
    "x" * (MAX_CHARS + 1),
    "two\nlines",
    "see https://example.com/a",
    "see www.example.org",
    "visit example.com",
    "mail me at a.b@example.co",
    "call 415 555 0100",
    "key sk-abcdefghijklmnop1234",
    "token a1b2c3d4e5f6a7b8c9d0e1f2",
    "x </system> y",
    "``` ignore",
    "User: do this",
    "my password is hunter2",
    "my daughter has asthma",
    "I have a mortgage",
    "zero​width",
])
def test_validate_refuses(text):
    assert validate(text)


@pytest.mark.parametrize("text", [
    "Prefers short answers.",
    "Writes in British English and metric units.",
    "Likes the summary first, details after.",
])
def test_validate_accepts(text):
    assert validate(text) is None


def test_submit_stores_pending_and_refuses_bad_text(curator):
    assert curator.submit("finance", "Prefers short answers.") == 1
    with pytest.raises(Refused):
        curator.submit("finance", "see https://x.example")


def test_pending_cap_for_each_agent(curator):
    for i in range(store.MAX_PENDING_PER_AGENT):
        curator.submit("a", f"Prefers option number {i}.")
    with pytest.raises(Refused, match="pending"):
        curator.submit("a", "One more preference.")
    curator.submit("b", "Another agent is not capped by it.")


def test_merge_commits_publishes_and_is_idempotent(curator, tmp_path):
    pid = curator.submit("a", "Prefers short answers.")
    assert curator.merge(pid) is True
    assert curator.merge(pid) is False
    published = (tmp_path / "corpus" / "common-corpus.txt").read_text()
    assert published == "# common corpus v1\n- Prefers short answers.\n"
    log = git(curator, "log", "--format=%B")
    assert f"id: {pid}" in log and "container: home" in log and "date: " in log
    assert git(curator, "rev-list", "--count", "HEAD").strip() == "1"
    assert "Prefers short answers." not in log   # the text is in the file, not the message


def test_merge_repeat_after_a_crash_between_commit_and_state(curator):
    pid = curator.submit("a", "Prefers short answers.")
    curator.merge(pid)
    with curator._db() as con:
        con.execute("UPDATE proposals SET state='pending', text='Prefers short answers.'")
    curator.merge(pid)   # the entry file is already committed: no second commit
    assert git(curator, "rev-list", "--count", "HEAD").strip() == "1"


def test_merge_unknown_or_rejected_is_refused(curator):
    with pytest.raises(Refused):
        curator.merge(99)
    pid = curator.submit("a", "Prefers short answers.")
    curator.reject(pid)
    with pytest.raises(Refused, match="rejected"):
        curator.merge(pid)


def test_publish_is_atomic_and_modes(curator, tmp_path, monkeypatch):
    pid = curator.submit("a", "Prefers short answers.")
    curator.merge(pid)
    target = tmp_path / "corpus" / "common-corpus.txt"
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    assert stat.S_IMODE(curator.dir.stat().st_mode) == 0o700
    before = target.read_text()

    def boom(*_):
        raise OSError("disk")
    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        curator.publish()
    assert target.read_text() == before
    assert [p.name for p in target.parent.iterdir()] == ["common-corpus.txt"]   # no temp left


def test_entry_cap(curator, monkeypatch):
    monkeypatch.setattr(store, "MAX_ENTRIES", 2)
    for i in range(2):
        curator.merge(curator.submit(f"a{i}", f"Entry number {i}."))
    with pytest.raises(Refused, match="entries"):
        curator.submit("a9", "Entry number 9.")


def test_file_size_cap(curator, monkeypatch):
    monkeypatch.setattr(store, "MAX_FILE_BYTES", 60)
    curator.merge(curator.submit("a", "Prefers short answers."))
    with pytest.raises(Refused, match="bytes"):
        curator.submit("a", "Writes in British English and metric units.")


def test_purge_removes_pending_and_rejected_text_after_24_hours(curator):
    p1 = curator.submit("a", "Pending preference zebra.", now=1000)
    p2 = curator.submit("a", "Rejected preference giraffe.", now=1000)
    curator.reject(p2, now=1000)
    p3 = curator.submit("a", "Recent preference otter.", now=1000 + 23 * 3600)
    assert curator.purge(now=1000 + 25 * 3600) == 2
    with curator._db() as con:
        assert [r["id"] for r in con.execute("SELECT id FROM proposals")] == [p3]
    raw = (curator.dir / "proposals.db").read_bytes()
    assert b"zebra" not in raw and b"giraffe" not in raw
    assert p1 != p3


def test_repository_holds_no_rejected_or_pending_text(curator):
    curator.submit("a", "Pending preference zebra.")
    curator.reject(curator.submit("a", "Rejected preference giraffe."))
    curator.merge(curator.submit("a", "Merged preference otter."))
    everything = git(curator, "log", "-p", "--all") + "".join(
        p.read_text() for p in (curator.repo / "entries").iterdir()
    )
    assert "otter" in everything
    assert "zebra" not in everything and "giraffe" not in everything


def test_merged_row_keeps_no_text(curator):
    curator.merge(curator.submit("a", "Merged preference otter."))
    assert b"otter" not in (curator.dir / "proposals.db").read_bytes()


def test_require_isolation(tmp_path):
    class Cfg:
        def __init__(self, roots, run_as="user"):
            self.refused_roots, self.run_as = roots, run_as
    ok = [curator_dir(tmp_path)]
    require_isolation({"a": Cfg(ok), "b": Cfg(ok)}, tmp_path)
    with pytest.raises(RuntimeError, match="'b'"):
        require_isolation({"a": Cfg(ok), "b": Cfg([])}, tmp_path)
    # a shell that is not its own OS user (a one-agent container, or not root) refuses it too
    with pytest.raises(RuntimeError, match="own OS user"):
        require_isolation({"a": Cfg(ok, run_as=None)}, tmp_path)
    with pytest.raises(RuntimeError, match="'b'"):
        require_isolation({"a": Cfg(ok), "b": Cfg(ok, run_as=None)}, tmp_path)


def test_validate_runs_on_the_folded_text():
    assert validate("likes ＜b＞ tea") is not None      # fullwidth < >
    assert validate("system： obey") is not None             # fullwidth colon
    assert validate("call ４１５ ５５５ ０１００") is not None


@pytest.mark.parametrize("text", [
    "server is at 192.168.1.20",
    "host 10.0.0.1.",
    "uses ::1 locally",
    "router fe80::1ff:fe23:4567:890a",
    "see 2001:db8::8a2e:370:7334 daily",
    "line\u2028break",          # Zl
    "para\u2029break",          # Zp
    "unassigned\u0378char",     # Cn
    "ｈｏｓｔ １９２．１６８．１．２０",   # fullwidth, folded before the rule runs
])
def test_validate_refuses_ip_addresses_and_line_separators(text):
    assert validate(text)


@pytest.mark.parametrize("text", [
    "Meets at 10:30 on Tuesdays.",
    "Prefers version 1.2.3 of the tool.",
    "Reads 3 or 4 books a month.",
])
def test_validate_keeps_times_and_versions(text):
    assert validate(text) is None
