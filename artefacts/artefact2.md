# HireFlow — источники, логическая модель и SQL-анализ

Срез от 19 октября 2026 года содержит **2 803 записи в пяти файлах**.

| Файл | Формат и объём | Единица учёта и ключ |
|---|---|---|
| `employers.csv` | CSV, 60 | Работодатель, `employer_id` |
| `vacancies_batch1.csv` | CSV, 320 | Версия вакансии, `vacancy_id`. Зарплата передаётся строкой |
| `vacancies_batch2.json` | JSON-массив, 184 | Версия вакансии, `vacancy_id`. Зарплата передаётся объектом, отдельно указан формат работы |
| `candidates.csv` | CSV, 700 | Кандидат, `candidate_id`. Для аналитики используется технический идентификатор |
| `applications.ndjson` | JSON Lines, 1 539 | Отклик, `application_id`. Каждая строка содержит один JSON-объект с вложенной историей стадий |

Четыре ключа вакансий присутствуют в обеих партиях. Файл откликов, названный в брифе `applications.jsonl`, в полученной поставке называется `applications.ndjson`.

## Логическая модель

```mermaid
erDiagram
    EMPLOYERS ||--o{ VACANCIES : "публикует"
    VACANCIES ||--o{ APPLICATIONS : "получает"
    CANDIDATES ||--o{ APPLICATIONS : "отправляет"
    EMPLOYERS {
        integer employer_id PK
    }
    VACANCIES {
        integer vacancy_id PK
        integer employer_id FK
        string category
        string region
    }
    CANDIDATES {
        integer candidate_id PK
    }
    APPLICATIONS {
        integer application_id PK
        integer vacancy_id FK
        integer candidate_id FK
        date applied_at
        string stage
    }
```

У работодателя может быть несколько вакансий. У вакансии и у кандидата может быть несколько откликов. Каждый валидный отклик относится к одному кандидату и одной вакансии. В очищенной модели идентификаторы сущностей уникальны. В SQLite история вынесена в `stage_events`. Перед соединением со справочниками из истории формируется один набор признаков на исходную строку отклика, поэтому несколько событий одного отклика не увеличивают счётчик откликов.

## Метод сравнения

Сырые файлы приводятся к общей табличной форме с сохранением повторов и обеих версий пересекающихся ключей вакансий. Одни и те же пять запросов выполняются до и после очистки с одинаковыми формулами и границами периода. Для срока закрытия период определяется датой закрытия, для воронки, времени до найма и отвалов — датой подачи отклика. Сверка поддержки охватывает всю полученную поставку.

| Запрос и срез | До очистки | После очистки | Причина |
|---|---:|---:|---|
| Средний срок закрытия, разработка у работодателя № 14 | 37,40 дня по 5 записям | 38,25 дня по 4 вакансиям | Одна версия вакансии выбыла после объединения партий |
| Конверсия в просмотр, HR | 56 из 89 (62,92%) | 52 из 85 (61,18%) | Из числителя и знаменателя убраны два повтора откликов и две строки, добавленные при соединении |
| Сверка, вакансия № 1200 | 2 исходных отклика дали 4 строки при соединении | 2 исходных отклика дали 2 строки при соединении | Каждый отклик связывался с двумя версиями вакансии |
| Медианное время до найма, маркетинг | 18,5 дня по 30 записям | 17,5 дня по 28 наймам | Из выборки исключены два повтора |
| Доля отказов после интервью, HR и Москва | 5 из 11 (45,45%) | 5 из 12 (41,67%) | Нормализация региона добавила два отклика в группу, дедупликация убрала один. Число отказов осталось прежним |

Повторяющиеся ключи вакансий добавили **10 строк при сыром соединении**, а **29 исходных записей** не нашли обязательной связи. Отдельно выявлены **44 пары откликов**, совпадающих по содержанию при разных идентификаторах. Например, у вакансии № 1020 после дедупликации осталось три отклика из четырёх.

## Приложение. SQL, использованный в проекте

Ниже приведены общие представления и пять запросов из каталога `hireflow/sql`. Они работают поверх таблиц, подготовленных конвейером. Параметры запроса передаются через SQLite. Фильтры `category` и `region` принимают `NULL` для расчёта по всем группам.

