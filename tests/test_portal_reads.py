import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

from minsp_export.browser import AuthRequired, BrowserSession
from minsp_export.config import PORTAL_HOME, Settings
from minsp_export.crawler import eligible_url
from minsp_export.normalize import Normalizer
from minsp_export.portal_reads import (
    BASE, CSRF_PATH, FLOWSHEETS, INPATIENT_DETAILS, LAB_DETAILS, NOTE_REPORT, PATIENT_PATH, READ_PATHS,
    READINGS, REFERRALS, RESULT_LIST, VISIT_DETAILS, VISIT_NOTES, VISITS,
    PortalReadError, PortalReads,
)
from minsp_export.storage import StateStore


def response(payload, status=200):
    result = Mock(status=status, headers={"content-type": "application/json"})
    result.body.return_value = json.dumps(payload).encode()
    return result


class PortalReadTests(unittest.TestCase):
    def test_existing_session_or_immediate_exit(self):
        browser = BrowserSession(Settings())
        browser.page = Mock(url=PORTAL_HOME)
        self.assertEqual(browser.ensure_authenticated(), PORTAL_HOME)
        browser.page.goto.assert_not_called()
        browser.page.url = BASE + "/Authentication/Login"
        with self.assertRaises(AuthRequired):
            browser.ensure_authenticated()
        browser.page.goto.assert_called_once_with(PORTAL_HOME, wait_until="domcontentloaded")
        browser.page.wait_for_timeout.assert_not_called()

    def test_patient_probe_rejects_delegate_and_persists_no_identity_payload(self):
        page = Mock(url=PORTAL_HOME)
        reads = PortalReads(page, Mock(), "test")
        page.request.get.return_value = response({"ProxySubjectList": [
            {"Id": "fixture-patient", "IsSelf": True, "IsSelected": True},
        ]})
        fingerprint = reads.current_patient_fingerprint()
        self.assertRegex(fingerprint, "^[a-f0-9]{64}$")
        page.request.get.assert_called_once_with(BASE + PATIENT_PATH, max_redirects=0, timeout=20_000)
        reads.store.save_artifact.assert_not_called()
        page.request.get.return_value = response({"ProxySubjectList": [
            {"Id": "fixture-delegate", "IsSelf": False, "IsSelected": True},
        ]})
        with self.assertRaises(AuthRequired):
            reads.current_patient_fingerprint()

    def test_only_allowlisted_paths_and_no_redirects_when_sending_session_token(self):
        page = Mock(url=PORTAL_HOME)
        reads = PortalReads(page, Mock(), "test")
        with self.assertRaises(PortalReadError):
            reads._fetch("/api/unknown", data={}, token="synthetic-csrf")
        page.request.post.assert_not_called()

        refused = response({}, status=302)
        page.request.post.return_value = refused
        with self.assertRaises(AuthRequired):
            reads._read(LAB_DETAILS, "synthetic-csrf", {"csn": "fixture"})
        self.assertEqual(page.request.post.call_args.args[0], BASE + LAB_DETAILS)
        self.assertEqual(page.request.post.call_args.kwargs["max_redirects"], 0)
        self.assertEqual(page.request.post.call_args.kwargs["headers"]["__RequestVerificationToken"],
                         "synthetic-csrf")
        refused.dispose.assert_called_once()
        reads.store.save_artifact.assert_not_called()
        self.assertFalse(eligible_url(BASE + CSRF_PATH))

    def test_capture_and_normalize_synthetic_mychart_data(self):
        lab = {"results": [{
            "orderMetadata": {"prioritizedInstantISO": "2026-03-01T10:00:00+01:00"},
            "resultComponents": [{"componentInfo": {"name": "Example analyte", "units": "mmol/L"},
                                  "componentResultInfo": {"value": "8,4", "abnormalFlagCategoryValue": "H",
                                                          "referenceRange": {"formattedReferenceRange": "2–7"}}}],
        }]}
        fixtures = {
            RESULT_LIST: {"newResultGroups": [{"key": "normal-visit"}, {
                "key": "inpatient-visit", "isInpatient": True, "resultList": ["inpatient-order"],
            }]},
            LAB_DETAILS: lab, INPATIENT_DETAILS: {"results": []},
            FLOWSHEETS: {"flowsheets": [{"episodeId": "fixture-sheet"}]},
            READINGS: {"flowsheet": {"rows": [{"id": "row", "name": "Example", "unitsDisplayName": "kg"}],
                                     "readings": [{"rowId": "row", "numericValue": 0}]}},
            REFERRALS: {"referralList": [{"internalId": "fixture-ref", "referredToFacility": "Example clinic",
                                          "statusString": "Open"}]},
            VISITS: {"pastVisitsList": [{"csn": "fixture-visit"}]},
            VISIT_NOTES: {"noteList": [{"displayName": "Example note"}]},
            VISIT_DETAILS: {"notesInfo": {"notesReport": {"reportID": "fixture-report"}}},
            NOTE_REPORT: {"reportContent": "<p>Synthetic note</p>"},
        }
        page = Mock(url=PORTAL_HOME)
        page.request.get.return_value = response("synthetic-csrf")
        page.request.post.side_effect = lambda url, **_: response(fixtures.get(url.removeprefix(BASE), {}))
        with tempfile.TemporaryDirectory() as directory:
            with closing(StateStore(Path(directory))) as store:
                run_id, _ = store.begin_run()
                self.assertEqual(PortalReads(page, store, run_id).capture(), 0)
                all_posts = page.request.post.call_args_list
                paths = {call.args[0].removeprefix(BASE) for call in all_posts}
                self.assertEqual(paths, READ_PATHS)
                self.assertTrue(all(call.kwargs["max_redirects"] == 0 for call in all_posts))
                content = b"".join(row[0] for row in store.conn.execute("SELECT content FROM artifacts"))
                self.assertNotIn(b"synthetic-csrf", content)
                with closing(sqlite3.connect(Normalizer(store).build())) as conn:
                    self.assertEqual(conn.execute(
                        "SELECT test_name,value_num,unit,reference_range,abnormal_flag FROM lab_results"
                    ).fetchone(), ("Example analyte", 8.4, "mmol/L", "2–7", "H"))
                    self.assertEqual(conn.execute("SELECT value_text,unit FROM measurements").fetchone(), ("0", "kg"))
                    self.assertEqual(conn.execute("SELECT destination,status FROM referrals").fetchone(),
                                     ("Example clinic", "Open"))
                    self.assertIsNotNone(conn.execute(
                        "SELECT 1 FROM records WHERE category='clinical_note' AND body='Synthetic note'"
                    ).fetchone())

    def test_empty_token_endpoint_uses_native_hidden_field_and_skips_empty_flowsheet(self):
        page = Mock(url=PORTAL_HOME)
        page.request.get.return_value = response(None)
        page.request.get.return_value.body.return_value = b""
        page.locator.return_value.evaluate_all.return_value = ["synthetic-csrf"]
        payloads = {FLOWSHEETS: {"flowsheets": [
            {"episodeId": "fixture-no-more", "readings": [], "hasMoreData": False},
            {"episodeId": "fixture-needs-details", "readings": [], "hasMoreData": True},
        ]}}
        page.request.post.side_effect = lambda url, **_: response(payloads.get(url.removeprefix(BASE), {}))
        self.assertEqual(PortalReads(page, Mock(), "test").capture(), 0)
        details = [call for call in page.request.post.call_args_list if call.args[0] == BASE + READINGS]
        self.assertEqual(len(details), 1)
        self.assertEqual(details[0].kwargs["data"]["episodeId"], "fixture-needs-details")
        self.assertEqual(details[0].kwargs["headers"]["__RequestVerificationToken"], "synthetic-csrf")

    def test_details_for_sensitive_encounters_are_not_requested(self):
        page = Mock(url=PORTAL_HOME)
        page.request.get.return_value = response("synthetic-csrf")
        payloads = {VISITS: {"pastVisitsList": [{"csn": "fixture-visit"}]},
                    VISIT_NOTES: {"noteList": [{"isNoteSensitive": True}]}}
        page.request.post.side_effect = lambda url, **_: response(payloads.get(url.removeprefix(BASE), {}))
        self.assertEqual(PortalReads(page, Mock(), "test").capture(), 0)
        paths = {call.args[0].removeprefix(BASE) for call in page.request.post.call_args_list}
        self.assertIn(VISIT_NOTES, paths)
        self.assertNotIn(VISIT_DETAILS, paths)
        self.assertNotIn(NOTE_REPORT, paths)
