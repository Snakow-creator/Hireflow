"""Optional local-only classification of sanitized vacancy titles."""

import argparse
import hashlib
import json
import os
import re
from collections import Counter, defaultdict
from pathlib import Path

from .config import CATEGORIES, load_settings
from .metrics import read_database
from .pipeline import write_json
from .quality import CONTACT_EMAIL, CONTACT_PHONE, identifier, read_records, string
from .transform import VACANCY_SOURCES


ROLE_TERMS = frozenset("""
backend frontend fullstack java python sql devops qa analyst hr it data
разработчик разработчица инженер программист аналитик архитектор тестировщик
администратор системный младший старший ведущий специалист менеджер
проектов продукта продаж продажам продавец аккаунт клиентами
клиентский консультант оператор маркетолог маркетинг контент рекламы smm seo
копирайтер дизайнер бренд логист логистика доставке курьер водитель
склада склад кладовщик закупкам диспетчер перевозок грузчик комплектовщик
поддержки поддержка клиентов технической сервис сервисный консультант
рекрутер подбору персонала кадров кадровик кадровый hr рекрутмент
производства производство мастер технолог смены сборщик станка линии
рабочий механик электричества монтажник слесарь сварщик упаковщик
""".split())
UNCLASSIFIED = "не определена"


def anonymize_title(title):
    without_contacts = CONTACT_EMAIL.sub(" ", CONTACT_PHONE.sub(" ", title))
    words = re.findall(r"[a-zа-яё]+", without_contacts.casefold())
    return " ".join(word for word in words if word in ROLE_TERMS)


def sample_titles(settings, count):
    catalog = {}
    for source in VACANCY_SOURCES:
        rows, _ = read_records(settings.paths[source], source)
        for row in rows:
            key = source, identifier(row.values.get("vacancy_id"))
            if not row.malformed:
                catalog.setdefault(key, anonymize_title(string(row.values.get("title"))))
    with read_database(settings.database) as db:
        published = db.execute("SELECT as_of FROM publication").fetchone()[0]
        vacancies = db.execute("SELECT vacancy_id, batch, category FROM vacancies").fetchall()
    by_category = defaultdict(list)
    for vacancy_id, batch, category in vacancies:
        title = catalog.get((batch, vacancy_id))
        if title and category in CATEGORIES:
            order = hashlib.sha256(str(vacancy_id).encode()).hexdigest()
            by_category[category].append((order, title, category))
    sample = [(title, category) for category in CATEGORIES
              for _, title, category in sorted(by_category[category])[:count]]
    if not sample:
        raise ValueError("No titles left after sanitization.")
    return published, sample


def classify(model_directory, titles):
    # The model and tokenizer are loaded only from a local directory.
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    from mlx_lm import generate, load

    model, tokenizer = load(str(model_directory))
    labels = (UNCLASSIFIED, *CATEGORIES)
    categories = "; ".join(f"{index}={label}" for index, label in enumerate(labels))
    numbered = "\n".join(f"{index}. {title}" for index, title in enumerate(titles, 1))
    prompt = (
        "Распредели вакансии по категориям. Один код на вакансию. "
        "Выведи один JSON-массив целых кодов в исходном порядке, без текста. "
        f"Коды: {categories}.\n\n{numbered}"
    )
    messages = [{"role": "user", "content": prompt}]
    tokens = tokenizer.apply_chat_template(messages, add_generation_prompt=True, enable_thinking=False)
    completion = generate(model, tokenizer, prompt=tokens, max_tokens=160, verbose=False)
    match = re.search(r"\[\s*\d+(?:\s*,\s*\d+)*\s*\]", completion)
    values = json.loads(match.group()) if match else []
    if len(values) != len(titles):
        raise ValueError("The model did not return one label per title.")
    return [labels[value] if 0 <= value < len(labels) else UNCLASSIFIED for value in values]


def main():
    parser = argparse.ArgumentParser(description="Локальный эксперимент с классификацией вакансий.")
    parser.add_argument("--model-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--per-category", type=int, default=3, choices=range(1, 4))
    args = parser.parse_args()
    if not (args.model_dir / "config.json").is_file():
        parser.error("Укажите локальную папку модели MLX.")
    try:
        as_of, sample = sample_titles(load_settings(), args.per_category)
        predictions = classify(args.model_dir, [title for title, _ in sample])
        rows = [
            {"sanitized_title": title, "expected": category, "predicted": predicted}
            for (title, category), predicted in zip(sample, predictions, strict=True)
        ]
        errors = Counter((row["expected"], row["predicted"]) for row in rows if row["expected"] != row["predicted"])
        correct = len(rows) - sum(errors.values())
        args.output.parent.mkdir(parents=True, exist_ok=True)
        write_json(args.output, {
            "as_of": as_of, "sample_size": len(rows), "correct": correct, "accuracy": correct / len(rows),
            "errors": [{"expected": expected, "predicted": predicted, "count": count}
                       for (expected, predicted), count in errors.most_common()],
            "rows": rows,
        })
    except (OSError, RuntimeError, ValueError, ImportError) as error:
        parser.exit(1, f"Локальный эксперимент завершился ошибкой: {type(error).__name__}.\n{error}\n")
    print(f"Локальный эксперимент: {correct} из {len(rows)}. Отчёт: {args.output}")


if __name__ == "__main__":
    main()
