from collections import Counter, defaultdict

from .config import CATEGORY_MAP, UNKNOWN
from .quality import (
    TERMINAL,
    business_signature,
    calendar_date,
    canonical_region,
    group_keys,
    identifier,
    missing,
    salary_fields,
    string,
    valid_history,
)


VACANCY_SOURCES = ("vacancies_batch1", "vacancies_batch2")


class Audit:
    def __init__(self):
        self.outcomes = {}
        self.issues = []

    def finish(self, source, record, outcome, reason=None, kept=None):
        key = (source, record.number)
        if key in self.outcomes:
            raise ValueError("A source record has more than one final outcome.")
        self.outcomes[key] = outcome
        if reason:
            self.notice(source, record, reason, outcome, kept)

    def notice(self, source, record, reason, outcome="adjusted", kept=None):
        entry = {"source": source, "row": record.number, "outcome": outcome, "reason": reason}
        if source == "applications":
            entry["vacancy_id"] = identifier(record.values.get("vacancy_id"))
        if kept is not None:
            entry["kept_source_row"] = kept
        self.issues.append(entry)

    def summary(self, sources):
        result = {}
        for source, records in sources.items():
            counts = Counter(self.outcomes[(source, record.number)] for record in records)
            if sum(counts.values()) != len(records):
                raise ValueError("Source row balance does not reconcile.")
            result[source] = {"input": len(records), **{key: counts[key] for key in ("accepted", "duplicate", "superseded", "rejected")}}
        return result


def clean_reference(db, sources, source, key, audit):
    seen = set()
    for record in sources[source]:
        row = record.values
        value = identifier(row.get(key))
        name = string(row.get("name"))
        if record.malformed:
            audit.finish(source, record, "rejected", "malformed_row")
        elif value is None or (source == "employers" and not name):
            audit.finish(source, record, "rejected", "invalid_reference_record")
        elif value in seen:
            audit.finish(source, record, "duplicate", "duplicate_reference_key")
        else:
            if source == "employers":
                db.execute("INSERT INTO employers VALUES (?, ?)", (value, name))
            else:
                db.execute("INSERT INTO candidates VALUES (?)", (value,))
            audit.finish(source, record, "accepted")
            seen.add(value)
    return seen


def vacancy_values(row, source, settings, employers):
    vacancy_id = identifier(row.get("vacancy_id"))
    employer_id = identifier(row.get("employer_id"))
    published = calendar_date(row.get("published_at"))
    status = row.get("status")
    if not vacancy_id or not string(row.get("title")) or status not in ("open", "closed", "archived"):
        return None, ["invalid_vacancy_fields"]
    if employer_id not in employers:
        return None, ["employer_not_found"]
    if published is None or published > settings.as_of:
        return None, ["invalid_publication_date"]

    notices = []
    closed = calendar_date(row.get("closed_at"))
    if status == "open":
        if not missing(row.get("closed_at")):
            notices.append("unexpected_closure_date")
        closed = None
    elif closed is None or not published <= closed <= settings.as_of:
        notices.append("missing_or_invalid_closure_date")
        closed = None

    low, high, currency, salary_issue = salary_fields(source, row)
    if salary_issue:
        notices.append(salary_issue)
    category = CATEGORY_MAP.get(string(row.get("category")).casefold(), UNKNOWN)
    region = canonical_region(row.get("region"))
    if category == UNKNOWN:
        notices.append("unknown_category")
    if region == UNKNOWN:
        notices.append("unknown_region")
    work_format = string(row.get("work_format")) or None
    if work_format not in (None, "office", "remote", "hybrid"):
        notices.append("unknown_work_format")
        work_format = None
    stale = status == "open" and (settings.as_of - published).days >= settings.stale_vacancy_days
    return (
        vacancy_id, employer_id, category, region, status, published.isoformat(),
        closed.isoformat() if closed else None, low, high, currency, work_format, stale, source
    ), notices


