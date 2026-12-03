PRAGMA foreign_keys = ON;

CREATE TABLE employers (
    employer_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL
);
CREATE TABLE candidates (candidate_id INTEGER PRIMARY KEY);
CREATE TABLE vacancies (
    vacancy_id INTEGER PRIMARY KEY,
    employer_id INTEGER NOT NULL REFERENCES employers,
    category TEXT NOT NULL,
    region TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('open', 'closed', 'archived')),
    published_at TEXT NOT NULL,
    closed_at TEXT,
    salary_min INTEGER,
    salary_max INTEGER,
    salary_currency TEXT,
    work_format TEXT,
    is_stale INTEGER NOT NULL CHECK (is_stale IN (0, 1)),
    batch TEXT NOT NULL
);
CREATE TABLE applications (
    record_id INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL UNIQUE,
    candidate_id INTEGER NOT NULL REFERENCES candidates,
    vacancy_id INTEGER NOT NULL REFERENCES vacancies,
    applied_at TEXT NOT NULL,
    stage TEXT NOT NULL,
    source TEXT NOT NULL,
    is_stalled INTEGER NOT NULL CHECK (is_stalled IN (0, 1))
);
CREATE TABLE stage_events (
    record_id INTEGER NOT NULL REFERENCES applications,
    event_index INTEGER NOT NULL,
    stage TEXT NOT NULL,
    changed_at TEXT NOT NULL,
    PRIMARY KEY (record_id, event_index)
);
CREATE TABLE publication (
    run_id TEXT NOT NULL,
    as_of TEXT NOT NULL,
    published_at TEXT NOT NULL
);
CREATE INDEX applications_vacancy ON applications (vacancy_id);
CREATE INDEX applications_period ON applications (applied_at);
