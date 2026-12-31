-- Orders of the period by the courier who had them last. Every order is counted once,
-- those without a courier are in the last row, so the rows add up to all orders.
-- Parameters: first and last, dates in Almaty, both are included.

WITH period AS (
    SELECT
        %(first)s::date::timestamp AT TIME ZONE 'Asia/Almaty' AS starts_at,
        (%(last)s::date + 1)::timestamp AT TIME ZONE 'Asia/Almaty' AS ends_at
)

SELECT
    courier.id,
    courier.name,
    count(*) AS orders,
    count(*) FILTER (WHERE result.outcome IN ('on_time', 'late')) AS delivered,
    count(*) FILTER (WHERE result.outcome = 'on_time') AS on_time,
    count(*) FILTER (WHERE result.outcome = 'open') AS open,
    count(*) FILTER (WHERE result.outcome = 'returned') AS returned,
    count(*) FILTER (WHERE result.outcome = 'cancelled') AS cancelled
FROM delivery_orderresult AS result
JOIN period ON result.window_start >= starts_at AND result.window_start < ends_at
LEFT JOIN delivery_user AS courier ON courier.id = result.courier_id
GROUP BY courier.id
ORDER BY courier.id IS NULL, orders DESC, courier.name;
