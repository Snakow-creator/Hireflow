import asyncio
import csv
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path

import httpx

from hireflow.api import create_app
from hireflow.backup import copy_database
from hireflow.config import Settings
from hireflow.metrics import read_database, run_metric
from hireflow.pipeline import build
from hireflow.quality import (
    APPLICATION_FIELDS,
    CANDIDATE_FIELDS,
    EMPLOYER_FIELDS,
    InputError,
    VACANCY_FIELDS,
)


def csv_file(path, fields, rows):
    with path.open("w", encoding="utf-8", newline="") as buffer:
        writer = csv.writer(buffer)
        writer.writerow(fields)
        writer.writerows(rows)


def application(key, candidate, vacancy, *events):
    return dict(zip(APPLICATION_FIELDS, (
        key, candidate, vacancy, events[0][1], events[-1][0],
        [{"stage": stage, "changed_at": changed} for stage, changed in events], "site",
    )))


class HireFlowTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.paths = {
            "employers": root / "employers.csv",
            "vacancies_batch1": root / "vacancies_batch1.csv",
            "vacancies_batch2": root / "vacancies_batch2.json",
            "candidates": root / "candidates.csv",
            "applications": root / "applications.ndjson",
        }
        self.settings = Settings(self.paths, root / "data.sqlite", root / "reports", date(2026, 10, 19), 90, 30)
        csv_file(self.paths["employers"], EMPLOYER_FIELDS, [(1, "Demo", "IT", "MSK", "малый")])
        csv_file(self.paths["candidates"], CANDIDATE_FIELDS, [
            (1, "SECRET_PERSON", "+7 999 111 22 33", "secret@example.test", "Москва",
             "Связь: secret@example.test, +7 999 111 22 33", "2025-01-01"),
            (2, "", "", "", "", "", ""),
        ])
        self.old_vacancy = (1, 1, "Разработчик", "Разработка", "MSK", "archived", "2026-01-01", "2026-01-21")
        csv_file(self.paths["vacancies_batch1"], VACANCY_FIELDS + ("salary_range",), [
            (*self.old_vacancy, "80000-120000"),
            (2, 1, "Инженер", "Разработка", "Moscow", "open", "2026-01-01", "", ""),
        ])
        self.new_vacancy = dict(zip(VACANCY_FIELDS, (
            1, 1, "Разработчик", "Разработка", "г. Москва", "closed", "2026-01-01", "2026-01-11",
        )))
        self.new_vacancy.update(salary={"min": -1, "max": 12, "currency": "RUB"}, work_format="office")
        self.paths["vacancies_batch2"].write_text(json.dumps([self.new_vacancy]), encoding="utf-8")

        hire = application(
            10, 1, 1, ("response", "2026-01-01"), ("viewed", "2026-01-02"),
            ("interview", "2026-01-03"), ("offer", "2026-01-08"), ("hired", "2026-01-11"),
        )
        hire_two = application(
            11, 1, 1, ("response", "2026-01-02"), ("viewed", "2026-01-02"),
            ("interview", "2026-01-03"), ("offer", "2026-01-06"), ("hired", "2026-01-07"),
        )
        rows = [
            {**hire, "application_id": 20},
            hire_two,
            application(12, 2, 2, ("response", "2026-01-03"), ("viewed", "2026-01-05"), ("rejected", "2026-01-08")),
            application(13, 2, 2, ("response", "2026-09-19")),
            application(14, 2, 99, ("response", "2026-01-02")),
            application(15, 2, 2, ("response", "2026-02-02"), ("viewed", "2026-02-01")),
            application(16, 2, 2, ("response", "2026-09-20")),
            application(17, 2, 2, ("response", "2026-01-04"), ("rejected", "2026-01-08")),
            application(18, 2, 2, ("response", "2026-01-05"), ("viewed", "2026-01-06"), ("rejected", "2026-01-08")),
            hire,
        ]
        self.paths["applications"].write_text("\n".join(map(json.dumps, rows)) + "\nnot-json\n", encoding="utf-8")
        self.report_dir = build(self.settings)

    def read_report(self, name):
        return json.loads((self.report_dir / f"{name}.json").read_text())

    def test_quality_and_audit(self):
        profile = self.read_report("profile")
        self.assertEqual(profile["overlapping_vacancy_keys"], 1)
        self.assertEqual(profile["sources"]["applications"]["duplicate_business_rows"], 1)
        self.assertEqual(profile["sources"]["applications"]["anomalies"]["history_before_application"], 1)
        self.assertEqual(profile["sources"]["candidates"]["contact_findings"],
                         {"resume_rows_with_phone": 1, "resume_rows_with_email": 1})
        manifest = self.read_report("run")
        self.assertEqual(manifest["balance"]["applications"],
                         {"input": 11, "accepted": 7, "duplicate": 1, "superseded": 0, "rejected": 3})
        self.assertEqual(manifest["reasons"]["negative_salary"], 1)
        support = self.read_report("comparison")["support"]["changes"]
        joined = next(row for row in support if row["vacancy_id"] == 1)
        self.assertEqual(joined["before"]["extra_vacancy_join_rows"], 3)
        self.assertEqual(joined["removed_from_source"], {"duplicate_application": 1})
        self.assertIn(joined, self.read_report("support"))
        with read_database(self.settings.database) as db:
            self.assertEqual(db.execute("SELECT salary_min, salary_max, salary_currency FROM vacancies WHERE vacancy_id=1").fetchone(),
                             (None, None, None))
            self.assertEqual(db.execute("SELECT is_stale FROM vacancies WHERE vacancy_id=2").fetchone(), (1,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM applications WHERE application_id=20").fetchone(), (0,))

    def test_expected_aggregates(self):
        self.assertEqual(self.read_report("closure"), [
            {"employer_id": 1, "category": "Разработка", "mean_days": 10.0, "sample_size": 1, "excluded_count": 1},
        ])
        self.assertEqual([row["reached_count"] for row in self.read_report("funnel")], [7, 4, 2, 2, 2])
        self.assertEqual(self.read_report("time_to_hire"), [
            {"category": "Разработка", "median_days": 7.5, "sample_size": 2},
        ])
        response, viewed, interview, _ = self.read_report("dropoffs")
        self.assertEqual((response["rejected_applications"], response["stalled_applications"]), (1, 1))
        self.assertEqual((viewed["rejected_applications"], viewed["rejected_candidates"]), (2, 1))
        self.assertTrue(response["is_max_dropoff"])
        self.assertTrue(viewed["is_max_dropoff"])
        self.assertFalse(interview["is_max_dropoff"])

    def test_rebuild_backup_and_failed_publication(self):
        original = self.settings.database
        run_id = self.read_report("run")["run_id"]
        second = build(self.settings)
        self.assertNotEqual(second, self.report_dir)
        with read_database(original) as db:
            snapshot = db.execute("SELECT * FROM applications ORDER BY record_id").fetchall()
            self.assertNotEqual(run_id, db.execute("SELECT run_id FROM publication").fetchone()[0])
        for name in ("funnel", "dropoffs", "time_to_hire", "support", "closure", "comparison"):
            self.assertEqual((second / f"{name}.json").read_bytes(), (self.report_dir / f"{name}.json").read_bytes())
        backup = original.with_name("backup.sqlite")
        restored = original.with_name("restored.sqlite")
        copy_database(original, backup)
        copy_database(backup, restored)
        with read_database(restored) as db:
            self.assertEqual(snapshot, db.execute("SELECT * FROM applications ORDER BY record_id").fetchall())
            for metric in ("funnel", "dropoffs", "time_to_hire"):
                self.assertEqual(run_metric(db, metric, "2026-10-19"), self.read_report(metric))
        before = original.read_bytes()
        self.paths["candidates"].unlink()
        with self.assertRaises(InputError):
            build(self.settings)
        self.assertEqual(original.read_bytes(), before)

    def test_conflicting_vacancy_versions(self):
        self.new_vacancy["published_at"] = "2026-01-02"
        self.paths["vacancies_batch2"].write_text(json.dumps([self.new_vacancy]), encoding="utf-8")
        run = build(self.settings)
        log = json.loads((run / "run.json").read_bytes())
        self.assertEqual(log["reasons"]["vacancy_identity_conflict"], 2)
        with read_database(self.settings.database) as db:
            self.assertFalse(db.execute("SELECT 1 FROM vacancies WHERE vacancy_id=1").fetchone())

    def test_api_and_privacy(self):
        async def requests():
            transport = httpx.ASGITransport(app=create_app(self.settings.database))
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                for path, metric in (("/funnel", "funnel"), ("/time-to-hire", "time_to_hire"), ("/dropoffs", "dropoffs")):
                    response = await client.get(path)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["rows"], self.read_report(metric))
                    self.assertEqual(response.json()["as_of"], "2026-10-19")
                    self.assertTrue(response.json()["published_at"])
                subset = await client.get("/time-to-hire", params={"date_from": "2026-01-02", "date_to": "2026-01-02"})
                self.assertEqual(subset.json()["rows"][0]["median_days"], 5.0)
                filtered = await client.get("/dropoffs", params={"region": "Москва", "category": "Разработка"})
                self.assertEqual(filtered.json()["rows"], self.read_report("dropoffs"))
                empty = await client.get("/funnel", params={"date_from": "2026-10-19"})
                self.assertEqual(empty.status_code, 200)
                self.assertEqual(empty.json()["rows"], [])
                for path in (
                    "/funnel?date_from=2026-02-30", "/funnel?date_from=2026-01-02&date_to=2026-01-01",
                    "/time-to-hire?category=bad", "/dropoffs?region=bad",
                ):
                    invalid = await client.get(path)
                    self.assertEqual(invalid.status_code, 422)
                    self.assertTrue(invalid.json()["detail"])
        asyncio.run(requests())
        for file in [self.settings.database, *self.report_dir.iterdir()]:
            content = file.read_bytes()
            for secret in (b"SECRET_PERSON", b"secret@example.test", b"+7 999 111 22 33"):
                self.assertNotIn(secret, content, file.name)
        with closing(sqlite3.connect(self.settings.database)) as db:
            names = [row[1] for row in db.execute("PRAGMA table_info(candidates)")]
            self.assertEqual(names, ["candidate_id"])


if __name__ == "__main__":
    unittest.main()
