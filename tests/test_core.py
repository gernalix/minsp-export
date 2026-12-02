from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from minsp_export import cli
from minsp_export.report import write_final_report
from minsp_export.browser import BrowserSession
from minsp_export.crawler import Crawler, CrawlResult, canonical_url, eligible_url, response_kind
from minsp_export.normalize import Normalizer, classify_dict
from minsp_export.render import search
from minsp_export.storage import ArchivePatientMismatch, StateStore, redact_url


class BrowserAuthUrlTests(unittest.TestCase):
    def test_capture_requires_exact_https_origin(self):
        for url in (
            "http://minsundhedsplatform.dk/mychartppr1/app/home",
            "https://minsundhedsplatform.dk:8443/mychartppr1/app/home",
            "https://fixture@minsundhedsplatform.dk/mychartppr1/app/home",
        ):
            with self.subTest(url=url):
                self.assertFalse(BrowserSession.is_authenticated_portal_url(url))
                self.assertFalse(eligible_url(url))
        self.assertTrue(eligible_url("https://minsundhedsplatform.dk:443/mychartppr1/app/home"))
    def test_authenticated_portal_page_is_recognized(self):
        self.assertTrue(
            BrowserSession.is_authenticated_portal_url(
                "https://minsundhedsplatform.dk/mychartppr1/app/testresults"
            )
        )

    def test_login_page_is_not_authenticated(self):
        self.assertFalse(
            BrowserSession.is_authenticated_portal_url(
                "https://minsundhedsplatform.dk/mychartppr1/Authentication/Login?"
            )
        )

    def test_external_mitid_page_is_not_authenticated(self):
        self.assertFalse(
            BrowserSession.is_authenticated_portal_url(
                "https://www.mitid.dk/mitid-core-client/"
            )
        )


