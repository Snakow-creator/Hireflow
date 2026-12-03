import fcntl
import json
import os
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .config import CATEGORY_MAP, STATUSES, UNKNOWN, load_settings
from .metrics import KEYS, SQL, run_metric
from .quality import TERMINAL, InputError, calendar_date, canonical_region, identifier, profile_sources, read_records, string
from .transform import VACANCY_SOURCES, clean_data


def write_json(path, content):
    path.write_text(json.dumps(content, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def iso_or_none(value):
    parsed = calendar_date(value)
    return parsed.isoformat() if parsed else None


def stage_raw(db, sources, settings):
    for source, key in (("employers", "employer_id"), ("candidates", "candidate_id")):
        statement = "INSERT INTO employers VALUES (?)" if source == "employers" else "INSERT INTO candidates VALUES (?)"
        db.executemany(statement, ((identifier(record.values.get(key)),) for record in sources[source]))
    for source in VACANCY_SOURCES:
        for record in sources[source]:
            row = record.values
            category = row.get("category")
            region = row.get("region")
            db.execute("INSERT INTO vacancies VALUES (?, ?, ?, ?, ?, ?, ?)", (
                identifier(row.get("vacancy_id")), identifier(row.get("employer_id")),
                category if string(category).casefold() in CATEGORY_MAP else UNKNOWN,
                region if canonical_region(region) != UNKNOWN else UNKNOWN,
                string(row.get("status")), iso_or_none(row.get("published_at")), iso_or_none(row.get("closed_at")),
            ))
    for record in sources["applications"]:
        row = record.values
        applied = calendar_date(row.get("applied_at"))
        stage = row.get("stage")
        stalled = bool(applied and stage in STATUSES and stage not in TERMINAL
                       and (settings.as_of - applied).days >= settings.stalled_application_days)
        db.execute("INSERT INTO applications VALUES (?, ?, ?, ?, ?, ?, ?)", (
            record.number, identifier(row.get("application_id")), identifier(row.get("candidate_id")),
            identifier(row.get("vacancy_id")), applied.isoformat() if applied else None, string(stage), stalled,
        ))
        events = row.get("stage_history")
        if isinstance(events, list):
            db.executemany("INSERT INTO stage_events VALUES (?, ?, ?, ?)", (
                (record.number, index, string(event.get("stage")), iso_or_none(event.get("changed_at")))
                for index, event in enumerate(events) if isinstance(event, dict)
            ))


def compare_metrics(raw, clean, settings, audit):
    report = {}
    reconciliation = []
    reason_by_vacancy = defaultdict(Counter)
    for issue in audit.issues:
        if issue["source"] == "applications" and issue["outcome"] in ("duplicate", "rejected"):
            reason_by_vacancy[issue["vacancy_id"]][issue["reason"]] += 1

    as_of = settings.as_of.isoformat()
    for name, fields in KEYS.items():
        before = {tuple(row[key] for key in fields): row for row in run_metric(raw, name, as_of)}
        after = {tuple(row[key] for key in fields): row for row in run_metric(clean, name, as_of)}
        changed = []
        for key in sorted(before.keys() | after.keys(), key=lambda value: tuple(str(part) for part in value)):
            left, right = before.get(key), after.get(key)
            if left == right and name != "support":
                continue
            cols = (left or right).keys() - set(fields)
            delta = {}
            for column in sorted(cols):
                old = (left or {}).get(column)
                new = (right or {}).get(column)
                if (old is None or type(old) in (int, float)) and (new is None or type(new) in (int, float)):
                    if column.endswith(("_count", "_size", "_rows")) or column in (
                        "rejected_candidates", "rejected_applications", "stalled_applications",
                        "vacancy_not_found", "candidate_not_found", "rows_after_inner_joins", "input_rows_lost_in_joins",
                    ):
                        delta[column] = (new or 0) - (old or 0)
                    elif old is not None and new is not None:
                        delta[column] = round(new - old, 6)
            entry = {**dict(zip(fields, key)), "before": left, "after": right, "delta": delta}
            if name == "support":
                entry["removed_from_source"] = dict(reason_by_vacancy[key[0]])
                reconciliation.append(entry)
            if left != right:
                changed.append(entry)
        report[name] = {
            "groups_before": len(before), "groups_after": len(after),
            "changed_groups": len(changed), "changes": changed,
        }
    return report, reconciliation


def verify(db, balance):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite integrity check failed.")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Foreign key check failed.")
    expected = {
        "employers": balance["employers"]["accepted"],
        "candidates": balance["candidates"]["accepted"],
        "vacancies": sum(balance[source]["accepted"] for source in VACANCY_SOURCES),
        "applications": balance["applications"]["accepted"],
        "application_facts": balance["applications"]["accepted"],
    }
    for table, count in expected.items():
        if db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] != count:
            raise ValueError(f"Unexpected row balance in {table}.")
    if db.execute("SELECT COUNT(*) FROM application_facts WHERE response IS NOT 1").fetchone()[0]:
        raise ValueError("An accepted application has no response stage.")