### `views.sql`

```sql
CREATE VIEW funnel_stages AS
SELECT 0 AS step, 'response' AS stage UNION ALL
SELECT 1, 'viewed' UNION ALL
SELECT 2, 'interview' UNION ALL
SELECT 3, 'offer' UNION ALL
SELECT 4, 'hired';

CREATE VIEW application_stage_facts AS
WITH terminal_events AS (
    SELECT record_id, MIN(event_index) FILTER (WHERE stage = 'rejected') AS rejection_index
    FROM stage_events
    GROUP BY record_id
)
SELECT
    h.record_id,
    MAX(CASE WHEN h.stage = 'response' THEN 1 ELSE 0 END) AS response,
    MAX(CASE WHEN h.stage = 'viewed' THEN 1 ELSE 0 END) AS viewed,
    MAX(CASE WHEN h.stage = 'interview' THEN 1 ELSE 0 END) AS interview,
    MAX(CASE WHEN h.stage = 'offer' THEN 1 ELSE 0 END) AS offer,
    MAX(CASE WHEN h.stage = 'hired' THEN 1 ELSE 0 END) AS hired,
    MIN(CASE WHEN h.stage = 'hired' THEN h.changed_at END) AS first_hired_at,
    MAX(s.step) AS last_step,
    t.rejection_index IS NOT NULL AS rejected
FROM stage_events h
JOIN terminal_events t USING (record_id)
LEFT JOIN funnel_stages s ON s.stage = h.stage
WHERE t.rejection_index IS NULL OR h.event_index <= t.rejection_index
GROUP BY h.record_id;

CREATE VIEW application_facts AS
SELECT a.record_id, a.application_id, a.candidate_id, a.vacancy_id, a.applied_at, a.stage,
       a.is_stalled, v.category, v.region, h.response, h.viewed, h.interview, h.offer,
       h.hired, h.first_hired_at, h.last_step, h.rejected
FROM applications a
JOIN vacancies v ON v.vacancy_id = a.vacancy_id
JOIN candidates c ON c.candidate_id = a.candidate_id
LEFT JOIN application_stage_facts h ON h.record_id = a.record_id;

CREATE VIEW vacancy_closure AS
SELECT v.vacancy_id, e.employer_id, v.category, v.status, v.closed_at,
       CASE WHEN v.status IN ('closed', 'archived')
                  AND julianday(v.closed_at) >= julianday(v.published_at)
            THEN CAST(julianday(v.closed_at) - julianday(v.published_at) AS INTEGER)
       END AS days_to_close
FROM vacancies v
JOIN employers e ON e.employer_id = v.employer_id;
```

### `closure.sql`

```sql
SELECT employer_id, category,
       ROUND(AVG(days_to_close), 4) AS mean_days,
       COUNT(days_to_close) AS sample_size,
       COUNT(*) - COUNT(days_to_close) AS excluded_count
FROM vacancy_closure
WHERE (:category IS NULL OR category = :category)
  AND (closed_at BETWEEN :date_from AND :date_to
       OR (closed_at IS NULL AND :date_from = '0001-01-01'))
GROUP BY employer_id, category
ORDER BY employer_id, category;
```

### `funnel.sql`

```sql
WITH reached AS (
    SELECT a.category, s.step, s.stage,
           SUM(CASE s.stage
                   WHEN 'response' THEN COALESCE(a.response, 0)
                   WHEN 'viewed' THEN COALESCE(a.viewed, 0)
                   WHEN 'interview' THEN COALESCE(a.interview, 0)
                   WHEN 'offer' THEN COALESCE(a.offer, 0)
                   WHEN 'hired' THEN COALESCE(a.hired, 0)
               END) AS reached_count
    FROM application_facts a
    CROSS JOIN funnel_stages s
    WHERE a.applied_at BETWEEN :date_from AND :date_to
      AND (:category IS NULL OR a.category = :category)
    GROUP BY a.category, s.step, s.stage
), transitions AS (
    SELECT *, LAG(reached_count) OVER (PARTITION BY category ORDER BY step) AS previous_count
    FROM reached
)
SELECT category, stage, reached_count, previous_count,
       ROUND(1.0 * reached_count / NULLIF(previous_count, 0), 6) AS conversion_from_previous
FROM transitions
ORDER BY category, step;
```

