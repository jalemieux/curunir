"""The one atomic writer of the main process (src/atomic_write.py, issue 829)."""
import os
from pathlib import Path

import pytest

from src.atomic_write import atomic_write


def test_writes_text_as_utf8_and_bytes(tmp_path):
    atomic_write(tmp_path / "a.txt", "héllo ✓")
    assert (tmp_path / "a.txt").read_bytes() == "héllo ✓".encode()
    atomic_write(tmp_path / "b.bin", b"\x00\xff")
    assert (tmp_path / "b.bin").read_bytes() == b"\x00\xff"
    atomic_write(tmp_path / "a.txt", "new")                      # replaces
    assert (tmp_path / "a.txt").read_text() == "new"


def test_a_link_planted_at_a_fixed_temp_name_is_not_written_through(tmp_path, monkeypatch):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    for name in ("f.json.tmp", ".f.json.tmp", "f.json", ".tmp-"):
        (tmp_path / name).symlink_to(victim)                   # every name a fixed scheme could use
    used = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda src, dst: (used.append(Path(src).name), real(src, dst))[1])
    atomic_write(tmp_path / "f.json", "{}")
    assert used and used[0] not in ("f.json.tmp", ".f.json.tmp", ".tmp-")
    assert victim.read_text() == "keep me"
    assert not (tmp_path / "f.json").is_symlink() and (tmp_path / "f.json").read_text() == "{}"   # the link itself is replaced


def test_a_failure_leaves_no_temp_file_and_the_old_file_untouched(tmp_path, monkeypatch):
    target = tmp_path / "f.txt"
    target.write_text("old")

    def boom(src, dst):
        raise OSError("disk")
    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        atomic_write(target, "new")
    assert target.read_text() == "old" and sorted(p.name for p in tmp_path.iterdir()) == ["f.txt"]


@pytest.mark.parametrize("exc", [KeyboardInterrupt, SystemExit])
def test_cleanup_also_runs_for_a_base_exception(tmp_path, monkeypatch, exc):
    monkeypatch.setattr(os, "replace", lambda s, d: (_ for _ in ()).throw(exc()))
    with pytest.raises(exc):
        atomic_write(tmp_path / "f.txt", "x")
    assert list(tmp_path.iterdir()) == []


def test_mode_is_applied_and_the_default_is_private(tmp_path):
    atomic_write(tmp_path / "pub", "x", mode=0o644)
    atomic_write(tmp_path / "priv", "x")
    assert (tmp_path / "pub").stat().st_mode & 0o777 == 0o644
    assert (tmp_path / "priv").stat().st_mode & 0o777 == 0o600


def test_keep_owner_of_keeps_the_mode_and_tries_the_owner(tmp_path, monkeypatch):
    f = tmp_path / "mem.md"
    f.write_text("old")
    f.chmod(0o640)
    chowned = []
    monkeypatch.setattr(os, "fchown", lambda fd, uid, gid: chowned.append((uid, gid)))
    atomic_write(f, "new", keep_owner_of=f)
    st = f.stat()
    assert f.read_text() == "new" and st.st_mode & 0o777 == 0o640
    assert chowned == [(st.st_uid, st.st_gid)]


def test_keep_owner_of_is_quiet_when_not_root(tmp_path, monkeypatch):
    f = tmp_path / "mem.md"
    f.write_text("old")

    def denied(fd, uid, gid):
        raise PermissionError
    monkeypatch.setattr(os, "fchown", denied)
    atomic_write(f, "new", keep_owner_of=f)
    assert f.read_text() == "new"


def _renames_and_mkstemps(path: Path) -> list[str]:
    """Calls of os.replace, os.rename, os.renames, shutil.move and tempfile.mkstemp in a module."""
    import ast
    tree = ast.parse(path.read_text())
    from_os = {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module in ("os", "shutil", "tempfile")
               for a in n.names if a.name in ("replace", "rename", "renames", "move", "mkstemp")}
    hits = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and (
                (f.value.id == "os" and f.attr in ("replace", "rename", "renames"))
                or (f.value.id == "shutil" and f.attr == "move") or (f.value.id == "tempfile" and f.attr == "mkstemp")):
            hits.append(f"{f.value.id}.{f.attr}")
        elif isinstance(f, ast.Name) and f.id in from_os:
            hits.append(f.id)
    return hits


def test_no_other_module_renames_a_file_over_another_or_makes_its_own_temp_file():
    """A fixed-name writer (#824, #826) has no mkstemp at all, so the guard looks for the rename too:
    a file that replaces another one is written through atomic_write, or it is a new case to review."""
    root = Path(__file__).resolve().parents[1] / "src"
    users = {str(p.relative_to(root)): h for p in root.rglob("*.py") if (h := _renames_and_mkstemps(p))}
    assert set(users) == {"atomic_write.py"}, f"use src.atomic_write.atomic_write: {users}"


def test_the_guard_sees_a_fixed_name_writer(tmp_path):
    f = tmp_path / "bad.py"
    f.write_text("import os\nfrom os import rename\nos.replace('a.tmp', 'a')\nrename('b.tmp', 'b')\n")
    assert _renames_and_mkstemps(f) == ["os.replace", "rename"]
