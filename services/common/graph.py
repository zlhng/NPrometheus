"""Symbol graph (where-used, callers) in SQLite. Written by ingest, read by rag."""
import os
import sqlite3
from contextlib import closing

from . import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS symbols (
    repo TEXT, id TEXT, name TEXT, kind TEXT, file TEXT,
    start_line INTEGER, end_line INTEGER, container TEXT
);
CREATE TABLE IF NOT EXISTS edges (repo TEXT, src TEXT, dst TEXT, kind TEXT);
CREATE INDEX IF NOT EXISTS ix_sym_name ON symbols(name COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS ix_sym_id ON symbols(id);
CREATE INDEX IF NOT EXISTS ix_edge_dst ON edges(dst);
CREATE INDEX IF NOT EXISTS ix_edge_src ON edges(src);
"""


def _connect() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(config.GRAPH_DB), exist_ok=True)
    con = sqlite3.connect(config.GRAPH_DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(_SCHEMA)
    return con


def replace_repo(repo: str, symbols: list[dict], edges: list[dict]) -> None:
    with closing(_connect()) as con, con:
        con.execute("DELETE FROM symbols WHERE repo=?", (repo,))
        con.execute("DELETE FROM edges WHERE repo=?", (repo,))
        con.executemany(
            "INSERT INTO symbols VALUES (?,?,?,?,?,?,?,?)",
            [(repo, s["id"], s["name"], s["kind"], s["file"], s["startLine"], s["endLine"], s["container"])
             for s in symbols],
        )
        con.executemany(
            "INSERT INTO edges VALUES (?,?,?,?)",
            [(repo, e["from"], e["to"], e["kind"]) for e in edges],
        )


def find_symbols(name: str, limit: int = 10) -> list[dict]:
    """Match by full id, or by simple name / 'Class.Member' suffix."""
    simple = name.split("(")[0].split(".")[-1]
    with closing(_connect()) as con:
        rows = con.execute(
            "SELECT * FROM symbols WHERE id=? OR name=? COLLATE NOCASE LIMIT 200", (name, simple)
        ).fetchall()
    out = [dict(r) for r in rows]
    if "." in name:  # qualified: keep only ids containing the qualifier
        qualified = [s for s in out if name.lower() in s["id"].lower()]
        out = qualified or out
    return out[:limit]


def _neighbours(symbol_id: str, incoming: bool, limit: int) -> list[dict]:
    a, b = ("dst", "src") if incoming else ("src", "dst")
    with closing(_connect()) as con:
        rows = con.execute(
            f"""SELECT e.kind AS edge, e.{b} AS id, s.kind, s.file, s.start_line, s.end_line
                FROM edges e LEFT JOIN symbols s ON s.id = e.{b} AND s.repo = e.repo
                WHERE e.{a}=? ORDER BY e.kind, e.{b} LIMIT ?""",
            (symbol_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def used_by(symbol_id: str, limit: int = 50) -> list[dict]:
    """Callers, referencing members and derived types of a symbol."""
    return _neighbours(symbol_id, True, limit)


def uses(symbol_id: str, limit: int = 50) -> list[dict]:
    """What a symbol calls / references / inherits from."""
    return _neighbours(symbol_id, False, limit)
