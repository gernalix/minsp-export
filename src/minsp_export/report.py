from __future__ import annotations

from .storage import StateStore, utc_now


def write_final_report(store: StateStore, run_id: str) -> dict:
    state_counts = {
        row["status"]: row["n"]
        for row in store.conn.execute(
            "SELECT status,COUNT(*) AS n FROM pages WHERE run_id=? GROUP BY status",
            (run_id,),
        )
    }
    artifact_counts = {
        row["kind"]: row["n"]
        for row in store.conn.execute("SELECT kind,COUNT(*) AS n FROM artifacts GROUP BY kind")
    }
    artifact_bytes = {
        row["kind"]: row["n"]
        for row in store.conn.execute("SELECT kind,SUM(bytes) AS n FROM artifacts GROUP BY kind")
    }
    observation_counts = {
        row["kind"]: row["n"]
        for row in store.conn.execute(
            "SELECT kind,COUNT(*) AS n FROM observations WHERE run_id=? GROUP BY kind",
            (run_id,),
        )
    }
    tabs_by_kind = {}
    for kind in ("control:tab", "tab_snapshot", "tab_error", "tab_unavailable"):
        tabs_by_kind[kind] = {
            (row["page_url"], row["label"])
            for row in store.conn.execute(
                "SELECT page_url,label FROM observations WHERE run_id=? AND kind=? AND label<>''",
                (run_id, kind),
            )
        }
    missing_pairs = (
        (tabs_by_kind["control:tab"] | tabs_by_kind["tab_error"])
        - tabs_by_kind["tab_snapshot"] - tabs_by_kind["tab_unavailable"]
    )
    observed_tabs = {label for _, label in tabs_by_kind["control:tab"]}
    snapshotted_tabs = {label for _, label in tabs_by_kind["tab_snapshot"]}
    unavailable_tabs = {label for _, label in tabs_by_kind["tab_unavailable"]}
    missing_tabs = sorted({label for _, label in missing_pairs})
    domain_tables = (
        "records", "lab_results", "clinical_notes", "encounters", "imaging_reports",
        "diagnoses", "medications", "allergies", "appointments", "messages",
        "procedures", "questionnaires", "documents", "providers", "departments",
        "measurements", "referrals",
    )
    normalized_counts = {
        table: store.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in domain_tables
    }
    foreign_key_errors = len(store.conn.execute("PRAGMA foreign_key_check").fetchall())
    integrity = store.conn.execute("PRAGMA integrity_check").fetchone()[0]
    fts_sql = store.conn.execute(
        "SELECT sql FROM sqlite_master WHERE name='search_index'"
    ).fetchone()
    fts5 = bool(fts_sql and "FTS5" in (fts_sql[0] or "").upper())

    generated_at = utc_now()
    inventory = {
        "generated_at_utc": generated_at,
        "run_id": run_id,
        "raw": {
            kind: {
                "artifacts": artifact_counts.get(kind, 0),
                "bytes": artifact_bytes.get(kind, 0),
            }
            for kind in ("html", "json", "pdf", "attachments")
        },
        "pages": state_counts,
        "domain_tables": {
            table: {
                "records": count,
                "exposure": "captured" if count else "no_records",
            }
            for table, count in normalized_counts.items()
        },
        "read_only_tabs": {
            "observed": sorted(observed_tabs),
            "snapshotted": sorted(snapshotted_tabs),
            "not_exposed_or_not_actionable": sorted(unavailable_tabs),
            "missing": missing_tabs,
        },
    }
    store.store_report(run_id, "inventory", inventory)

    report = {
        "generated_at_utc": generated_at,
        "run_id": run_id,
        "raw_is_authoritative_and_immutable": True,
        "normalized_is_technical_projection": True,
        "pages": state_counts,
        "artifacts": artifact_counts,
        "observations": observation_counts,
        "normalized": normalized_counts,
        "checkpoint_resume": store.get_meta("checkpoint_probe_completed"),
        "read_only_tabs": inventory["read_only_tabs"],
        "integrity_check": integrity,
        "foreign_key_errors": foreign_key_errors,
        "fts5": fts5,
    }
    store.store_report(run_id, "final", report)
    if missing_tabs:
        store.prepare_tab_repair(run_id, missing_tabs)
        raise RuntimeError("read_only_tab_coverage_incomplete:" + ",".join(missing_tabs))
    return report
