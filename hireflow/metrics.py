import sqlite3
from contextlib import closing
from pathlib import Path


SQL = Path(__file__).with_name("sql")
KEYS = {
    "closure": ("employer_id", "category"),
    "funnel": ("category", "stage"),
    "support": ("vacancy_id",),
    "time_to_hire": ("category",),
    "dropoffs": ("category", "region", "stage"),
}
QUERIES = {name: (SQL / f"{name}.sql").read_text(encoding="utf-8") for name in KEYS}


def run_metric(db, name, as_of, date_from=None, date_to=None, category=None, region=None):
    rows = db.execute(
        QUERIES[name],
        {
            "date_from": date_from or "0001-01-01",
            "date_to": date_to or as_of,
            "as_of": as_of,
            "category": category,
            "region": region,
        },
    )
    names = [column[0] for column in rows.description]
    result = [dict(zip(names, row)) for row in rows]
    if name == "dropoffs":
        for row in result:
            row["is_max_dropoff"] = bool(row["is_max_dropoff"])
    return result


def read_database(path):
    return closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True))
