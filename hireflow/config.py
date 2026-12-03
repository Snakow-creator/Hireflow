import os
import tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCES = ("employers", "vacancies_batch1", "vacancies_batch2", "candidates", "applications")
CATEGORIES = ("Разработка", "Продажи", "Маркетинг", "Логистика", "Поддержка", "HR", "Производство")
STAGES = ("response", "viewed", "interview", "offer", "hired")
STATUSES = STAGES + ("rejected",)
REGIONS = {
    "Москва": ("msk", "moscow"),
    "Санкт-Петербург": ("spb", "спб", "питер"),
    "Екатеринбург": ("екб",),
    "Новосибирск": ("нск",),
    "Казань": (),
    "Краснодар": (),
    "Нижний Новгород": (),
    "Самара": (),
}
UNKNOWN = "Неизвестно"
REGION_MAP = {
    alias: canonical
    for canonical, aliases in REGIONS.items()
    for alias in (canonical.casefold(), *aliases)
}
CATEGORY_MAP = {category.casefold(): category for category in CATEGORIES}


@dataclass(frozen=True)
class Settings:
    paths: dict[str, Path]
    database: Path
    reports: Path
    as_of: date
    stale_vacancy_days: int
    stalled_application_days: int


def load_settings() -> Settings:
    path = Path(os.environ.get("HIREFLOW_CONFIG", ROOT / "config.toml")).resolve()
    with path.open("rb") as file:
        config = tomllib.load(file)
    input_dir = Path(os.environ.get("HIREFLOW_INPUT_DIR", path.parent / config["input_dir"]))
    stale = config["stale_vacancy_days"]
    stalled = config["stalled_application_days"]
    if any(type(days) is not int or days < 1 for days in (stale, stalled)):
        raise ValueError("Пороги устаревания должны быть положительным целым числом.")
    return Settings(
        paths={name: input_dir / config["files"][name] for name in SOURCES},
        database=Path(os.environ.get("HIREFLOW_DATABASE", path.parent / config["database"])).resolve(),
        reports=(path.parent / config["reports"]).resolve(),
        as_of=date.fromisoformat(config["as_of"]),
        stale_vacancy_days=stale,
        stalled_application_days=stalled,
    )