class UrlPolicyTests(unittest.TestCase):
    def test_same_origin_read_only_route_allowed(self):
        self.assertTrue(eligible_url("https://minsundhedsplatform.dk/mychartppr1/app/testresults"))

    def test_external_and_login_routes_rejected(self):
        self.assertFalse(eligible_url("https://example.com/mychartppr1/app/testresults"))
        self.assertFalse(eligible_url("https://minsundhedsplatform.dk/mychartppr1/Authentication/Login?x=1"))

    def test_destructive_route_rejected(self):
        self.assertFalse(eligible_url("https://minsundhedsplatform.dk/mychartppr1/app/cancelappointment/123"))

    def test_portal_error_route_rejected(self):
        self.assertFalse(eligible_url("https://minsundhedsplatform.dk/mychartppr1/Home/Error?code=x"))

    def test_fragment_removed(self):
        self.assertEqual(
            canonical_url("HTTPS://minsundhedsplatform.dk/mychartppr1/a?x=1#tab"),
            "https://minsundhedsplatform.dk/mychartppr1/a?x=1",
        )

    def test_sensitive_query_redaction(self):
        out = redact_url("https://minsundhedsplatform.dk/mychartppr1/a?token=abc&x=1")
        self.assertNotIn("abc", out)
        self.assertIn("x=1", out)

    def test_response_classification(self):
        self.assertEqual(
            response_kind("https://x/a", "application/json; charset=utf-8", ""),
            ("json", ".json"),
        )
        self.assertEqual(
            response_kind("https://x/a.pdf", "application/octet-stream", ""),
            ("pdf", ".pdf"),
        )
        self.assertEqual(
            response_kind("https://x/fragment", "text/html; charset=utf-8", ""),
            ("html", ".html"),
        )

    def test_external_response_is_never_captured(self):
        store = MagicMock()
        crawler = Crawler(MagicMock(), store)
        crawler._run_id = "run"
        response = MagicMock()
        response.status = 200
        response.url = "https://www.mitid.dk/mitid-core-client/state.json"
        crawler._capture_page = MagicMock()
        crawler._capture_page.url = "https://minsundhedsplatform.dk/mychartppr1/app/home"
        response.frame = crawler._capture_page.main_frame
        crawler._capture_response(response)
        store.observe.assert_not_called()
        store.save_artifact.assert_not_called()

    def test_crawl_guard_blocks_mutating_requests(self):
        crawler = Crawler(MagicMock(), MagicMock())
        crawler._capture_page = MagicMock()
        route = MagicMock()
        route.request.method = "POST"
        crawler._guard_request(route)
        route.abort.assert_called_once()
        route.continue_.assert_not_called()

    def test_portal_initiated_cdn_download_is_captured(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            downloaded = root / "source.pdf"
            downloaded.write_bytes(b"%PDF-1.4\nexample")
            store = StateStore(root / "export")
            crawler = Crawler(MagicMock(), store)
            crawler._run_id = "run"
            download = MagicMock()
            download.url = "https://cdn.example.invalid/document/123"
            download.page.url = "https://minsundhedsplatform.dk/mychartppr1/app/documents"
            download.path.return_value = downloaded
            download.suggested_filename = "record.pdf"
            page = download.page
            anchor = page.locator.return_value
            anchor.count.return_value = 1
            anchor.nth.return_value.get_attribute.return_value = download.url
            anchor.nth.return_value.evaluate.return_value = download.url
            pending = page.expect_download.return_value.__enter__.return_value
            pending.value = download
            crawler._trigger_explicit_downloads(page)
            self.assertEqual(
                store.conn.execute("SELECT COUNT(*) FROM artifacts WHERE kind='pdf'").fetchone()[0],
                1,
            )
            store.close()

    def test_download_from_other_page_is_not_read(self):
        crawler = Crawler(MagicMock(), MagicMock())
        page = MagicMock()
        page.url = "https://minsundhedsplatform.dk/mychartppr1/app/documents"
        download = MagicMock()
        download.url = "https://cdn.example.invalid/document/123"
        crawler._capture_download(download, page=page, page_url=page.url, expected=download.url)
        download.path.assert_not_called()
        crawler.store.save_artifact.assert_not_called()


class StateTests(unittest.TestCase):
    def test_resume_and_fresh_incremental_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp))
            run1, resumed = store.begin_run()
            self.assertFalse(resumed)
            store.enqueue("https://minsundhedsplatform.dk/mychartppr1/app/a", 0, run1)
            store.mark_page_done(
                "https://minsundhedsplatform.dk/mychartppr1/app/a",
                title="A",
                local_path="raw/html/a.html",
                digest="a",
            )
            store.close()

            store = StateStore(Path(tmp))
            same, resumed = store.begin_run()
            self.assertEqual(same, run1)
            self.assertTrue(resumed)
            store.finish_run(run1)
            run2, resumed = store.begin_run()
            self.assertNotEqual(run2, run1)
            self.assertFalse(resumed)
            self.assertEqual(store.pending_count(run2, 3), 1)
            store.close()

    def test_database_deduplicates_and_verifies_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp))
            payload = b"same clinical payload"
            first_path, first_sha = store.save_artifact(
                kind="json",
                data=payload,
                source_url="https://minsundhedsplatform.dk/mychartppr1/api/results",
                content_type="application/json",
                extension=".json",
            )
            second_path, second_sha = store.save_artifact(
                kind="json",
                data=payload,
                source_url="https://minsundhedsplatform.dk/mychartppr1/api/results?page=2",
                content_type="application/json",
                extension=".json",
            )
            self.assertEqual(first_path, second_path)
            self.assertEqual(first_sha, second_sha)
            verification = store.verify_artifacts()
            self.assertEqual(verification["artifacts"], 1)
            self.assertEqual(verification["errors"], [])
            store.close()

    def test_coverage_observations_are_unique(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp))
            run_id, _ = store.begin_run()
            values = {
                "run_id": run_id,
                "page_url": "https://minsundhedsplatform.dk/mychartppr1/app/home",
                "kind": "control:button",
                "label": "Vis mere",
                "target_url": "",
            }
            store.observe(**values)
            store.observe(**values)
            report = store.write_coverage_report(run_id)
            self.assertEqual(len(report["observations"]), 1)
            store.close()

    def test_tab_repair_resumes_only_pages_that_observed_the_missing_tab(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp))
            run_id, _ = store.begin_run()
            target = "https://minsundhedsplatform.dk/mychartppr1/app/access-logs"
            other = "https://minsundhedsplatform.dk/mychartppr1/app/results"
            for url in (target, other):
                store.enqueue(url, 0, run_id)
                store.mark_page_done(url, title="done", local_path="", digest="")
            store.observe(
                run_id=run_id,
                page_url=target,
                kind="control:tab",
                label="Third-party apps",
            )
            store.finish_run(run_id)

            self.assertEqual(store.prepare_tab_repair(run_id, ["Third-party apps"]), 1)
            self.assertEqual(store.get_meta("active_run_id"), run_id)
            queued = store.conn.execute(
                "SELECT url FROM pages WHERE run_id=? AND status='queued'",
                (run_id,),
            ).fetchall()
            self.assertEqual([row["url"] for row in queued], [target])
            self.assertEqual(
                store.conn.execute("SELECT status FROM pages WHERE url=?", (other,)).fetchone()[0],
                "done",
            )
            store.close()


