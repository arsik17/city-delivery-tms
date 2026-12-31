from dataclasses import dataclass
from decimal import Decimal
from secrets import compare_digest

from django.conf import settings
from django.db import transaction
from django.shortcuts import get_object_or_404

from delivery.models import (
    ACTIVE_ATTEMPT_STATUSES,
    AttemptStatus,
    AttemptStatusHistory,
    AuditEvent,
    AuditLog,
    DeliveryAttempt,
    Order,
    OrderStatus,
    OutboxEvent,
    ProofOfDelivery,
    ReasonScope,
)
from delivery.services.permissions import can, own_attempts, require, visible_orders

CODE_FAILURES_LIMIT = 5

ORDER_ARROWS = {
    OrderStatus.CREATED: {OrderStatus.IN_PROGRESS, OrderStatus.CANCELLED},
    OrderStatus.IN_PROGRESS: {
        OrderStatus.DELIVERED,
        OrderStatus.RETURNED,
        OrderStatus.CANCELLED,
    },
}

ATTEMPT_ARROWS = {
    AttemptStatus.ASSIGNED: {AttemptStatus.ACCEPTED, AttemptStatus.WITHDRAWN},
    AttemptStatus.ACCEPTED: {
        AttemptStatus.PICKED_UP,
        AttemptStatus.FAILED,
        AttemptStatus.WITHDRAWN,
    },
    AttemptStatus.PICKED_UP: {AttemptStatus.IN_TRANSIT, AttemptStatus.WITHDRAWN},
    AttemptStatus.IN_TRANSIT: {
        AttemptStatus.DELIVERED,
        AttemptStatus.FAILED,
        AttemptStatus.WITHDRAWN,
    },
}


class TransitionError(Exception):
    """The transition is refused, the text is shown to the user."""


@dataclass
class Proof:
    code: str
    photo: bytes
    latitude: Decimal | None = None
    longitude: Decimal | None = None


def failure_scope(status):
    """Before the cargo is taken it is the pickup that fails, later the delivery."""
    return ReasonScope.DELIVERY if status == AttemptStatus.IN_TRANSIT else ReasonScope.PICKUP


def change_attempt_status(user, attempt_id, to_status, reason=None, proof=None):
    """A courier moves their own attempt."""
    require(user, "attempt.perform")
    error = None
    # durable: nothing outside can roll back the wrong code counter
    with transaction.atomic(durable=True):
        order_id = get_object_or_404(own_attempts(user), pk=attempt_id).order_id
        order = Order.objects.select_for_update().get(pk=order_id)
        attempt = DeliveryAttempt.objects.select_for_update().get(pk=attempt_id)

        if attempt.status == to_status:
            return attempt
        if to_status == AttemptStatus.WITHDRAWN:
            raise TransitionError("Снять попытку может только диспетчер")
        _check_arrow(ATTEMPT_ARROWS, attempt.status, to_status)

        if to_status == AttemptStatus.DELIVERED:
            error = _check_proof(order, proof)
        elif to_status == AttemptStatus.FAILED:
            _check_reason(reason, failure_scope(attempt.status))

        if error is None:
            _set_attempt_status(user, order, attempt, to_status, reason)
            if to_status == AttemptStatus.DELIVERED:
                ProofOfDelivery.objects.create(
                    attempt=attempt,
                    photo=proof.photo,
                    latitude=proof.latitude,
                    longitude=proof.longitude,
                )
                _set_order_status(user, order, OrderStatus.DELIVERED)
            elif to_status == AttemptStatus.FAILED and _limit_reached(order):
                _set_order_status(user, order, OrderStatus.RETURNED, reason)
    # raised after the commit, otherwise the counter would be rolled back
    if error is not None:
        raise error
    return attempt


@transaction.atomic
def assign_courier(user, order_id, courier, reason=None):
    """Creates the next attempt, an active one is withdrawn first."""
    require(user, "attempt.assign")
    order = get_object_or_404(visible_orders(user).select_for_update(), pk=order_id)
    if not can(courier, "attempt.perform"):
        raise TransitionError("Этому пользователю нельзя назначить доставку")

    active = _lock_active_attempt(order)
    if active and active.courier_id == courier.pk:
        return active
    if order.status not in ORDER_ARROWS:
        raise TransitionError("Заявка уже закрыта")
    return _start_attempt(user, order, active, courier, reason)


