"""write and edit when isolation is on: only the agent's own folders (issue 759)."""
import pytest

from src.config import AgentConfig, RunAs
from src.tools.fs_tools import exec_edit, exec_write

RUN_AS = RunAs(uid=20001, gid=19999, groups=(19999,))


@pytest.fixture(autouse=True)
def private_tmp(tmp_path, monkeypatch):
    """pytest's tmp_path is under /tmp; the real temp folder is allowed, so point it elsewhere."""
    import tempfile
    t = tmp_path / "systmp"
    t.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(t))
    return t


def cfg(tmp_path, *, default=False, isolated=True, legacy=False):
    shared = tmp_path / "root"
    ctx = shared if legacy else shared / "agents" / "a"
    for d in (ctx, shared / "workspace", shared / "uploads", shared / "corpus", tmp_path / "att"):
        d.mkdir(parents=True, exist_ok=True)
    return AgentConfig(
        repo_root=tmp_path, context_dir=ctx, shared_dir=shared, is_default=default,
        attachment_dir=str(tmp_path / "att"), run_as=RUN_AS if isolated else None,
    )


def write(c, path):
    return exec_write({"file_path": str(path), "content": "x"}, c)


@pytest.mark.parametrize("rel", ["src/tools/fs_tools.py", "run.py", "root/corpus/common-corpus.txt",
                                 "root/.curator/repo/x", "root/profile.md", "root/agents/b/memory/x"])
def test_refused_outside_the_allowed_folders(tmp_path, rel):
    c = cfg(tmp_path)
    assert "outside the folders" in write(c, tmp_path / rel)
    assert not (tmp_path / rel).exists()


def test_absolute_path_and_dotdot_and_symlink_are_refused(tmp_path):
    c = cfg(tmp_path)
    assert "outside" in exec_write({"file_path": "/etc/cron.d/x", "content": "x"}, c)
    assert "outside" in write(c, tmp_path / "root/workspace/../../run.py")
    (tmp_path / "root/workspace/link").symlink_to(tmp_path / "src")
    (tmp_path / "src").mkdir()
    assert "outside" in write(c, tmp_path / "root/workspace/link/evil.py")
    assert not (tmp_path / "src/evil.py").exists()


@pytest.mark.parametrize("rel", ["root/agents/a/memory/n.md", "root/agents/a/skills/s/SKILL.md",
                                 "root/workspace/generated/r.md", "root/uploads/u.txt", "att/t.txt"])
def test_allowed_folders(tmp_path, rel):
    assert write(cfg(tmp_path), tmp_path / rel).startswith("Wrote")


def test_temp_folder_is_allowed(tmp_path, private_tmp):
    assert write(cfg(tmp_path), private_tmp / "f").startswith("Wrote")


def test_only_the_default_agent_writes_profile(tmp_path):
    assert write(cfg(tmp_path, default=True), tmp_path / "root/profile.md").startswith("Wrote")
    assert "Error" in write(cfg(tmp_path, default=False), tmp_path / "root/profile.md")


def test_edit_is_gated_too(tmp_path):
    c = cfg(tmp_path)
    (tmp_path / "run.py").write_text("old")
    out = exec_edit({"file_path": str(tmp_path / "run.py"), "old_string": "old", "new_string": "new"}, c)
    assert "outside the folders" in out and (tmp_path / "run.py").read_text() == "old"
    f = tmp_path / "root/workspace/e.txt"
    f.write_text("old")
    assert exec_edit({"file_path": str(f), "old_string": "old", "new_string": "new"}, c).startswith("Replaced")


def test_legacy_agent_at_the_root_may_write_only_its_private_names(tmp_path):
    c = cfg(tmp_path, default=True, legacy=True)
    assert write(c, tmp_path / "root/memory/n.md").startswith("Wrote")
    assert write(c, tmp_path / "root/identity.md").startswith("Wrote")
    assert "Error" in write(c, tmp_path / "root/corpus/common-corpus.txt")
    assert "Error" in write(c, tmp_path / "root/.curator/x")
    assert "Error" in write(c, tmp_path / "root/.ws-token")


