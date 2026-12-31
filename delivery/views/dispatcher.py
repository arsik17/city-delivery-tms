from datetime import datetime, time, timedelta
from functools import wraps
from urllib.parse import urlencode

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Prefetch
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET

from delivery.forms import (
    AssignForm,
    CancelForm,
    OrderCreateForm,
    OrderEditForm,
    OrderFilterForm,
    WaiveCodeForm,
)
from delivery.models import (
    ACTIVE_ATTEMPT_STATUSES,
    OPEN_ORDER_STATUSES,
    AttemptStatus,
    DeliveryAttempt,
    Order,
    OrderStatus,
    ProofOfDelivery,
)
from delivery.services import orders
from delivery.services.permissions import require, visible_orders
from delivery.services.tasks import with_cargo_left
from delivery.services.transitions import (
    CODE_FAILURES_LIMIT,
    TransitionError,
    assign_courier,
    cancel_order,
)
from delivery.views.steps import attempt_steps, last_change

PAGE_SIZE = 25
WINDOW_HOURS = [(10, 14), (14, 18), (18, 22)]
CARGO_STATUSES = [AttemptStatus.PICKED_UP, AttemptStatus.IN_TRANSIT]


def order_action(view):
    """Only POST changes an order. After a login the browser comes here with GET."""

    @wraps(view)
    def wrapper(request, pk):
        return view(request, pk) if request.method == "POST" else redirect("order", pk)

    return wrapper


@require_GET
def order_list(request):
    require(request.user, "order.view_all")
    form = OrderFilterForm(request.GET)
    form.is_valid()
    filters = form.cleaned_data

    visible = visible_orders(request.user)
    found = visible
    if filters.get("search"):
        found = orders.matching(found, filters["search"])
    if filters.get("status"):
        found = found.filter(status=filters["status"])
    if filters.get("day"):
        found = orders.for_day(found, filters["day"])
    if filters.get("courier"):
        found = orders.for_courier(found, filters["courier"])
    only_problems = filters.get("problems")
    found = orders.only_problems(found) if only_problems else orders.with_problems(found)

    attempts = (
        DeliveryAttempt.objects.select_related("courier")
        .prefetch_related("history")
        .order_by("-number")
    )
    found = found.select_related("sender").prefetch_related(Prefetch("attempts", attempts))
    # problems are solved from the most urgent one, other lists start with the newest
    found = found.order_by("window_end", "pk") if only_problems else found.order_by("-pk")
    page = Paginator(found, PAGE_SIZE).get_page(request.GET.get("page"))
    rows = []
    for order in page:
        latest = next(iter(order.attempts.all()), None)
        rows.append((order, latest, attempt_steps(latest) if latest else []))
    today = timezone.localdate()
    return render(
        request,
        "delivery/order_list.html",
        {
            "form": form,
            "page": page,
            "rows": rows,
            "counters": orders.counters(visible, today),
            "today": today,
            "tile": _chosen_tile(filters, today),
            "nav": "orders",
        },
    )


@require_GET
def order_detail(request, pk):
    order = _get_order(request.user, pk)
    attempts = (
        with_cargo_left(order.attempts)
        .select_related("courier", "assigned_by", "proof")
        .defer("proof__photo")
        .prefetch_related("history__changed_by", "history__reason")
        .order_by("-number")
    )
    is_open = order.status in OPEN_ORDER_STATUSES
    active = next((a for a in attempts if a.status in ACTIVE_ATTEMPT_STATUSES), None)
    audit = order.audit.select_related("actor", "reason").order_by("pk")
    return render(
        request,
        "delivery/order_detail.html",
        {
            "order": order,
            "attempts": [(a, attempt_steps(a), last_change(a)) for a in attempts],
            "active": active,
            "is_open": is_open,
            "cargo_holder": next((a.courier for a in attempts if a.has_cargo_left), None),
            "has_cargo": active and active.status in CARGO_STATUSES,
            "code_locked": order.code_failures >= CODE_FAILURES_LIMIT,
            "audit": [(entry, _describe_changes(entry)) for entry in audit],
            "assign_form": AssignForm(order, auto_id="assign_%s"),
            "cancel_form": CancelForm(auto_id="cancel_%s"),
            "waive_form": WaiveCodeForm(auto_id="waive_%s"),
        },
    )


