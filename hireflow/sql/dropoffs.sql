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
