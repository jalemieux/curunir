"""Shared SQLite helpers for the stores (schedules, CRM, portfolio, usage)."""

import logging
import sqlite3

log = logging.getLogger(__name__)


def connect(path: str, *, readonly: bool = False, pragmas: tuple[str, ...] = ()) -> sqlite3.Connection:
    """Open a connection with ``sqlite3.Row`` rows.

    ``readonly=True`` uses a URI mode=ro handle so a stray write raises
    sqlite3.OperationalError instead of mutating the store. Otherwise each of
    ``pragmas`` (for example ``"journal_mode = WAL"``) is applied.
    """
    if readonly:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    else:
        con = sqlite3.connect(path)
        for pragma in pragmas:
            con.execute(f"PRAGMA {pragma}")
    con.row_factory = sqlite3.Row
    return con


def add_missing_columns(con: sqlite3.Connection, table: str, columns: tuple[tuple[str, str], ...]) -> None:
    """Add each ``(name, declaration)`` column the table lacks. Safe to repeat.

    CREATE TABLE IF NOT EXISTS never alters an existing table, so a column
    added to a schema later needs this on open. ``table`` and ``columns`` must
    be code constants, never user input.
    """
    existing = {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
    for name, decl in columns:
        if name not in existing:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
            log.info("%s: added column %s", table, name)
