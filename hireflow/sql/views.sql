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
