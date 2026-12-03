import csv
import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date

from .config import CATEGORY_MAP, REGION_MAP, STAGES, STATUSES, UNKNOWN


EMPLOYER_FIELDS = ("employer_id", "name", "industry", "region", "size_category")
VACANCY_FIELDS = ("vacancy_id", "employer_id", "title", "category", "region", "status", "published_at", "closed_at")
CANDIDATE_FIELDS = ("candidate_id", "full_name", "phone", "email", "city", "resume_text", "registered_at")
APPLICATION_FIELDS = ("application_id", "candidate_id", "vacancy_id", "applied_at", "stage", "stage_history", "source")
FIELDS = {
    "employers": EMPLOYER_FIELDS,
    "vacancies_batch1": VACANCY_FIELDS + ("salary_range",),
    "vacancies_batch2": VACANCY_FIELDS + ("salary", "work_format"),
    "candidates": CANDIDATE_FIELDS,
    "applications": APPLICATION_FIELDS,
}
KEYS = {"employers": "employer_id", "candidates": "candidate_id", "applications": "application_id"}
CONTACT_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.\w{2,}", re.IGNORECASE)
CONTACT_PHONE = re.compile(r"(?<!\d)(?:(?:\+?7|8)[\s().-]*)?(?:\d[\s().-]*){9}\d(?!\d)")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
SALARY_RANGE = re.compile(r"\s*(-?\d+)\s*-\s*(-?\d+)\s*")
TERMINAL = ("hired", "rejected")


class InputError(Exception):
    pass


@dataclass
class Record:
    number: int
    values: dict
    malformed: bool = False


def read_records(path, source):
    try:
        content = path.read_bytes()
        stream = io.StringIO(content.decode("utf-8-sig"), newline="")
        records = []
        if source in ("employers", "vacancies_batch1", "candidates"):
            reader = csv.DictReader(stream, strict=True)
            headers = reader.fieldnames or []
            if not set(FIELDS[source]).issubset(headers) or len(headers) != len(set(headers)):
                raise InputError(f"{source}: unexpected CSV headers")
            for values in reader:
                malformed = None in values or any(value is None for value in values.values())
                records.append(Record(reader.line_num, values, malformed))
        elif source == "vacancies_batch2":
            rows = json.load(stream)
            if not isinstance(rows, list):
                raise InputError(f"{source}: expected a JSON array")
            records = [
                Record(number, value if isinstance(value, dict) else {}, not isinstance(value, dict))
                for number, value in enumerate(rows, 1)
            ]
        else:
            for number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    value = json.loads(line)
                except (ValueError, RecursionError):
                    value = None
                records.append(Record(number, value if isinstance(value, dict) else {}, not isinstance(value, dict)))
    except (OSError, UnicodeError, csv.Error, json.JSONDecodeError, RecursionError):
        raise InputError(f"{source}: cannot read source structure") from None
    return records, hashlib.sha256(content).hexdigest()


def missing(value):
    return value is None or (isinstance(value, str) and not value.strip())


def string(value):
    return value.strip() if isinstance(value, str) else ""


def identifier(value):
    value = value if type(value) is int else string(value)
    if isinstance(value, str):
        if not value.isascii() or not value.isdecimal() or len(value) > 32:
            return None
        value = int(value)
    return value if 0 < value <= 2**63 - 1 else None


def calendar_date(value):
    if isinstance(value, str) and DAY.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    return None


def canonical_region(value):
    return REGION_MAP.get(string(value).casefold().removeprefix("г.").strip(), UNKNOWN)


def salary_fields(source, row):
    if source == "vacancies_batch1":
        value = row.get("salary_range")
        if missing(value):
            return None, None, None, None
        match = SALARY_RANGE.fullmatch(value) if isinstance(value, str) else None
        if not match or any(len(bound) > 20 for bound in match.groups()):
            return None, None, None, "invalid_salary"
        low, high = map(int, match.groups())
        currency = "RUB"
    else:
        value = row.get("salary")
        if value is None:
            return None, None, None, None
        if not isinstance(value, dict):
            return None, None, None, "invalid_salary"
        low, high, currency = (value.get(field) for field in ("min", "max", "currency"))
        if missing(low) and missing(high):
            return None, None, None, None
    if any(type(bound) is not int for bound in (low, high)):
        return None, None, None, "invalid_salary"
    if min(low, high) < 0:
        return None, None, None, "negative_salary"
    if low > high or high > 2**63 - 1 or not re.fullmatch(r"[A-Z]{3}", string(currency)):
        return None, None, None, "invalid_salary"
    return low, high, currency, None


def valid_history(row, applied, cutoff):
    events = row.get("stage_history")
    stage = row.get("stage")
    if not isinstance(events, list) or not events or stage not in STATUSES:
        return None, "invalid_history"
    previous = applied
    reached = []
    for index, event in enumerate(events):
        if not isinstance(event, dict) or event.get("stage") not in STATUSES:
            return None, "invalid_history"
        name = event["stage"]
        changed = calendar_date(event.get("changed_at"))
        if changed is None:
            return None, "invalid_history_date"
        if changed < applied:
            return None, "history_before_application"
        if changed < previous or changed > cutoff:
            return None, "history_out_of_order" if changed < previous else "future_history_date"
        if name == "rejected":
            if index == 0 or index != len(events) - 1 or reached[-1][0] == "hired":
                return None, "invalid_history"
        elif index >= len(STAGES) or name != STAGES[index] or (index == 0 and changed != applied):
            return None, "invalid_history"
        reached.append((name, changed.isoformat()))
        previous = changed
    if reached[-1][0] != stage:
        return None, "history_stage_mismatch"
    return reached, None


