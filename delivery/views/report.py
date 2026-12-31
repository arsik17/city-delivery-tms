from datetime import timedelta

from django.core.paginator import Paginator
from django.db.models import Prefetch
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from delivery.forms import PeriodForm, ReportOrdersForm
from delivery.models import AttemptStatusHistory, DeliveryAttempt, OrderOutcome
from delivery.services.permissions import require
from delivery.services.reports import delivery_report, report_orders
from delivery.views.steps import last_change

PAGE_SIZE = 25
FAILED_OUTCOMES = [
    ("open", "еще в работе"),
    ("delivered", "вручено позже"),
    ("returned", "возвращено"),
    ("cancelled", "отменено"),
]
PERIODS = [("Сегодня", 1), ("7 дней", 7), ("30 дней", 30)]


@require_GET
def report(request):
    require(request.user, "report.view")
    today = timezone.localdate()
    periods = [
        {"name": name, "first": today - timedelta(days=days - 1), "last": today}
        for name, days in PERIODS
    ]
    is_chosen = "first" in request.GET or "last" in request.GET
    week = {"first": periods[1]["first"], "last": today}
    form = PeriodForm(request.GET if is_chosen else week)
    context = {"form": form, "periods": periods, "nav": "report"}
    if form.is_valid():
        context |= form.cleaned_data | _numbers(request.user, **form.cleaned_data)
        couriers = Paginator(context["couriers"], PAGE_SIZE)
        context["page"] = couriers.get_page(request.GET.get("page"))
    return render(request, "delivery/report.html", context)


@require_GET
def report_order_list(request):
    require(request.user, "report.view")
    form = ReportOrdersForm(request.GET)
    context = {"form": form, "nav": "report"}
    if form.is_valid():
        history = AttemptStatusHistory.objects.select_related("reason")
        attempts = (
            DeliveryAttempt.objects.select_related("courier")
            .prefetch_related(Prefetch("history", history))
            .order_by("number")
        )
        found = report_orders(request.user, **form.cleaned_data)
        page = Paginator(found, PAGE_SIZE).get_page(request.GET.get("page"))
        page.object_list = page.object_list.prefetch_related(Prefetch("attempts", attempts))
        rows = [
            (order, [(attempt, last_change(attempt)) for attempt in order.attempts.all()])
            for order in page
        ]
        context |= {"page": page, "rows": rows}
    return render(request, "delivery/report_orders.html", context)


def _numbers(user, first, last):
    numbers = delivery_report(user, first, last)
    totals, earlier = numbers["totals"], numbers["earlier"]
    for period in [totals, earlier]:
        # open orders are left out, otherwise the current week always looks worse than the last
        period["closed"] = period["orders"] - period["open"]
        period["delivered_share"] = _percent(period["delivered"], period["closed"])
        period["on_time_share"] = _percent(period["on_time"], period["delivered"])
        period["first_trip_share"] = _percent(period["first_trip"], period["delivered"])
        period["travel_time"] = _duration(period["travel_time"])
    for courier in numbers["couriers"]:
        courier["delivered_share"] = _percent(
            courier["delivered"], courier["orders"] - courier["open"]
        )
        courier["on_time_share"] = _percent(courier["on_time"], courier["delivered"])
    failed = sum(reason["orders"] for reason in numbers["reasons"])
    for reason in numbers["reasons"]:
        reason["share"] = _percent(reason["orders"], failed)
    return numbers | {
        "outcomes": _outcomes(totals),
        "failed_orders": failed,
        "failed_outcomes": [
            (name, sum(reason[outcome] for reason in numbers["reasons"]))
            for outcome, name in FAILED_OUTCOMES
        ],
    }


def _outcomes(totals):
    """Parts of one bar, each begins where the previous one ends."""
    parts = []
    before = 0
    for outcome in OrderOutcome:
        count = totals[outcome.value]
        start = _percent(before, totals["orders"])
        before += count
        end = _percent(before, totals["orders"])
        parts.append(
            {
                "code": outcome.value,
                "name": outcome.label,
                "count": count,
                "share": _percent(count, totals["orders"]),
                "start": start,
                # from rounded edges, so no gap is left between the parts
                "width": end - start if totals["orders"] else 0,
            }
        )
    return parts


def _duration(value):
    if value is None:
        return None
    hours, minutes = divmod(round(value.total_seconds() / 60), 60)
    return f"{hours} ч {minutes} мин" if hours else f"{minutes} мин"


def _percent(part, whole):
    return round(100 * part / whole) if whole else None
