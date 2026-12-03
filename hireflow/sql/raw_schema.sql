CREATE TABLE employers (employer_id INTEGER);
CREATE TABLE candidates (candidate_id INTEGER);
CREATE TABLE vacancies (
    vacancy_id INTEGER, employer_id INTEGER, category TEXT, region TEXT,
    status TEXT, published_at TEXT, closed_at TEXT
);
CREATE TABLE applications (
    record_id INTEGER PRIMARY KEY, application_id INTEGER, candidate_id INTEGER,
    vacancy_id INTEGER, applied_at TEXT, stage TEXT, is_stalled INTEGER NOT NULL
);
CREATE TABLE stage_events (record_id INTEGER, event_index INTEGER, stage TEXT, changed_at TEXT);
