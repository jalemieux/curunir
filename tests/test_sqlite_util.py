import sqlite3

import pytest

from src.sqlite_util import add_missing_columns, connect


def test_connect_applies_pragmas_and_row_factory(tmp_path):
    con = connect(str(tmp_path / "a.db"), pragmas=("journal_mode = WAL",))
    assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    con.execute("CREATE TABLE t (x)")
    con.execute("INSERT INTO t VALUES (1)")
    con.commit()
    assert con.execute("SELECT x FROM t").fetchone()["x"] == 1


def test_connect_readonly_rejects_writes(tmp_path):
    path = str(tmp_path / "a.db")
    connect(path).execute("CREATE TABLE t (x)")
    with pytest.raises(sqlite3.OperationalError):
        connect(path, readonly=True).execute("INSERT INTO t VALUES (1)")


def test_add_missing_columns_adds_once(tmp_path):
    con = connect(str(tmp_path / "a.db"))
    con.execute("CREATE TABLE t (x)")
    for _ in range(2):
        add_missing_columns(con, "t", (("y", "TEXT"),))
    assert [r["name"] for r in con.execute("PRAGMA table_info(t)")] == ["x", "y"]