@transaction.atomic
def reassign_all(user, from_courier, courier, reason):
    """Hands every active task of one courier to another. Returns how many were moved."""
    require(user, "attempt.reassign_bulk")
    if not can(courier, "attempt.perform"):
        raise TransitionError("Этому пользователю нельзя назначить доставку")
    if courier.pk == from_courier.pk:
        raise TransitionError("Выберите другого курьера")
    tasks = from_courier.attempts.filter(status__in=ACTIVE_ATTEMPT_STATUSES)
    # the order of the locks is the same for everyone, so two such requests cannot block each other
    orders = visible_orders(user).filter(pk__in=tasks.values("order")).order_by("pk")
    moved = 0
    for order in orders.select_for_update():
        active = _lock_active_attempt(order)
        # while the lock was awaited the task could be finished or given to someone else
        if active and active.courier_id == from_courier.pk:
            _start_attempt(user, order, active, courier, reason)
            moved += 1
    return moved


def _start_attempt(user, order, active, courier, reason):
    if active:
        _check_reason(reason, ReasonScope.WITHDRAWAL)
        _set_attempt_status(user, order, active, AttemptStatus.WITHDRAWN, reason)
    attempt = DeliveryAttempt(
        order=order, courier=courier, number=order.attempts.count() + 1, assigned_by=user
    )
    _set_attempt_status(user, order, attempt, AttemptStatus.ASSIGNED)
    if order.status == OrderStatus.CREATED:
        _set_order_status(user, order, OrderStatus.IN_PROGRESS)
    return attempt


@transaction.atomic
def cancel_order(user, order_id, reason):
    require(user, "order.cancel")
    order = get_object_or_404(visible_orders(user).select_for_update(), pk=order_id)
    if order.status == OrderStatus.CANCELLED:
        return order
    _check_arrow(ORDER_ARROWS, order.status, OrderStatus.CANCELLED)
    _check_reason(reason, ReasonScope.CANCELLATION)

    active = _lock_active_attempt(order)
    if active:
        _set_attempt_status(user, order, active, AttemptStatus.WITHDRAWN, reason)
    _set_order_status(user, order, OrderStatus.CANCELLED, reason)
    return order


def _set_attempt_status(user, order, attempt, to_status, reason=None):
    from_status = None if attempt.pk is None else attempt.status
    attempt.status = to_status
    attempt.save()
    AttemptStatusHistory.objects.create(
        attempt=attempt,
        from_status=from_status,
        to_status=to_status,
        changed_by=user,
        reason=reason,
    )
    OutboxEvent.objects.create(
        event_type=f"attempt.{to_status}",
        payload={"order": order.number, "attempt": attempt.number, "status": to_status},
    )


def _set_order_status(user, order, to_status, reason=None):
    _check_arrow(ORDER_ARROWS, order.status, to_status)
    order.status = to_status
    order.save()
    if to_status in (OrderStatus.CANCELLED, OrderStatus.RETURNED):
        AuditLog.objects.create(order=order, event=AuditEvent(to_status), actor=user, reason=reason)
    OutboxEvent.objects.create(
        event_type=f"order.{to_status}", payload={"order": order.number, "status": to_status}
    )


def _lock_active_attempt(order):
    return order.attempts.select_for_update().filter(status__in=ACTIVE_ATTEMPT_STATUSES).first()


def _check_arrow(arrows, from_status, to_status):
    if to_status not in arrows.get(from_status, ()):
        raise TransitionError("Такой переход сейчас невозможен, обновите страницу")


def _check_reason(reason, scope):
    if reason is None or reason.applies_to != scope:
        raise TransitionError("Выберите причину из списка")


def _check_proof(order, proof):
    """Returns the error instead of raising it, so that the counter is saved."""
    if proof is None or not proof.photo:
        return TransitionError("Нужно фото вручения")
    if not order.code_required:
        return None
    if not proof.code:
        # the code was asked for again while the form without it was open, this is not a guess
        return TransitionError("Теперь нужен код от получателя")
    if order.code_failures >= CODE_FAILURES_LIMIT:
        return TransitionError("Код заблокирован, запросите новый у диспетчера")
    if not compare_digest(proof.code.encode(), order.confirmation_code.encode()):
        order.code_failures += 1
        order.save()
        return TransitionError("Неверный код")
    return None


def _limit_reached(order):
    failures = AttemptStatusHistory.objects.filter(
        attempt__order=order, to_status=AttemptStatus.FAILED, reason__counts_toward_limit=True
    )
    return failures.count() >= settings.FAILED_ATTEMPTS_LIMIT
