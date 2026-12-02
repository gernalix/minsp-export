from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from .report import write_final_report
from .browser import AuthRequired, BrowserSession
from .config import DEFAULT_OUTPUT_DIR, DEFAULT_PROFILE_DIR, Settings
from .crawler import Crawler
from .normalize import Normalizer
from .render import search
from .storage import DATABASE_NAME, ArchivePatientMismatch, StateStore

AUTH_REQUIRED_EXIT = 10


def _settings(args) -> Settings:
    return Settings(
        output_dir=Path(args.output).expanduser(),
        profile_dir=Path(args.profile).expanduser(),
        max_pages=getattr(args, "max_pages", 10_000),
        targeted_reads=not getattr(args, "pages_only", False),
        adopt_legacy_archive=getattr(args, "adopt_legacy_archive", False),
    )


def _print_crawl_result(result) -> int:
    print(json.dumps(asdict(result), ensure_ascii=False, indent=2))
    return 2 if result.exhausted_errors or result.pending or result.targeted_errors else 0


def cmd_crawl(args) -> int:
    settings = _settings(args)
    store = StateStore(settings.output_dir)
    try:
        result = Crawler(settings, store).run(
            expand_safe=not args.no_expand,
        )
        return _print_crawl_result(result)
    except AuthRequired as exc:
        print(str(exc), file=sys.stderr)
        return AUTH_REQUIRED_EXIT
    except ArchivePatientMismatch as exc:
        print(str(exc), file=sys.stderr)
        return 2
    finally:
        store.close()


def cmd_normalize(args) -> int:
    settings = _settings(args)
    store = StateStore(settings.output_dir)
    try:
        path = Normalizer(store).build()
        print(path)
        return 0
    finally:
        store.close()


def cmd_export(args) -> int:
    settings = _settings(args)
    store: StateStore | None = StateStore(settings.output_dir)
    try:
        with BrowserSession(settings, headless=True) as browser:
            assert store is not None
            result = Crawler(settings, store).run(
                expand_safe=not args.no_expand,
                browser=browser,
                checkpoint_probe=True,
            )
            if result.checkpoint_interrupted:
                # Deliberately tear down and reopen the durable crawl state
                # after the first real page, while keeping the authenticated
                # browser context alive. The resumed crawler must continue the
                # same run without duplicating the captured artifact.
                store.close()
                store = StateStore(settings.output_dir)
                result = Crawler(settings, store).run(
                    expand_safe=not args.no_expand,
                    browser=browser,
                    checkpoint_probe=True,
                )
                if not result.checkpoint_resumed:
                    raise RuntimeError("checkpoint_probe_did_not_resume")
            crawl_rc = _print_crawl_result(result)

        store.write_coverage_report(result.run_id)
        artifact_verification = store.verify_artifacts()
        print(json.dumps(artifact_verification, ensure_ascii=False, indent=2))
        if artifact_verification["errors"]:
            raise RuntimeError("artifact_verification_failed")

        print(Normalizer(store).build())
        write_final_report(store, result.run_id)
        return crawl_rc
    except AuthRequired as exc:
        print(str(exc), file=sys.stderr)
        return AUTH_REQUIRED_EXIT
    except ArchivePatientMismatch as exc:
        print(str(exc), file=sys.stderr)
        return 2
    finally:
        if store is not None:
            store.close()


def cmd_status(args) -> int:
    settings = _settings(args)
    store = StateStore(settings.output_dir)
    try:
        summary = store.summary()
        summary["search_ready"] = store.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='search_index'"
        ).fetchone() is not None
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    finally:
        store.close()


def cmd_search(args) -> int:
    settings = _settings(args)
    db_path = settings.output_dir / DATABASE_NAME
    results = search(db_path, args.query, args.limit) if db_path.is_file() else None
    if results is None:
        print("Search index missing; run minsp-export normalize first.", file=sys.stderr)
        return 2
    for row in results:
        date = row.get("occurred_at") or "-"
        print(f"{date} | {row['category']} | {row['title']}")
        print(f"  {row.get('snippet', '')}")
        print(f"  id={row['record_id']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="minsp-export")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT_DIR))
    parser.add_argument("--profile", default=str(DEFAULT_PROFILE_DIR))
    sub = parser.add_subparsers(dest="command", required=True)

    for name in ("crawl", "export"):
        p = sub.add_parser(name, help=f"{name.capitalize()} portal data")
        p.add_argument(
            "--non-interactive",
            action="store_true",
            help="Compatibility flag. All exports are non-interactive.",
        )
        p.add_argument(
            "--no-expand",
            action="store_true",
            help="Do not click exact read-only show-more controls",
        )
        p.add_argument("--pages-only", action="store_true", help="Skip targeted JSON reads")
        p.add_argument("--adopt-legacy-archive", action="store_true",
                       help="Bind an older archive you have verified belongs to your own MinSP account")
        p.add_argument("--max-pages", type=int, default=10_000)

    sub.add_parser("normalize", help="Rebuild the search index and clinical tables in state.sqlite")
    sub.add_parser("status", help="Show crawl and artifact counts")

    p_search = sub.add_parser("search", help="Search the normalized FTS5 archive")
    p_search.add_argument("query")
    p_search.add_argument("--limit", type=int, default=25)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    fn = {
        "crawl": cmd_crawl,
        "normalize": cmd_normalize,
        "export": cmd_export,
        "status": cmd_status,
        "search": cmd_search,
    }[args.command]
    return fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
