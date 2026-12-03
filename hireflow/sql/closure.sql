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
