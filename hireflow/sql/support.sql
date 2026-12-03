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
