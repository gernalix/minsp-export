"""Structured projections of MinSP JSON, with pointers into the raw response."""

from __future__ import annotations

from .portal_reads import (
    FLOWSHEETS, HEALTH_ISSUES, INPATIENT_DETAILS, LAB_DETAILS, NOTE_REPORT,
    READINGS, REFERRALS, VISIT_NOTES, VISITS, as_object,
)


def objects_at(value):
    if isinstance(value, list):
        yield from ((index, item) for index, item in enumerate(value) if isinstance(item, dict))


def lab_records(payload):
    for index, result in objects_at(payload.get("results")):
        path = f"$.results[{index}]"
        metadata = as_object(result.get("orderMetadata"))
        date = metadata.get("prioritizedInstantISO") or metadata.get("latestUpdateInstantISO")
        study = as_object(result.get("studyResult"))
        for section in ("impression", "narrative", "combinedRTFNarrativeImpression"):
            fragment = as_object(study.get(section))
            html = fragment.get("contentAsHtml")
            text = fragment.get("contentAsString")
            if fragment.get("hasContent") is not False and (html or text):
                yield f"{path}.studyResult.{section}", "imaging_report", {
                    "title": result.get("name"), "date": date, "html": html, "report": text,
                }
        for component_index, component in objects_at(result.get("resultComponents")):
            info = as_object(component.get("componentInfo"))
            value = as_object(component.get("componentResultInfo"))
            name = info.get("name") or info.get("commonName")
            if not name or value.get("value") in (None, ""):
                continue
            yield f"{path}.resultComponents[{component_index}]", "lab_result", {
                "testName": name,
                "date": date,
                "value": value["value"],
                "unit": info.get("units"),
                "referenceRange": as_object(value.get("referenceRange")).get("formattedReferenceRange"),
                "abnormalFlag": value.get("abnormalFlagCategoryValue") or (True if result.get("isAbnormal") else None),
            }


def measurement_records(payload, endpoint):
    if endpoint == READINGS:
        sheets = [("$.flowsheet", as_object(payload.get("flowsheet")))]
    else:
        sheets = [(f"$.flowsheets[{idx}]", sheet) for idx, sheet in objects_at(payload.get("flowsheets"))]
    for path, sheet in sheets:
        rows = {item["id"]: item for _, item in objects_at(sheet.get("rows"))
                if isinstance(item.get("id"), str)}
        for index, reading in objects_at(sheet.get("readings")):
            row_id = reading.get("rowId")
            row = rows.get(row_id, {}) if isinstance(row_id, str) else {}
            value = reading.get("stringValue")
            if value in ("", None):
                value = reading.get("numericValue")
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                yield f"{path}.readings[{index}]", "measurement", {
                    "title": row.get("name") or sheet.get("name"),
                    "date": reading.get("instantTakenIso"), "value": value,
                    "unit": row.get("unitsDisplayName"),
                }


def portal_records(endpoint, payload):
    if not isinstance(payload, dict):
        return
    if endpoint in {LAB_DETAILS, INPATIENT_DETAILS}:
        yield from lab_records(payload)
    elif endpoint in {FLOWSHEETS, READINGS}:
        yield from measurement_records(payload, endpoint)
    elif endpoint == REFERRALS:
        for index, item in objects_at(payload.get("referralList")):
            yield f"$.referralList[{index}]", "referral", {
                "title": item.get("referredToProviderName") or item.get("referredToFacility"),
                "date": item.get("start") or item.get("creationDate"),
                "endDate": item.get("end"), "status": item.get("statusString"),
                "referredBy": item.get("referredByProviderName"),
            }
    elif endpoint == HEALTH_ISSUES:
        for index, item in objects_at(payload.get("dataList")):
            issue = as_object(item.get("healthIssueItem")) or as_object(item.get("localItem"))
            if issue.get("name"):
                yield f"$.dataList[{index}]", "diagnosis", {
                    "title": issue["name"], "date": issue.get("formattedDateNoted"),
                }
    elif endpoint == VISITS:
        for field, category in (("pastVisitsList", "encounter"), ("upcomingVisitsList", "appointment")):
            for index, item in objects_at(payload.get(field)):
                date = item.get("instant")
                department = as_object(item.get("primaryDepartment")).get("name")
                yield f"$.{field}[{index}]", category, {
                    "title": item.get("visitTypeName"), "date": date, "startAt": date,
                    "department": department, "location": department,
                    "provider": item.get("primaryProviderName"),
                    "status": "canceled" if item.get("isCanceled") else "no_show" if item.get("isNoShow") else None,
                }
    elif endpoint == VISIT_NOTES:
        for index, item in objects_at(payload.get("noteList")):
            if item.get("isNoteSensitive") is not True:
                yield f"$.noteList[{index}]", "clinical_note", {
                    "title": item.get("displayName"), "date": item.get("iso"),
                    "author": as_object(item.get("provider")).get("name"),
                }
    elif endpoint == NOTE_REPORT and isinstance(payload.get("reportContent"), str):
        yield "$.reportContent", "clinical_note", {
            "title": "Visit notes", "html": payload["reportContent"],
        }
