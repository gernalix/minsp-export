from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path


def search(db_path: Path, query: str, limit: int = 25) -> list[dict[str, str]] | None:
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='search_index'").fetchone()
        if sql is None:
            return None
        is_fts = "VIRTUAL TABLE" in (sql["sql"] or "").upper()
        if is_fts:
            rows = conn.execute(
                """
                SELECT r.record_id,r.category,r.occurred_at,r.title,
                       snippet(search_index,3,'[',']',' … ',18) AS snippet
                FROM search_index JOIN records r USING(record_id)
                WHERE search_index MATCH ?
                ORDER BY bm25(search_index)
                LIMIT ?
                """,
                (query, limit),
            ).fetchall()
        else:
            like = f"%{query}%"
            rows = conn.execute(
                """
                SELECT r.record_id,r.category,r.occurred_at,r.title,
                       substr(r.body,1,300) AS snippet
                FROM records r
                WHERE r.title LIKE ? OR r.body LIKE ?
                LIMIT ?
                """,
                (like, like, limit),
            ).fetchall()
    return [dict(row) for row in rows]
