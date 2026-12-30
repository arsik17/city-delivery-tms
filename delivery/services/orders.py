from datetime import UTC, datetime, time, timedelta
from secrets import randbelow

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import CharField, Count, Exists, F, Func, OuterRef, Q, Value
from django.db.models.functions import Cast
from django.shortcuts import get_object_or_404
from django.utils import timezone

from delivery.models import (
    ACTIVE_ATTEMPT_STATUSES,
    OPEN_ORDER_STATUSES,
    AttemptStatus,
    AuditEvent,
    AuditLog,
    DeliveryAttempt,
    Order,
    OrderStatus,
    OutboxEvent,
    ReasonScope,
)
from delivery.services.permissions import can, require, visible_orders

MIN_PHONE_DIGITS = 4
HAS_PROBLEM = Q(is_overdue=True) | Q(needs_attempt=True) | Q(courier_disabled=True)


class OrderError(Exception):
    """The change is refused, the text is shown to the user."""


@transaction.atomic
def create_order(user, sender, **fields):
    require(user, "order.create")
    # only those who see every order may create one for somebody else
    if sender != user and not can(user, "order.view_all"):
        raise PermissionDenied
    order = Order.objects.create(sender=sender, confirmation_code=_new_code(), **fields)
    AuditLog.objects.create(order=order, event=AuditEvent.CREATED, actor=user)
    OutboxEvent.objects.create(
        event_type="order.created", payload={"order": order.number, "status": order.status}
    )
    return order


@transaction.atomic
def edit_order(user, order_id, delivery_address, window_start, window_end):
    require(user, "order.edit")
    order = _lock_open_order(user, order_id)
    if order.attempts.filter(status__in=ACTIVE_ATTEMPT_STATUSES).exists():
        raise OrderError("Пока заявка у курьера, адрес и окно менять нельзя")

    changes = {}
    new_values = {
        "delivery_address": delivery_address,
        "window_start": window_start,
        "window_end": window_end,
    }
    for field, new in new_values.items():
        old = getattr(order, field)
        if old != new:
            changes[field] = [_to_json(old), _to_json(new)]
            setattr(order, field, new)
    if changes:
        order.save()
        AuditLog.objects.create(order=order, event=AuditEvent.EDITED, actor=user, details=changes)
    return order


@transaction.atomic
def reissue_code(user, order_id):
    require(user, "order.manage_code")
    order = _lock_open_order(user, order_id)
    order.confirmation_code = _new_code()
    order.code_required = True
    order.code_failures = 0
    order.save()
    AuditLog.objects.create(order=order, event=AuditEvent.CODE_REISSUED, actor=user)
    return order


@transaction.atomic
def waive_code(user, order_id, reason):
    """Lets the courier deliver by the photo alone. A new code cancels the permission."""
    require(user, "order.manage_code")
    order = _lock_open_order(user, order_id)
    if not order.code_required:
        return order
    if reason.applies_to != ReasonScope.CODE_WAIVER:
        raise OrderError("Выберите причину из списка")
    order.code_required = False
    order.save()
    AuditLog.objects.create(order=order, event=AuditEvent.CODE_WAIVED, actor=user, reason=reason)
    return order


def with_problems(orders):
    """Marks each order with the problems a dispatcher has to solve."""
    attempts = DeliveryAttempt.objects.filter(order=OuterRef("pk"))
    is_open = Q(status__in=OPEN_ORDER_STATUSES)
    return orders.annotate(
        is_overdue=Q(is_open, window_end__lt=timezone.now()),
        needs_attempt=Q(
            is_open,
            Exists(attempts.filter(status=AttemptStatus.FAILED)),
            ~Exists(attempts.filter(status__in=ACTIVE_ATTEMPT_STATUSES)),
        ),
        courier_disabled=Exists(
            attempts.filter(status__in=ACTIVE_ATTEMPT_STATUSES, courier__is_active=False)
        ),
    )


def only_problems(orders):
    return with_problems(orders).filter(HAS_PROBLEM)


def counters(orders, day):
    """Numbers above the list, "delivered" counts only the orders of this day."""
    counts = with_problems(orders.filter(status__in=OPEN_ORDER_STATUSES)).aggregate(
        created=Count("pk", filter=Q(status=OrderStatus.CREATED)),
        in_progress=Count("pk", filter=Q(status=OrderStatus.IN_PROGRESS)),
        problems=Count("pk", filter=HAS_PROBLEM),
    )
    counts["all"] = orders.count()
    counts["delivered"] = for_day(orders, day).filter(status=OrderStatus.DELIVERED).count()
    return counts


def day_bounds(day):
    start = timezone.make_aware(datetime.combine(day, time.min))
    return start, timezone.make_aware(datetime.combine(day + timedelta(days=1), time.min))


def for_day(orders, day):
    """Orders whose window starts on this day in local time."""
    start, end = day_bounds(day)
    return orders.filter(window_start__gte=start, window_start__lt=end)


def for_courier(orders, courier):
    """Orders whose latest attempt belongs to this courier."""
    later = DeliveryAttempt.objects.filter(order=OuterRef("order"), number__gt=OuterRef("number"))
    latest = DeliveryAttempt.objects.filter(~Exists(later), courier=courier)
    return orders.filter(pk__in=latest.values("order"))


def matching(orders, text):
    """Orders found by the beginning of the number, by a part of the phone or of the name."""
    text = text.strip()
    digits = "".join(char for char in text if char.isdigit())
    if not digits or any(char.isalpha() for char in text):
        return orders.filter(recipient_name__icontains=text)
    orders = orders.alias(
        number_text=Cast("number", CharField()),
        phone_digits=Func(
            F("recipient_phone"),
            Value(r"\D"),
            Value(""),
            Value("g"),
            function="regexp_replace",
            output_field=CharField(),
        ),
    )
    found = Q(number_text__startswith=digits)
    if len(digits) >= MIN_PHONE_DIGITS:
        # the same number is written both as +7 700 and as 8 700
        phone = digits[1:] if len(digits) == 11 and digits[0] in "78" else digits
        found |= Q(phone_digits__contains=phone)
    return orders.filter(found)


def _lock_open_order(user, order_id):
    order = get_object_or_404(visible_orders(user).select_for_update(), pk=order_id)
    if order.status not in OPEN_ORDER_STATUSES:
        raise OrderError("Заявка уже закрыта")
    return order


def _new_code():
    return f"{randbelow(10_000):04}"


def _to_json(value):
    return value.astimezone(UTC).isoformat() if isinstance(value, datetime) else value
