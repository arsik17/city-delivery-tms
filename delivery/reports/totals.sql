-- Orders whose delivery window starts during the period, counted by their outcome.
-- Every order is counted once, so the outcomes add up to the number of orders.
-- Always a single row. Parameters: first and last, dates in Almaty, both are included.

WITH period AS (
    -- the time is stored in UTC, so the local days are turned into moments first
    SELECT
        %(first)s::date::timestamp AT TIME ZONE 'Asia/Almaty' AS starts_at,
        (%(last)s::date + 1)::timestamp AT TIME ZONE 'Asia/Almaty' AS ends_at
)

SELECT
    count(*) AS orders,
    count(*) FILTER (WHERE outcome IN ('on_time', 'late')) AS delivered,
    count(*) FILTER (WHERE outcome = 'on_time') AS on_time,
    count(*) FILTER (WHERE outcome = 'late') AS late,
    count(*) FILTER (WHERE outcome = 'open') AS open,
    count(*) FILTER (WHERE outcome = 'open' AND window_end < now()) AS overdue,
    count(*) FILTER (WHERE outcome = 'returned') AS returned,
    count(*) FILTER (WHERE outcome = 'cancelled') AS cancelled,
    -- delivered without a single failure at the recipient
    count(*) FILTER (WHERE outcome IN ('on_time', 'late') AND failed_trips = 0) AS first_trip,
    -- from the pickup to the delivery, empty for the orders that are not delivered
    avg(travel_time) AS travel_time
FROM delivery_orderresult
JOIN period ON window_start >= starts_at AND window_start < ends_at;
