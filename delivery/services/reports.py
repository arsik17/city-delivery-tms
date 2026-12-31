from datetime import timedelta
from pathlib import Path

from django.db import connection

from delivery.services.orders import day_bounds
from delivery.services.permissions import require, visible_orders

QUERIES = Path(__file__).parent.parent / "reports"


def delivery_report(user, first, last):
    """Orders planned from first to last, next to the same number of days before."""
    require(user, "report.view")
    # the numbers cover all orders, so the right to see all of them is needed too
    require(user, "order.view_all")
    days = last - first + timedelta(days=1)
    earlier = (first - days, last - days)
    return {
        "totals": _run("totals", first, last)[0],
        "earlier": _run("totals", *earlier)[0],
        "earlier_dates": earlier,
        "reasons": _run("reasons", first, last),
        "couriers": _run("couriers", first, last),
    }


def report_orders(user, first, last, outcome="", reason=None, courier=None):
    """The orders behind a number of the report."""
    require(user, "report.view")
    found = visible_orders(user).filter(
        window_start__gte=day_bounds(first)[0], window_start__lt=day_bounds(last)[1]
    )
    if outcome:
        found = found.filter(result__outcome=outcome)
    if reason:
        found = found.filter(result__last_reason=reason)
    if courier:
        found = found.filter(result__courier=courier)
    return found.select_related("result").order_by("-window_start", "-pk")


def _run(name, first, last):
    query = (QUERIES / f"{name}.sql").read_text()
    with connection.cursor() as cursor:
        cursor.execute(query, {"first": first, "last": last})
        columns = [column.name for column in cursor.description]
        return [dict(zip(columns, row, strict=True)) for row in cursor]
