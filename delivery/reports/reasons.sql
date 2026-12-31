-- Orders of the period with at least one failure, by the reason of the last one,
-- and what they came to. Every order is counted once.
-- Parameters: first and last, dates in Almaty, both are included.

WITH period AS (
    SELECT
        %(first)s::date::timestamp AT TIME ZONE 'Asia/Almaty' AS starts_at,
        (%(last)s::date + 1)::timestamp AT TIME ZONE 'Asia/Almaty' AS ends_at
)

SELECT
    reason.id,
    reason.name,
    count(*) AS orders,
    count(*) FILTER (WHERE result.outcome IN ('on_time', 'late')) AS delivered,
    count(*) FILTER (WHERE result.outcome = 'returned') AS returned,
    count(*) FILTER (WHERE result.outcome = 'cancelled') AS cancelled,
    count(*) FILTER (WHERE result.outcome = 'open') AS open
FROM delivery_orderresult AS result
JOIN period ON result.window_start >= starts_at AND result.window_start < ends_at
JOIN delivery_failurereason AS reason ON reason.id = result.last_reason_id
GROUP BY reason.id
ORDER BY orders DESC, reason.name;
