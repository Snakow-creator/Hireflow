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