def test_isolation_off_changes_nothing(tmp_path):
    c = cfg(tmp_path, isolated=False)
    assert write(c, tmp_path / "run.py").startswith("Wrote")


def test_a_swap_after_the_early_check_still_cannot_escape(tmp_path, monkeypatch):
    """The early check is skipped, as if a link were swapped in just after it passed."""
    from src.tools import fs_tools
    monkeypatch.setattr(fs_tools, "_write_refusal", lambda *a: None)
    c = cfg(tmp_path)
    outside = tmp_path / "src"
    outside.mkdir()
    (outside / "victim.py").write_text("keep")
    (tmp_path / "root/workspace/dirlink").symlink_to(outside)
    (tmp_path / "root/workspace/filelink").symlink_to(outside / "victim.py")

    assert "outside the folders" in write(c, tmp_path / "root/workspace/dirlink/new.py")
    assert not (outside / "new.py").exists()
    assert write(c, tmp_path / "root/workspace/filelink").startswith("Error")
    assert (outside / "victim.py").read_text() == "keep"
    e = exec_edit({"file_path": str(tmp_path / "root/workspace/dirlink/victim.py"),
                   "old_string": "keep", "new_string": "gone"}, c)
    assert "outside the folders" in e and (outside / "victim.py").read_text() == "keep"
    e = exec_edit({"file_path": str(tmp_path / "root/workspace/filelink"),
                   "old_string": "keep", "new_string": "gone"}, c)
    assert e.startswith("Error") and (outside / "victim.py").read_text() == "keep"


def test_edit_with_no_match_leaves_the_file_alone(tmp_path):
    f = tmp_path / "root/workspace/e.txt"
    c = cfg(tmp_path)
    f.write_text("abc")
    assert "not found" in exec_edit({"file_path": str(f), "old_string": "zzz", "new_string": "y"}, c)
    assert f.read_text() == "abc"


def test_new_parent_folders_are_made_only_inside_the_roots(tmp_path, monkeypatch):
    from src.tools import fs_tools
    c = cfg(tmp_path)
    assert write(c, tmp_path / "root/workspace/a/b/c.txt").startswith("Wrote")
    monkeypatch.setattr(fs_tools, "_write_refusal", lambda *a: None)
    assert "outside the folders" in write(c, tmp_path / "newdir/sub/f.txt")
    assert not (tmp_path / "newdir").exists()
    (tmp_path / "root/workspace/dirlink").symlink_to(tmp_path)
    assert "outside the folders" in write(c, tmp_path / "root/workspace/dirlink/made/f.txt")
    assert not (tmp_path / "made").exists()


def test_a_pipe_is_not_opened_for_writing(tmp_path, monkeypatch):
    import os
    from src.tools import fs_tools
    c = cfg(tmp_path)
    fifo = tmp_path / "root/workspace/fifo"
    os.mkfifo(fifo)
    monkeypatch.setattr(fs_tools, "_write_refusal", lambda *a: None)
    # O_NONBLOCK keeps a bad open from hanging the test; the tool itself must refuse.
    monkeypatch.setattr(os, "O_CREAT", os.O_CREAT | os.O_NONBLOCK)
    reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)   # so the write-open would succeed
    try:
        assert "not a regular file" in write(c, fifo)
    finally:
        os.close(reader)


def test_swapping_a_name_between_file_and_link_in_a_loop_never_escapes(tmp_path):
    import os
    import threading
    c = cfg(tmp_path)
    outside = tmp_path / "src"
    outside.mkdir()
    victim = outside / "worker.py"
    victim.write_text("keep")
    name = tmp_path / "root/workspace/a"
    stop = threading.Event()

    def swap():
        while not stop.is_set():
            for make in (lambda: name.write_text("x"), lambda: name.symlink_to(victim)):
                try:
                    name.unlink()
                except FileNotFoundError:
                    pass
                try:
                    make()
                except OSError:
                    pass

    t = threading.Thread(target=swap)
    t.start()
    try:
        for _ in range(3000):
            write(c, name)
            exec_edit({"file_path": str(name), "old_string": "x", "new_string": "y"}, c)
    finally:
        stop.set()
        t.join()
    assert victim.read_text() == "keep"
