"""Read-only MinSP JSON requests using the browser's existing cookie jar."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from .browser import AuthRequired
from .config import PORTAL_HOST, is_portal_url

BASE = f"https://{PORTAL_HOST}/MyChartPPR1"
CSRF_PATH = "/Home/CSRFToken"
PATIENT_PATH = "/ProxySwitch"
RESULT_LIST = "/api/test-results/GetList"
LAB_DETAILS = "/api/test-results/GetDetailsByCSN"
INPATIENT_DETAILS = "/api/test-results/GetInpatientDetailsByCSN"
FLOWSHEETS = "/api/track-my-health/GetFlowsheets"
READINGS = "/api/track-my-health/GetFlowsheetReadings"
HEALTH_ISSUES = "/api/HealthIssues/LoadHealthIssuesData"
VISITS = "/api/health-summary/FetchH2GHeader"
VISIT_DETAILS = "/api/visits/past-details/GetVisitDetailsPast"
VISIT_NOTES = "/api/visit-notes/GetVisitNotes"
NOTE_REPORT = "/api/report-content/LoadReportContent"
REFERRALS = "/api/referrals/listReferrals"
REFERRAL_DETAILS = "/api/referrals/getReferralDetails"
READ_PATHS = frozenset({
    RESULT_LIST, LAB_DETAILS, INPATIENT_DETAILS, FLOWSHEETS, READINGS,
    HEALTH_ISSUES, VISITS, VISIT_DETAILS, VISIT_NOTES, NOTE_REPORT, REFERRALS,
    REFERRAL_DETAILS,
})
RESULT_LIMIT = 100
READINGS_LIMIT = 100
DETAIL_LIMIT = 40


def object_items(value: Any):
    if isinstance(value, list):
        yield from (item for item in value if isinstance(item, dict))


def as_object(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def string_id(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


class PortalReadError(RuntimeError):
    """A fixed diagnostic code without request or response content."""


class PortalReads:
    def __init__(self, page, store, run_id: str):
        if not is_portal_url(page.url):
            raise AuthRequired("AUTH_REQUIRED: expected an authenticated MinSP page")
        self.page = page
        self.request = page.request
        self.page_url = page.url
        self.store = store
        self.run_id = run_id
        self.errors = 0

    def _fetch(self, path: str, *, data=None, token=None) -> bytes:
        try:
            if path in {CSRF_PATH, PATIENT_PATH} and data is None and token is None:
                response = self.request.get(BASE + path, max_redirects=0, timeout=20_000)
            elif path in READ_PATHS and isinstance(data, dict) and token:
                response = self.request.post(
                    BASE + path, data=data,
                    headers={"Accept": "application/json",
                             "__RequestVerificationToken": token,
                             "X-Requested-With": "XMLHttpRequest",
                             "Origin": f"https://{PORTAL_HOST}",
                             "Referer": BASE + "/app/home"},
                    max_redirects=0, timeout=20_000,
                )
            else:
                raise PortalReadError("request_not_allowlisted")
            try:
                status = response.status
                if status in {401, 403} or 300 <= status < 400:
                    raise AuthRequired("AUTH_REQUIRED: MinSP refused the current session")
                if not 200 <= status < 300:
                    raise PortalReadError(f"http_{status}")
                content_type = response.headers.get("content-type", "").lower()
                if path != CSRF_PATH and "application/json" not in content_type:
                    raise PortalReadError("unexpected_content_type")
                body = response.body()
                if body.lstrip().startswith(b"<"):
                    raise AuthRequired("AUTH_REQUIRED: MinSP returned an HTML page")
                return body
            finally:
                response.dispose()
        except (AuthRequired, PortalReadError):
            raise
        except Exception:
            raise PortalReadError("transport_error") from None

    def current_patient_fingerprint(self) -> str:
        try:
            payload = as_object(json.loads(self._fetch(PATIENT_PATH)))
        except (PortalReadError, ValueError):
            raise AuthRequired("AUTH_REQUIRED: current MinSP patient could not be verified") from None
        selected = [item for item in object_items(payload.get("ProxySubjectList"))
                    if item.get("IsSelected") is True]
        if len(selected) != 1 or selected[0].get("IsSelf") is not True:
            raise AuthRequired("AUTH_REQUIRED: MinSP must be on the user's own record")
        patient = string_id(selected[0].get("Id"))
        if not patient:
            raise AuthRequired("AUTH_REQUIRED: MinSP omitted the patient identifier")
        return hashlib.sha256(f"{BASE}\n{patient}".encode()).hexdigest()

    def _observe(self, kind: str, path: str, label: str = "") -> None:
        self.store.observe(
            run_id=self.run_id, page_url=self.page_url, kind=kind,
            target_url=BASE + path, label=label,
        )

    def _read(self, path: str, token: str, data: dict) -> dict:
        try:
            body = self._fetch(path, data=data, token=token)
            payload = json.loads(body)
            if not isinstance(payload, dict):
                raise PortalReadError("invalid_payload")
        except (PortalReadError, UnicodeError, ValueError):
            self.errors += 1
            self._observe("targeted_read_error", path)
            return {}
        self.store.save_artifact(
            kind="json", data=body, source_url=BASE + path,
            content_type="application/json",
        )
        self._observe("targeted_read", path)
        return payload

    def capture(self) -> int:
        try:
            token = self._fetch(CSRF_PATH).decode("utf-8").strip()
            if not token:
                tokens = self.page.locator('input[type="hidden"][name="__RequestVerificationToken"]').evaluate_all(
                    "(fields) => [...new Set(fields.map(field => field.value).filter(Boolean))]"
                )
                if len(tokens) == 1:
                    token = tokens[0]
            if token.startswith(('"', "{")):
                token = json.loads(token)
                if isinstance(token, dict):
                    token = token.get("token")
            if not isinstance(token, str) or not 1 <= len(token) <= 4096 or not token.isascii():
                raise PortalReadError("invalid_session_token")
            if any(character.isspace() or not character.isprintable() for character in token):
                raise PortalReadError("invalid_session_token")
        except (PortalReadError, ValueError):
            self._observe("targeted_read_error", CSRF_PATH, "session_token_unavailable")
            return 1

        results = self._read(RESULT_LIST, token, {
            "groupType": "0", "isCurAdmFilterEnabled": False,
            "maxResults": RESULT_LIMIT, "searchString": "",
        })
        sheets = self._read(FLOWSHEETS, token, {})
        self._read(HEALTH_ISSUES, token, {"isHealthSummary": False})
        visits = self._read(VISITS, token, {})
        referrals = self._read(REFERRALS, token, {})
        self._observe("targeted_read_limit", RESULT_LIST, f"list_request_limit={RESULT_LIMIT}")
        self._observe("targeted_read_limit", VISITS, "summary_only")
        self._observe("targeted_read_limit", READINGS, f"readings_request_limit={READINGS_LIMIT}")
        for label, requests in (
            (RESULT_LIST, self._lab_requests(results)),
            (FLOWSHEETS, self._measurement_requests(sheets)),
            (REFERRALS, self._referral_requests(referrals)),
            (VISITS, self._visit_requests(visits, token)),
        ):
            for index, (path, data) in enumerate(requests):
                if index == DETAIL_LIMIT:
                    self._observe("targeted_read_limit", label, f"detail_limit={DETAIL_LIMIT}")
                    break
                self._read(path, token, data)
        return self.errors

    @staticmethod
    def _lab_requests(results: dict):
        for group in object_items(results.get("newResultGroups")):
            key = string_id(group.get("key"))
            if not key:
                continue
            common = {"organizationID": string_id(group.get("organizationID")) or "", "PageNonce": ""}
            if group.get("isInpatient") is True:
                order_ids = group.get("resultList")
                for order in order_ids if isinstance(order_ids, list) else ():
                    if string_id(order):
                        yield INPATIENT_DETAILS, {**common, "orderKey": order, "referenceID": key}
            else:
                yield LAB_DETAILS, {**common, "csn": key}

    @staticmethod
    def _measurement_requests(sheets: dict):
        end = datetime.now(timezone.utc).isoformat()
        for sheet in object_items(sheets.get("flowsheets")):
            episode = string_id(sheet.get("episodeId"))
            if episode and not sheet.get("readings") and sheet.get("hasMoreData") is not False:
                yield READINGS, {"episodeId": episode, "endInstantIso": end, "numReadings": READINGS_LIMIT}

    @staticmethod
    def _referral_requests(referrals: dict):
        for referral in object_items(referrals.get("referralList")):
            ref = string_id(referral.get("internalId"))
            if ref:
                yield REFERRAL_DETAILS, {"RflId": ref, "GetFullRFL": True}

    def _visit_requests(self, visits: dict, token: str):
        # Bound this independently since each visit may require three reads.
        for index, visit in enumerate(object_items(visits.get("pastVisitsList"))):
            if index == DETAIL_LIMIT // 3:
                self._observe("targeted_read_limit", VISITS, "visit_detail_limit")
                break
            csn = string_id(visit.get("csn"))
            if not csn or visit.get("isCanceled") or visit.get("isNoShow"):
                continue
            notes = self._read(VISIT_NOTES, token, {"CSN": csn, "FromPvdPage": True})
            if not any(note.get("isNoteSensitive") is not True
                       for note in object_items(notes.get("noteList"))):
                continue
            organization = as_object(visit.get("organization"))
            details = self._read(VISIT_DETAILS, token, {
                "csn": csn, "eorgID": string_id(organization.get("organizationId")) or "",
            })
            if details.get("isEncounterSensitive") is True:
                continue
            report = as_object(as_object(details.get("notesInfo")).get("notesReport"))
            report_id = string_id(report.get("reportID"))
            if report_id:
                yield NOTE_REPORT, {
                    "reportID": report_id, "reportMnemonic": string_id(report.get("reportMnemonic")) or "",
                    "contextID": string_id(report.get("reportContext")) or "",
                    "contextINI": "", "csn": csn, "isFullReportPage": False,
                    "nonce": "", "uniqueClass": "", "assumedVariables": {},
                }