### `support.sql`

```sql
WITH matches AS (
    SELECT a.record_id, a.vacancy_id,
           COUNT(v.vacancy_id) AS vacancy_matches,
           (SELECT COUNT(*) FROM candidates c WHERE c.candidate_id = a.candidate_id) AS candidate_matches
    FROM applications a
    LEFT JOIN vacancies v ON v.vacancy_id = a.vacancy_id
    WHERE a.applied_at BETWEEN :date_from AND :date_to
       OR (:date_from = '0001-01-01' AND :date_to = :as_of)
    GROUP BY a.record_id, a.vacancy_id
)
SELECT vacancy_id,
       COUNT(*) AS input_count,
       SUM(MAX(vacancy_matches - 1, 0)) AS extra_vacancy_join_rows,
       SUM(vacancy_matches * MAX(candidate_matches - 1, 0)) AS extra_candidate_join_rows,
       SUM(vacancy_matches = 0) AS vacancy_not_found,
       SUM(candidate_matches = 0) AS candidate_not_found,
       SUM(vacancy_matches * candidate_matches) AS rows_after_inner_joins,
       SUM(vacancy_matches = 0 OR candidate_matches = 0) AS input_rows_lost_in_joins
FROM matches
GROUP BY vacancy_id
ORDER BY vacancy_id;
```

### `time_to_hire.sql`

```sql
WITH durations AS (
    SELECT category, CAST(julianday(first_hired_at) - julianday(applied_at) AS INTEGER) AS days
    FROM application_facts
    WHERE stage = 'hired'
      AND first_hired_at BETWEEN applied_at AND :as_of
      AND applied_at BETWEEN :date_from AND :date_to
      AND (:category IS NULL OR category = :category)
), ranked AS (
    SELECT category, days,
           ROW_NUMBER() OVER (PARTITION BY category ORDER BY days) AS rank,
           COUNT(*) OVER (PARTITION BY category) AS sample_size
    FROM durations
)
SELECT category, AVG(days) AS median_days, MAX(sample_size) AS sample_size
FROM ranked
WHERE rank IN ((sample_size + 1) / 2, (sample_size + 2) / 2)
GROUP BY category
ORDER BY category;
```

### `dropoffs.sql`

```sql
WITH counts AS (
    SELECT a.category, a.region, s.step, s.stage,
           SUM(CASE s.stage
                   WHEN 'response' THEN COALESCE(a.response, 0)
                   WHEN 'viewed' THEN COALESCE(a.viewed, 0)
                   WHEN 'interview' THEN COALESCE(a.interview, 0)
                   WHEN 'offer' THEN COALESCE(a.offer, 0)
               END) AS reached_count,
           SUM(CASE WHEN a.rejected AND a.last_step = s.step THEN 1 ELSE 0 END) AS rejected_applications,
           COUNT(DISTINCT CASE WHEN a.rejected AND a.last_step = s.step THEN a.candidate_id END) AS rejected_candidates,
           SUM(CASE WHEN a.is_stalled AND a.last_step = s.step THEN 1 ELSE 0 END) AS stalled_applications
    FROM application_facts a
    CROSS JOIN funnel_stages s
    WHERE s.stage <> 'hired'
      AND a.applied_at BETWEEN :date_from AND :date_to
      AND (:category IS NULL OR a.category = :category)
      AND (:region IS NULL OR a.region = :region)
    GROUP BY a.category, a.region, s.step, s.stage
)
SELECT category, region, stage, reached_count, rejected_applications, rejected_candidates,
       stalled_applications,
       ROUND(1.0 * rejected_applications / NULLIF(reached_count, 0), 6) AS rejection_rate,
       (rejected_candidates > 0 AND rejected_candidates =
           MAX(rejected_candidates) OVER (PARTITION BY category, region)) AS is_max_dropoff
FROM counts
ORDER BY category, region, step;
```
