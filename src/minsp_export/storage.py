from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

DATABASE_NAME = "state.sqlite"


class ArchivePatientMismatch(ValueError):
    pass


SENSITIVE_QUERY_PARTS = ("token", "auth", "session", "code", "ticket", "key", "secret")
DIAGNOSTIC_URL_RE = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)


def utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def secure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:
        pass
    return path


def redact_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        redacted = []
        for key, value in parse_qsl(parts.query, keep_blank_values=True):
            if any(part in key.lower() for part in SENSITIVE_QUERY_PARTS):
                value = "<redacted>"
            redacted.append((key, value))
        return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1], parts.path, urlencode(redacted), ""))
    except ValueError:
        return ""


def redact_diagnostic(value: str | None) -> str | None:
    if value is None:
        return None
    return DIAGNOSTIC_URL_RE.sub(lambda match: redact_url(match.group()) or "<redacted URL>", value)


def public_error(value: str | None) -> str | None:
    if value is None:
        return None
    if value in {"TimeoutError", "Error", "ValueError", "OSError", "NavigationError"}:
        return value
    return "NavigationError"


def sanitize_observation(item: dict) -> dict:
    return {**item, "page_url": redact_url(item["page_url"]),
            "target_url": redact_url(item["target_url"]),
            "label": redact_diagnostic(item["label"])}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def contained_file(root: Path, relative: str, subtree: str) -> Path:
    path = Path(relative)
    if path.is_absolute() or len(path.parts) < 2 or path.parts[0] != subtree or ".." in path.parts:
        raise ValueError("file outside approved export directory")
    current = root
    for part in path.parts:
        current /= part
        if current.is_symlink():
            raise ValueError("symbolic link in export input")
    if not current.is_file():
        raise ValueError("export input is not a regular file")
    return current


