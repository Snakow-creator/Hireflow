import sqlite3
from pathlib import Path

from fastapi import FastAPI, HTTPException

from .config import CATEGORIES, REGIONS, UNKNOWN, load_settings
from .metrics import read_database, run_metric
from .quality import calendar_date


def create_app(database: Path | None = None):
    db_path = database if database is not None else load_settings().database
    app = FastAPI(title="HireFlow Analytics", version="1.0")

    def result(metric, date_from, date_to, category, region=None):
        for name, value in (("date_from", date_from), ("date_to", date_to)):
            if value is not None and calendar_date(value) is None:
                raise HTTPException(422, f"{name}: укажите дату в формате YYYY-MM-DD.")
        if category is not None and category not in (*CATEGORIES, UNKNOWN):
            raise HTTPException(422, "Неизвестная категория вакансии.")
        if region is not None and region not in (*REGIONS, UNKNOWN):
            raise HTTPException(422, "Неизвестный регион.")
        try:
            with read_database(db_path) as db:
                metadata = db.execute("SELECT as_of, published_at FROM publication").fetchone()
                if metadata is None:
                    raise HTTPException(503, "Витрина пока не опубликована.")
                as_of, published_at = metadata
                if date_from and date_from > (date_to or as_of):
                    raise HTTPException(422, "Начало периода должно быть не позднее конца.")
                rows = run_metric(db, metric, as_of, date_from, date_to, category, region)
        except sqlite3.Error:
            raise HTTPException(503, "Опубликованная база недоступна.") from None
        return {"as_of": as_of, "published_at": published_at, "rows": rows}

    @app.get("/funnel", summary="Конверсия по стадиям")
    def funnel(date_from: str | None = None, date_to: str | None = None, category: str | None = None):
        return result("funnel", date_from, date_to, category)

    @app.get("/time-to-hire", summary="Медианное время от отклика до найма")
    def time_to_hire(date_from: str | None = None, date_to: str | None = None, category: str | None = None):
        return result("time_to_hire", date_from, date_to, category)

    @app.get("/dropoffs", summary="Подтверждённые отказы и зависшие отклики")
    def dropoffs(
        date_from: str | None = None,
        date_to: str | None = None,
        category: str | None = None,
        region: str | None = None,
    ):
        return result("dropoffs", date_from, date_to, category, region)

    return app