def order_create(request):
    require(request.user, "order.create")
    require(request.user, "order.view_all")
    form = OrderCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        order = orders.create_order(request.user, **form.cleaned_data)
        messages.success(request, f"Заявка {order.number} создана")
        return redirect("order", order.pk)
    context = {"form": form, "windows": _windows(timezone.localtime())}
    return render(request, "delivery/order_form.html", context)


def order_edit(request, pk):
    order = _get_order(request.user, pk)
    require(request.user, "order.edit")
    form = OrderEditForm(request.POST or None, instance=order)
    if request.method == "POST" and form.is_valid():
        return _run(request, pk, "Изменения сохранены", orders.edit_order, **form.cleaned_data)
    context = {"form": form, "order": order, "windows": _windows(timezone.localtime())}
    return render(request, "delivery/order_form.html", context)


@order_action
def order_assign(request, pk):
    form = AssignForm(_get_order(request.user, pk), request.POST)
    return _submit(request, pk, form, "Курьер назначен", assign_courier)


@order_action
def order_cancel(request, pk):
    _get_order(request.user, pk)
    return _submit(request, pk, CancelForm(request.POST), "Заявка отменена", cancel_order)


@order_action
def order_code(request, pk):
    _get_order(request.user, pk)
    return _run(request, pk, "Выдан новый код", orders.reissue_code)


@order_action
def order_waive_code(request, pk):
    _get_order(request.user, pk)
    form = WaiveCodeForm(request.POST)
    return _submit(request, pk, form, "Курьер может вручить без кода", orders.waive_code)


@require_GET
def delivery_photo(request, pk, attempt_pk):
    order = _get_order(request.user, pk)
    proof = get_object_or_404(ProofOfDelivery, attempt__order=order, attempt=attempt_pk)
    return HttpResponse(bytes(proof.photo), content_type="image/jpeg")


def _windows(now):
    """Usual delivery windows for one click, without those that have already ended."""
    windows = []
    for name, day in [("Сегодня", now.date()), ("Завтра", now.date() + timedelta(days=1))]:
        for start, end in WINDOW_HOURS:
            if name == "Сегодня" and now.hour >= end:
                continue
            values = {
                "window_start": datetime.combine(day, time(start)).isoformat("T", "minutes"),
                "window_end": datetime.combine(day, time(end)).isoformat("T", "minutes"),
            }
            windows.append((f"{name} {start} до {end}", urlencode(values)))
    return windows


def _chosen_tile(filters, today):
    """The counter whose list is open now, none if the filters are mixed differently."""
    tiles = {
        "all": {},
        "created": {"status": OrderStatus.CREATED},
        "in_progress": {"status": OrderStatus.IN_PROGRESS},
        "delivered": {"status": OrderStatus.DELIVERED, "day": today},
        "problems": {"problems": True},
    }
    chosen = {name: value for name, value in filters.items() if value}
    return next((name for name, expected in tiles.items() if expected == chosen), None)


def _get_order(user, pk):
    order = get_object_or_404(visible_orders(user), pk=pk)
    require(user, "order.view_all")
    return order


def _submit(request, pk, form, success, action):
    if not form.is_valid():
        messages.error(request, "Заполните все поля и попробуйте еще раз")
        return redirect("order", pk)
    return _run(request, pk, success, action, **form.cleaned_data)


def _run(request, pk, success, action, **fields):
    try:
        action(request.user, pk, **fields)
    except (orders.OrderError, TransitionError) as error:
        messages.error(request, str(error))
    else:
        messages.success(request, success)
    return redirect("order", pk)


def _describe_changes(entry):
    return [
        (Order._meta.get_field(field).verbose_name, _to_text(field, old), _to_text(field, new))
        for field, (old, new) in entry.details.items()
    ]


def _to_text(field, value):
    if field in ("window_start", "window_end"):
        return timezone.localtime(datetime.fromisoformat(value)).strftime("%d.%m.%Y %H:%M")
    return value