class NormalizationTests(unittest.TestCase):
    def test_lab_classification(self):
        self.assertEqual(
            classify_dict({"testName": "Ferritin", "value": "42", "unit": "µg/L"}),
            "lab_result",
        )

    def test_end_to_end_json_normalization_and_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = StateStore(root)
            payload = json.dumps({
                "results": [{
                    "testName": "Ferritin",
                    "value": "42",
                    "unit": "µg/L",
                    "referenceRange": "15-150",
                    "date": "2026-09-01",
                }]
            }).encode()
            store.save_artifact(
                kind="json",
                data=payload,
                source_url="https://minsundhedsplatform.dk/mychartppr1/app/testresults",
                content_type="application/json",
                extension=".json",
            )
            db = Normalizer(store).build()
            hits = search(db, "Ferritin")
            self.assertTrue(hits)
            conn = sqlite3.connect(db)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM lab_results").fetchone()[0], 1)
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            conn.close()
            store.close()

    def test_html_category_has_matching_domain_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = StateStore(root)
            store.save_artifact(
                kind="html",
                data=b"<html><title>Results</title><body>Laboratory results</body></html>",
                source_url="https://minsundhedsplatform.dk/mychartppr1/app/testresults",
                content_type="text/html",
                extension=".html",
            )
            db = Normalizer(store).build()
            conn = sqlite3.connect(db)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM records WHERE category='lab_result'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM lab_results").fetchone()[0], 1)
            conn.close()
            store.close()


class ReadOnlyTabTests(unittest.TestCase):
    @patch("minsp_export.crawler._extract_hrefs", return_value=[])
    @patch("minsp_export.crawler.Crawler._trigger_explicit_downloads", return_value=0)
    @patch("minsp_export.crawler._safe_reveal", return_value=0)
    @patch("minsp_export.crawler._settle_and_scroll")
    def test_role_tab_is_clicked_and_snapshotted(
        self, _settle, _reveal, _downloads, _hrefs
    ):
        store = MagicMock()
        settings = SimpleNamespace(settle_ms=0, max_depth=24)
        crawler = Crawler(settings, store)
        tab = MagicMock()
        tab.get_attribute.return_value = "Appointments"
        tab.inner_text.return_value = "Appointments"
        tab.is_visible.return_value = True
        tab.is_enabled.return_value = True
        tab.count.return_value = 1
        tab.evaluate.return_value = True
        tabs = MagicMock()
        tabs.count.return_value = 1
        tabs.nth.return_value = tab
        frame = MagicMock()
        frame.url = "https://minsundhedsplatform.dk/mychartppr1/app/home"
        frame.locator.return_value = tabs
        frame.get_by_role.return_value = tab
        frame.content.return_value = "<html>Appointments</html>"
        page = MagicMock()
        page.frames = [frame]
        page.main_frame = frame
        page.url = frame.url
        page.content.return_value = "<html>Appointments</html>"

        self.assertEqual(crawler._crawl_readonly_tabs(page, "run", 0), 1)
        tab.click.assert_called_once()
        store.save_artifact.assert_called_once()
        self.assertEqual(store.observe.call_args.kwargs["kind"], "tab_snapshot")