class StateStore:
    def __init__(self, root: Path):
        if root.is_symlink():
            raise ValueError("symbolic link in export root")
        self.root = secure_dir(root)
        self.db_path = self.root / DATABASE_NAME
        for suffix in ("", "-wal", "-shm", "-journal"):
            if self.db_path.with_name(self.db_path.name + suffix).is_symlink():
                raise ValueError("symbolic link in export state")
        fd = os.open(self.db_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        self.conn = sqlite3.connect(self.db_path)
        try:
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self._init_schema()
            self._migrate_legacy_artifacts()
        except BaseException:
            self.conn.close()
            raise

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta(
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS pages(
                url TEXT PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'queued',
                depth INTEGER NOT NULL DEFAULT 0,
                tries INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                title TEXT,
                local_path TEXT,
                sha256 TEXT,
                updated_at TEXT NOT NULL,
                run_id TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_pages_run_status
                ON pages(run_id, status, depth);
            CREATE TABLE IF NOT EXISTS artifacts(
                sha256 TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                local_path TEXT NOT NULL,
                content_type TEXT,
                bytes INTEGER NOT NULL,
                first_seen_at TEXT NOT NULL,
                content BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS artifact_sources(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sha256 TEXT NOT NULL REFERENCES artifacts(sha256),
                source_url TEXT,
                captured_at TEXT NOT NULL,
                UNIQUE(sha256, source_url, captured_at)
            );
            CREATE TABLE IF NOT EXISTS runs(
                run_id TEXT PRIMARY KEY,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                pages_done INTEGER NOT NULL DEFAULT 0,
                errors INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS observations(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                page_url TEXT NOT NULL,
                kind TEXT NOT NULL,
                label TEXT NOT NULL DEFAULT '',
                target_url TEXT NOT NULL DEFAULT '',
                observed_at TEXT NOT NULL,
                UNIQUE(run_id,page_url,kind,label,target_url)
            );
            CREATE INDEX IF NOT EXISTS idx_observations_run_kind
                ON observations(run_id,kind);
            CREATE TABLE IF NOT EXISTS reports(
                run_id TEXT NOT NULL REFERENCES runs(run_id),
                kind TEXT NOT NULL,
                data TEXT NOT NULL,
                PRIMARY KEY (run_id, kind)
            );
            """
        )
        self.conn.commit()

    def _migrate_legacy_artifacts(self) -> None:
        columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(artifacts)")}
        if "content" in columns:
            return

        self.conn.execute("BEGIN IMMEDIATE")
        with self.conn:
            columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(artifacts)")}
            if "content" in columns:
                return
            self.conn.execute("ALTER TABLE artifacts ADD COLUMN content BLOB")
            rows = self.conn.execute("SELECT sha256,local_path,bytes FROM artifacts").fetchall()
            for row in rows:
                content = contained_file(self.root, row["local_path"], "raw").read_bytes()
                if len(content) != row["bytes"] or sha256_bytes(content) != row["sha256"]:
                    raise ValueError(f"legacy artifact failed integrity check: {row['sha256']}")
                self.conn.execute("UPDATE artifacts SET content=? WHERE sha256=?", (content, row["sha256"]))

    def close(self) -> None:
        self.conn.close()

    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str | None) -> None:
        if value is None:
            self.conn.execute("DELETE FROM meta WHERE key=?", (key,))
        else:
            self.conn.execute(
                "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
        self.conn.commit()

    def bind_patient(self, fingerprint: str, *, adopt_legacy: bool = False) -> None:
        self.conn.execute("BEGIN IMMEDIATE")
        with self.conn:
            owner = self.get_meta("archive_patient")
            if owner == fingerprint:
                return
            if owner:
                raise ArchivePatientMismatch("archive belongs to another MinSP patient")
            if not adopt_legacy and self.conn.execute("SELECT EXISTS(SELECT 1 FROM artifacts)").fetchone()[0]:
                raise ArchivePatientMismatch("legacy archive patient is unknown; use a new --output or explicitly adopt the archive")
            self.conn.execute("INSERT INTO meta(key,value) VALUES('archive_patient',?)", (fingerprint,))

    def begin_run(self, *, targeted_only: bool = False) -> tuple[str, bool]:
        active = self.get_meta("active_run_id")
        if active and not targeted_only:
            return active, True
        run_id = uuid.uuid4().hex
        now = utc_now()
        self.conn.execute("INSERT INTO runs(run_id,started_at) VALUES(?,?)", (run_id, now))
        if targeted_only:
            self.conn.commit()
            return run_id, False
        self.conn.execute(
            "UPDATE pages SET status='queued', tries=0, last_error=NULL, run_id=?, updated_at=?",
            (run_id, now),
        )
        self.conn.execute(
            "INSERT INTO meta(key,value) VALUES('active_run_id',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (run_id,),
        )
        self.conn.commit()
        return run_id, False

    def finish_run(self, run_id: str) -> None:
        counts = self.conn.execute(
            "SELECT SUM(status='done') AS done, SUM(status='error') AS errors FROM pages WHERE run_id=?",
            (run_id,),
        ).fetchone()
        self.conn.execute(
            "UPDATE runs SET finished_at=?, pages_done=?, errors=? WHERE run_id=?",
            (utc_now(), int(counts["done"] or 0), int(counts["errors"] or 0), run_id),
        )
        self.conn.execute("DELETE FROM meta WHERE key='active_run_id' AND value=?", (run_id,))
        self.conn.commit()

    def prepare_tab_repair(self, run_id: str, labels: list[str]) -> int:
        if not labels:
            return 0
        placeholders = ",".join("?" for _ in labels)
        rows = self.conn.execute(
            f"""
            SELECT DISTINCT page_url
            FROM observations
            WHERE run_id=? AND kind IN ('control:tab','tab_error')
              AND label IN ({placeholders})
            """,
            (run_id, *labels),
        ).fetchall()
        urls = [row["page_url"] for row in rows]
        if not urls:
            return 0
        now = utc_now()
        url_placeholders = ",".join("?" for _ in urls)
        updated = self.conn.execute(
            f"""
            UPDATE pages
            SET status='queued', tries=0, last_error=NULL, updated_at=?, run_id=?
            WHERE url IN ({url_placeholders})
            """,
            (now, run_id, *urls),
        ).rowcount
        if updated:
            self.conn.execute(
                "UPDATE runs SET finished_at=NULL, errors=0 WHERE run_id=?",
                (run_id,),
            )
            self.conn.execute(
                """
                INSERT INTO meta(key,value) VALUES('active_run_id',?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
                """,
                (run_id,),
            )
        self.conn.commit()
        return int(updated)

    def enqueue(self, url: str, depth: int, run_id: str) -> bool:
        now = utc_now()
        row = self.conn.execute("SELECT run_id,status FROM pages WHERE url=?", (url,)).fetchone()
        if row is None:
            self.conn.execute(
                "INSERT INTO pages(url,status,depth,tries,updated_at,run_id) VALUES(?, 'queued', ?, 0, ?, ?)",
                (url, depth, now, run_id),
            )
            self.conn.commit()
            return True
        if row["run_id"] != run_id:
            self.conn.execute(
                "UPDATE pages SET status='queued', depth=MIN(depth,?), tries=0, last_error=NULL, updated_at=?, run_id=? WHERE url=?",
                (depth, now, run_id, url),
            )
            self.conn.commit()
            return True
        return row["status"] in ("queued", "error")

    def pending(self, run_id: str, max_retries: int, limit: int = 1) -> list[sqlite3.Row]:
        return self.conn.execute(
            """
            SELECT * FROM pages
            WHERE run_id=? AND status IN ('queued','error') AND tries < ?
            ORDER BY depth ASC, updated_at ASC
            LIMIT ?
            """,
            (run_id, max_retries, limit),
        ).fetchall()

    def pending_count(self, run_id: str, max_retries: int) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM pages WHERE run_id=? AND status IN ('queued','error') AND tries < ?",
            (run_id, max_retries),
        ).fetchone()
        return int(row["n"])

    def exhausted_error_count(self, run_id: str, max_retries: int) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM pages WHERE run_id=? AND status='error' AND tries >= ?",
            (run_id, max_retries),
        ).fetchone()
        return int(row["n"])

    def mark_page_done(self, url: str, *, title: str, local_path: str, digest: str) -> None:
        self.conn.execute(
            """
            UPDATE pages
            SET status='done', title=?, local_path=?, sha256=?, last_error=NULL, updated_at=?
            WHERE url=?
            """,
            (title, local_path, digest, utc_now(), url),
        )
        self.conn.commit()

    def mark_page_error(self, url: str, error: str) -> None:
        self.conn.execute(
            "UPDATE pages SET status='error', tries=tries+1, last_error=?, updated_at=? WHERE url=?",
            (public_error(error), utc_now(), url),
        )
        self.conn.commit()

    def observe(
        self,
        *,
        run_id: str,
        page_url: str,
        kind: str,
        label: str = "",
        target_url: str = "",
    ) -> None:
        self.conn.execute(
            """
            INSERT OR IGNORE INTO observations
            (run_id,page_url,kind,label,target_url,observed_at)
            VALUES(?,?,?,?,?,?)
            """,
            (run_id, redact_url(page_url), kind[:80], label[:500], redact_url(target_url), utc_now()),
        )
        self.conn.commit()

    def artifact_for_source(self, source_url: str) -> sqlite3.Row | None:
        return self.conn.execute(
            """
            SELECT a.local_path,a.sha256,a.kind
            FROM artifact_sources s
            JOIN artifacts a ON a.sha256=s.sha256
            WHERE s.source_url=?
            ORDER BY s.id DESC LIMIT 1
            """,
            (redact_url(source_url),),
        ).fetchone()

    def save_artifact(
        self,
        *,
        kind: str,
        data: bytes,
        source_url: str | None,
        content_type: str | None = None,
        extension: str | None = None,
    ) -> tuple[Path, str]:
        digest = sha256_bytes(data)
        if kind not in {"html", "json", "pdf", "attachments"}:
            kind = "attachments"
        ext = extension or {"html": ".html", "json": ".json", "pdf": ".pdf"}.get(kind, ".bin")
        if ext and not ext.startswith("."):
            ext = "." + ext
        path = Path("raw") / kind / f"{digest}{ext}"
        now = utc_now()
        with self.conn:
            self.conn.execute(
                """
                INSERT OR IGNORE INTO artifacts
                    (sha256,kind,local_path,content_type,bytes,first_seen_at,content)
                VALUES(?,?,?,?,?,?,?)
                """,
                (digest, kind, str(path), content_type, len(data), now, data),
            )
            self.conn.execute(
                "INSERT OR IGNORE INTO artifact_sources(sha256,source_url,captured_at) VALUES(?,?,?)",
                (digest, redact_url(source_url or ""), now),
            )
        return path, digest

    def verify_artifacts(self) -> dict[str, object]:
        errors: list[str] = []
        rows = self.conn.execute("SELECT sha256,bytes,content FROM artifacts ORDER BY sha256")
        count = 0
        for row in rows:
            count += 1
            content = row["content"]
            if content is None or len(content) != row["bytes"] or sha256_bytes(content) != row["sha256"]:
                errors.append(row["sha256"])
        return {"artifacts": count, "errors": errors}

    def store_report(self, run_id: str, kind: str, report: dict) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO reports(run_id,kind,data) VALUES(?,?,?)
                ON CONFLICT(run_id,kind) DO UPDATE SET data=excluded.data
                """,
                (run_id, kind, json.dumps(report, ensure_ascii=False)),
            )

    def write_coverage_report(self, run_id: str) -> dict:
        page_rows = self.conn.execute(
            "SELECT url,status,title,last_error FROM pages WHERE run_id=? ORDER BY url",
            (run_id,),
        ).fetchall()
        observation_rows = self.conn.execute(
            """
            SELECT page_url,kind,label,target_url FROM observations
            WHERE run_id=? ORDER BY page_url,kind,label,target_url
            """,
            (run_id,),
        ).fetchall()
        pages = []
        for row in page_rows:
            item = dict(row)
            item["url"] = redact_url(item["url"])
            item["last_error"] = public_error(item["last_error"])
            pages.append(item)
        payload = {
            "run_id": run_id,
            "pages": pages,
            "observations": [sanitize_observation(dict(row)) for row in observation_rows],
        }
        self.store_report(run_id, "coverage", payload)
        return payload

    def summary(self) -> dict[str, object]:
        page_counts = {
            row["status"]: row["n"]
            for row in self.conn.execute("SELECT status,COUNT(*) AS n FROM pages GROUP BY status")
        }
        artifacts = {
            row["kind"]: row["n"]
            for row in self.conn.execute("SELECT kind,COUNT(*) AS n FROM artifacts GROUP BY kind")
        }
        return {
            "active_run_id": self.get_meta("active_run_id"),
            "pages": page_counts,
            "artifacts": artifacts,
            "database": str(self.db_path),
        }