def clean_vacancies(db, sources, settings, employers, audit):
    versions = defaultdict(list)
    for source in VACANCY_SOURCES:
        for record in sources[source]:
            if record.malformed:
                audit.finish(source, record, "rejected", "malformed_row")
                continue
            values, notices = vacancy_values(record.values, source, settings, employers)
            if values is None:
                audit.finish(source, record, "rejected", notices[0])
                continue
            versions[values[0]].append((source, record, values, notices))

    valid_ids = set()
    for vacancy_id, options in versions.items():
        if len({(values[1], values[5]) for _, _, values, _ in options}) > 1:
            for source, record, _, _ in options:
                audit.finish(source, record, "rejected", "vacancy_identity_conflict")
            continue
        # Newer batch wins. The first row in the same batch is deterministic.
        winner = max(options, key=lambda option: (option[0], -option[1].number))
        for option in options:
            source, record, values, notices = option
            if option is winner:
                db.execute("INSERT INTO vacancies VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", values)
                audit.finish(source, record, "accepted")
                for notice in notices:
                    audit.notice(source, record, notice)
                valid_ids.add(vacancy_id)
            else:
                audit.finish(source, record, "superseded", "superseded_vacancy_version")
    return valid_ids


def invalid_application(row, settings, candidates, vacancies):
    vacancy_id = identifier(row.get("vacancy_id"))
    candidate_id = identifier(row.get("candidate_id"))
    applied = calendar_date(row.get("applied_at"))
    if vacancy_id not in vacancies:
        return None, "vacancy_not_found"
    if candidate_id not in candidates:
        return None, "candidate_not_found"
    if applied is None or applied > settings.as_of:
        return None, "invalid_application_date"
    events, issue = valid_history(row, applied, settings.as_of)
    if issue:
        return None, issue
    return (vacancy_id, candidate_id, applied, events), None


def clean_applications(db, records, settings, candidates, vacancies, audit):
    source = "applications"
    grouped = group_keys(records, "application_id")
    for record in records:
        if record.malformed:
            audit.finish(source, record, "rejected", "malformed_row")
        elif identifier(record.values.get("application_id")) is None:
            audit.finish(source, record, "rejected", "invalid_application_id")

    business_keys = {}
    for application_id, options in sorted(grouped.items()):
        if len({business_signature(record.values) for record in options}) > 1:
            for record in options:
                audit.finish(source, record, "rejected", "application_id_conflict")
            continue
        for record in options:
            row = record.values
            signature = business_signature(row)
            if signature in business_keys:
                audit.finish(source, record, "duplicate", "duplicate_application", business_keys[signature])
                continue
            business_keys[signature] = record.number
            values, issue = invalid_application(row, settings, candidates, vacancies)
            if issue:
                audit.finish(source, record, "rejected", issue)
                continue
            vacancy_id, candidate_id, applied, events = values
            stage = row["stage"]
            stalled = stage not in TERMINAL and (settings.as_of - applied).days >= settings.stalled_application_days
            channel = string(row.get("source"))
            if channel not in ("site", "mobile", "referral"):
                channel = "unknown"
                audit.notice(source, record, "unknown_application_channel")
            db.execute(
                "INSERT INTO applications VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (record.number, application_id, candidate_id, vacancy_id, applied.isoformat(), stage, channel, stalled),
            )
            db.executemany(
                "INSERT INTO stage_events VALUES (?, ?, ?, ?)",
                ((record.number, index, name, changed) for index, (name, changed) in enumerate(events)),
            )
            audit.finish(source, record, "accepted")


def clean_data(db, sources, settings):
    audit = Audit()
    employers = clean_reference(db, sources, "employers", "employer_id", audit)
    candidates = clean_reference(db, sources, "candidates", "candidate_id", audit)
    vacancies = clean_vacancies(db, sources, settings, employers, audit)
    clean_applications(db, sources["applications"], settings, candidates, vacancies, audit)
    return audit
