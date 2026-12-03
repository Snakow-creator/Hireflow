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
