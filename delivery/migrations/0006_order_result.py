import django.db.models.deletion
from django.db import migrations, models

# One row for every order: how it ended and what happened on the way. The report and the
# list of its orders read the same rows, so their numbers cannot differ.
CREATE_VIEW = """
CREATE VIEW delivery_orderresult AS
SELECT
    o.id AS order_id,
    o.window_start,
    o.window_end,
    CASE
        WHEN o.status = 'delivered' AND delivered.changed_at <= o.window_end THEN 'on_time'
        WHEN o.status = 'delivered' THEN 'late'
        WHEN o.status IN ('created', 'in_progress') THEN 'open'
        ELSE o.status
    END AS outcome,
    -- the order belongs to the courier who had it last
    last_attempt.courier_id,
    -- only failures on the way to the recipient: a change of the courier
    -- or cargo that was not ready is not a trip
    failures.trips AS failed_trips,
    failures.last_reason_id,
    delivered.changed_at - picked_up.changed_at AS travel_time
FROM delivery_order AS o
LEFT JOIN LATERAL (
    SELECT attempt.id, attempt.courier_id
    FROM delivery_deliveryattempt AS attempt
    WHERE attempt.order_id = o.id
    ORDER BY attempt.number DESC
    LIMIT 1
) AS last_attempt ON true
-- a delivery is always the last attempt, nothing can follow it
LEFT JOIN delivery_attemptstatushistory AS delivered
    ON delivered.attempt_id = last_attempt.id AND delivered.to_status = 'delivered'
LEFT JOIN delivery_attemptstatushistory AS picked_up
    ON picked_up.attempt_id = last_attempt.id AND picked_up.to_status = 'picked_up'
CROSS JOIN LATERAL (
    SELECT
        count(*) FILTER (WHERE history.from_status = 'in_transit') AS trips,
        (array_agg(history.reason_id ORDER BY history.id DESC))[1] AS last_reason_id
    FROM delivery_deliveryattempt AS attempt
    JOIN delivery_attemptstatushistory AS history ON history.attempt_id = attempt.id
    WHERE attempt.order_id = o.id AND history.to_status = 'failed'
) AS failures
"""


class Migration(migrations.Migration):
    dependencies = [("delivery", "0005_code_required")]

    operations = [
        migrations.RunSQL(CREATE_VIEW, "DROP VIEW delivery_orderresult"),
        migrations.CreateModel(
            name="OrderResult",
            fields=[
                (
                    "order",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.DO_NOTHING,
                        primary_key=True,
                        related_name="result",
                        serialize=False,
                        to="delivery.order",
                        verbose_name="заявка",
                    ),
                ),
                (
                    "outcome",
                    models.CharField(
                        choices=[
                            ("on_time", "вручена вовремя"),
                            ("late", "вручена с опозданием"),
                            ("open", "в работе"),
                            ("returned", "возвращена"),
                            ("cancelled", "отменена"),
                        ],
                        max_length=20,
                        verbose_name="итог",
                    ),
                ),
                ("failed_trips", models.PositiveIntegerField(verbose_name="неудачных поездок")),
                (
                    "courier",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.DO_NOTHING,
                        related_name="+",
                        to="delivery.user",
                        verbose_name="курьер",
                    ),
                ),
                (
                    "last_reason",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.DO_NOTHING,
                        related_name="+",
                        to="delivery.failurereason",
                        verbose_name="причина последней неудачной попытки",
                    ),
                ),
            ],
            options={"managed": False},
        ),
    ]