def build(settings):
    settings.database.parent.mkdir(parents=True, exist_ok=True)
    lock_path = settings.database.with_suffix(settings.database.suffix + ".lock")
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return build_locked(settings)


def build_locked(settings):
    run_id = uuid4().hex
    report_dir = settings.reports / run_id
    report_dir.mkdir(parents=True)
    temporary = settings.database.with_name(f".{settings.database.name}.{run_id}.tmp")
    manifest = {
        "run_id": run_id, "as_of": settings.as_of.isoformat(),
        "started_at": datetime.now(UTC).isoformat(),
        "stale_vacancy_days": settings.stale_vacancy_days,
        "stalled_application_days": settings.stalled_application_days,
        "inputs": {},
        "database": str(settings.database),
    }
    try:
        sources = {}
        for source, path in settings.paths.items():
            records, digest = read_records(path, source)
            sources[source] = records
            manifest["inputs"][source] = {"file": path.name, "sha256": digest, "rows": len(records)}
        write_json(report_dir / "profile.json", profile_sources(sources, settings.as_of))

        views = (SQL / "views.sql").read_text(encoding="utf-8")
        with closing(sqlite3.connect(":memory:")) as raw, closing(sqlite3.connect(temporary)) as clean:
            raw.executescript((SQL / "raw_schema.sql").read_text(encoding="utf-8") + views)
            stage_raw(raw, sources, settings)
            clean.executescript((SQL / "schema.sql").read_text(encoding="utf-8") + views)
            audit = clean_data(clean, sources, settings)
            balance = audit.summary(sources)
            manifest["balance"] = balance
            manifest["reasons"] = dict(Counter(issue["reason"] for issue in audit.issues))
            with (report_dir / "issues.jsonl").open("w", encoding="utf-8") as log:
                for issue in audit.issues:
                    log.write(json.dumps(issue, ensure_ascii=False) + "\n")
            verify(clean, balance)
            compare, reconciliation = compare_metrics(raw, clean, settings, audit)
            write_json(report_dir / "comparison.json", compare)
            write_json(report_dir / "support.json", reconciliation)
            for name in KEYS:
                if name != "support":
                    write_json(report_dir / f"{name}.json", run_metric(clean, name, manifest["as_of"]))
            published_at = datetime.now(UTC).isoformat()
            clean.execute("INSERT INTO publication VALUES (?, ?, ?)", (run_id, manifest["as_of"], published_at))
            clean.commit()
        manifest.update(status="published", published_at=published_at)
        write_json(report_dir / "run.json", manifest)
        # This is the sole publication step. Reports are already complete.
        os.replace(temporary, settings.database)
        return report_dir
    except Exception as error:
        manifest.update(status="failed", error=str(error) if isinstance(error, InputError) else type(error).__name__)
        write_json(report_dir / "run.json", manifest)
        raise
    finally:
        temporary.unlink(missing_ok=True)


def main():
    try:
        report = build(load_settings())
    except InputError as error:
        print(f"Ошибка входных данных: {error}", file=sys.stderr)
        return 1
    except (OSError, ValueError, sqlite3.Error, KeyError) as error:
        print(f"Сбой конвейера ({type(error).__name__}). Проверьте конфигурацию и журнал запуска.", file=sys.stderr)
        return 1
    print(f"Версия опубликована. Отчёты: {report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