def business_signature(row):
    history = row.get("stage_history")
    if isinstance(history, list):
        history = [
            [event.get("stage"), event.get("changed_at")] if isinstance(event, dict) else event
            for event in history
        ]
    values = [identifier(row.get(field)) for field in ("candidate_id", "vacancy_id")]
    values.extend(row.get(field) for field in ("applied_at", "source", "stage"))
    return json.dumps([*values, history], sort_keys=True, ensure_ascii=False)


def group_keys(records, field):
    grouped = defaultdict(list)
    for record in records:
        key = identifier(record.values.get(field))
        if not record.malformed and key is not None:
            grouped[key].append(record)
    return grouped


def profile_sources(sources, cutoff):
    employer_ids = set(group_keys(sources["employers"], "employer_id"))
    candidate_ids = set(group_keys(sources["candidates"], "candidate_id"))
    first = set(group_keys(sources["vacancies_batch1"], "vacancy_id"))
    second = set(group_keys(sources["vacancies_batch2"], "vacancy_id"))
    vacancy_ids = first | second
    profiles = {}
    for source, records in sources.items():
        grouped = group_keys(records, KEYS.get(source, "vacancy_id"))
        expected_fields = list(FIELDS[source])
        if source == "vacancies_batch2":
            expected_fields += ["salary.min", "salary.max", "salary.currency"]
        anomaly = Counter()
        references = Counter()
        omissions = dict.fromkeys(expected_fields, 0)
        contacts = {"resume_rows_with_phone": 0, "resume_rows_with_email": 0}
        dup_signatures = Counter()
        scans = [record for record in records if not record.malformed]
        for record in scans:
            row = record.values
            for field in expected_fields:
                if field.startswith("salary."):
                    obj = row.get("salary")
                    value = obj.get(field.split(".")[1]) if isinstance(obj, dict) else None
                else:
                    value = row.get(field)
                omissions[field] += missing(value)
            key = KEYS.get(source, "vacancy_id")
            if identifier(row.get(key)) is None:
                anomaly["invalid_primary_key"] += 1
            if source.startswith("vacancies"):
                references["employer_not_found"] += identifier(row.get("employer_id")) not in employer_ids
                _, _, _, issue = salary_fields(source, row)
                if issue:
                    anomaly[issue] += 1
                published, closed = map(calendar_date, (row.get("published_at"), row.get("closed_at")))
                if published and closed and closed < published:
                    anomaly["closure_before_publication"] += 1
                if canonical_region(row.get("region")) == UNKNOWN:
                    anomaly["unmapped_vacancy_region"] += 1
                if string(row.get("category")).casefold() not in CATEGORY_MAP:
                    anomaly["unknown_vacancy_category"] += 1
                if row.get("status") not in ("open", "closed", "archived"):
                    anomaly["invalid_vacancy_status"] += 1
                date_fields = ("published_at", "closed_at")
            elif source == "applications":
                references["vacancy_not_found"] += identifier(row.get("vacancy_id")) not in vacancy_ids
                references["candidate_not_found"] += identifier(row.get("candidate_id")) not in candidate_ids
                dup_signatures[business_signature(row)] += 1
                applied = calendar_date(row.get("applied_at"))
                if applied:
                    _, issue = valid_history(row, applied, cutoff)
                    if issue:
                        anomaly[issue] += 1
                events = row.get("stage_history")
                if isinstance(events, list):
                    for event in events:
                        changed = calendar_date(event.get("changed_at")) if isinstance(event, dict) else None
                        if changed and applied and changed < applied:
                            anomaly["history_events_before_application"] += 1
                        if changed and changed > cutoff:
                            anomaly["history_events_after_cutoff"] += 1
                date_fields = ("applied_at",)
            elif source == "candidates":
                resume = string(row.get("resume_text"))
                contacts["resume_rows_with_phone"] += bool(CONTACT_PHONE.search(resume))
                contacts["resume_rows_with_email"] += bool(CONTACT_EMAIL.search(resume))
                date_fields = ("registered_at",)
            else:
                date_fields = ()
            for field in date_fields:
                value = row.get(field)
                parsed = calendar_date(value)
                if not missing(value) and parsed is None:
                    anomaly[f"invalid_{field}"] += 1
                if parsed and parsed > cutoff:
                    anomaly[f"future_{field}"] += 1
        total = len(scans)
        info = {
            "rows": len(records),
            "parsed_rows": total,
            "malformed_rows": len(records) - total,
            "missing": {
                field: {"count": count, "fraction_of_parsed": count / total if total else None}
                for field, count in omissions.items()
            },
            "duplicate_key_groups": sum(len(group) > 1 for group in grouped.values()),
            "duplicate_key_rows": sum(len(group) - 1 for group in grouped.values()),
            "anomalies": dict(anomaly),
            "missing_references": dict(references),
        }
        if source == "applications":
            info["duplicate_business_groups"] = sum(count > 1 for count in dup_signatures.values())
            info["duplicate_business_rows"] = sum(count - 1 for count in dup_signatures.values())
        if source == "candidates":
            info["contact_findings"] = contacts
        profiles[source] = info
    return {"sources": profiles, "overlapping_vacancy_keys": len(first & second)}