class UnifiedDatabaseTests(unittest.TestCase):
    def test_database_contains_raw_binary_and_provenance_without_side_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = StateStore(root)
            run_id, _ = store.begin_run()
            raw_pdf = b"%PDF- synthetic binary\x00"
            path, digest = store.save_artifact(kind="pdf", data=raw_pdf, source_url=None)
            store.write_coverage_report(run_id)
            store.finish_run(run_id)
            self.assertEqual(Normalizer(store).build(), store.db_path)
            write_final_report(store, run_id)
            store.close()
            self.assertEqual([item.name for item in root.iterdir()], ["state.sqlite"])
            with closing(sqlite3.connect(root / "state.sqlite")) as db:
                self.assertEqual(db.execute(
                    "SELECT content,local_path FROM artifacts WHERE sha256=?", (digest,)
                ).fetchone(), (raw_pdf, str(path)))
                self.assertEqual(db.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM reports").fetchone()[0], 3)
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_legacy_bytes_are_verified_and_copied_without_removing_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = StateStore(root)
            original = b"<p>Synthetic legacy note</p>"
            path, digest = store.save_artifact(kind="html", data=original, source_url=None)
            store.conn.execute("ALTER TABLE artifacts DROP COLUMN content")
            store.close()
            source = root / path
            source.parent.mkdir(parents=True)
            source.write_bytes(b"damaged")
            with self.assertRaisesRegex(ValueError, "legacy artifact failed integrity check"):
                StateStore(root)
            with closing(sqlite3.connect(root / "state.sqlite")) as db:
                self.assertNotIn("content", {row[1] for row in db.execute("PRAGMA table_info(artifacts)")})
            source.write_bytes(original)
            store = StateStore(root)
            self.assertEqual(store.conn.execute(
                "SELECT content FROM artifacts WHERE sha256=?", (digest,)
            ).fetchone()[0], original)
            self.assertEqual(store.verify_artifacts(), {"artifacts": 1, "errors": []})
            store.close()
            self.assertEqual(source.read_bytes(), original)

    def test_legacy_owner_is_explicit_and_cannot_be_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp))
            store.save_artifact(kind="json", data=b"{}", source_url=None)
            with self.assertRaises(ArchivePatientMismatch):
                store.bind_patient("first")
            store.bind_patient("first", adopt_legacy=True)
            store.bind_patient("first")
            with self.assertRaises(ArchivePatientMismatch):
                store.bind_patient("second", adopt_legacy=True)
            store.close()

    def test_final_report_rejects_an_unsnapshotted_read_only_tab(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "export"
            store = StateStore(root)
            run_id, _ = store.begin_run()
            store.observe(
                run_id=run_id,
                page_url="https://minsundhedsplatform.dk/mychartppr1/app/home",
                kind="control:tab",
                label="Appointments",
            )
            store.finish_run(run_id)
            Normalizer(store).build()
            with self.assertRaisesRegex(RuntimeError, "read_only_tab_coverage_incomplete"):
                write_final_report(store, run_id)
            store.close()

    def test_unavailable_read_only_tab_is_reported_as_not_exposed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "export"
            store = StateStore(root)
            run_id, _ = store.begin_run()
            page_url = "https://minsundhedsplatform.dk/mychartppr1/app/access-logs"
            store.enqueue(page_url, 0, run_id)
            store.mark_page_done(page_url, title="Access", local_path="", digest="")
            store.observe(
                run_id=run_id,
                page_url=page_url,
                kind="control:tab",
                label="Third-party apps",
            )
            store.observe(
                run_id=run_id,
                page_url=page_url,
                kind="tab_unavailable",
                label="Third-party apps",
            )
            store.finish_run(run_id)
            Normalizer(store).build()
            report = write_final_report(store, run_id)
            self.assertEqual(report["read_only_tabs"]["missing"], [])
            self.assertEqual(
                report["read_only_tabs"]["not_exposed_or_not_actionable"],
                ["Third-party apps"],
            )
            store.close()


class ExportWorkflowTests(unittest.TestCase):
    @patch("minsp_export.cli.write_final_report")
    @patch("minsp_export.cli.Normalizer")
    @patch("minsp_export.cli.Crawler")
    @patch("minsp_export.cli.BrowserSession")
    @patch("minsp_export.cli.StateStore")
    def test_export_reopens_checkpoint_without_reopening_browser(
        self, state_store, browser_session, crawler_cls, normalizer, write_final_report
    ):
        first_store = MagicMock()
        second_store = MagicMock()
        state_store.side_effect = [first_store, second_store]
        browser = MagicMock()
        browser_session.return_value.__enter__.return_value = browser
        first_crawler = MagicMock()
        second_crawler = MagicMock()
        crawler_cls.side_effect = [first_crawler, second_crawler]
        first_crawler.run.return_value = CrawlResult(
            "run", 1, 2, 0, False, checkpoint_interrupted=True
        )
        second_crawler.run.return_value = CrawlResult(
            "run", 2, 0, 0, True, checkpoint_resumed=True
        )
        second_store.verify_artifacts.return_value = {
            "artifacts": 3,
            "errors": [],
        }
        normalizer.return_value.build.return_value = Path("state.sqlite")
        args = SimpleNamespace(
            output="/tmp/export",
            profile="/tmp/profile",
            max_pages=100,
            non_interactive=False,
            no_expand=False,
        )

        self.assertEqual(cli.cmd_export(args), 0)
        self.assertEqual(browser_session.call_count, 1)
        first_store.close.assert_called_once()
        self.assertIs(first_crawler.run.call_args.kwargs["browser"], browser)
        self.assertIs(second_crawler.run.call_args.kwargs["browser"], browser)
        write_final_report.assert_called_once_with(second_store, "run")


if __name__ == "__main__":
    unittest.main()
