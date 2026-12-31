from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone

from delivery.models import (
    ACTIVE_ATTEMPT_STATUSES,
    AttemptStatus,
    AttemptStatusHistory,
    DeliveryAttempt,
    Order,
    OutboxEvent,
    User,
)
from delivery.services.orders import day_bounds
from delivery.services.permissions import own_attempts, require, users_with

WITH_CARGO = [AttemptStatus.PICKED_UP, AttemptStatus.IN_TRANSIT]
STOPPED = [AttemptStatus.FAILED, AttemptStatus.WITHDRAWN]


class TaskError(Exception):
    """The change is refused, the text is shown to the user."""


def with_cargo_left(attempts):
    """Marks stopped attempts whose cargo is still with the courier."""
    pickups = AttemptStatusHistory.objects.filter(to_status=AttemptStatus.PICKED_UP)
    taken = pickups.filter(attempt=OuterRef("pk"))
    # whoever picked the cargo up on the next attempt has it now
    taken_later = pickups.filter(
        attempt__order=OuterRef("order"), attempt__number__gt=OuterRef("number")
    )
    return attempts.annotate(
        has_cargo_left=Q(
            Exists(taken),
            ~Exists(taken_later),
            status__in=STOPPED,
            cargo_returned_at__isnull=True,
        )
    )


def sections(attempts, day):
    """Tasks of a courier by what has to be done with them, each task is in one section."""
    start, end = day_bounds(day)
    changed_today = AttemptStatusHistory.objects.filter(
        attempt=OuterRef("pk"), to_status=OuterRef("status"), changed_at__gte=start
    )
    is_active = Q(status__in=ACTIVE_ATTEMPT_STATUSES)
    tasks = (
        with_cargo_left(attempts)
        .annotate(is_overdue=Q(is_active, order__window_end__lt=timezone.now()))
        .select_related("order")
    )
    is_planned = Q(status=AttemptStatus.ASSIGNED, order__window_start__lt=end)
    return {
        "pickup": tasks.filter(is_planned | Q(status=AttemptStatus.ACCEPTED)).order_by(
            "order__window_end", "pk"
        ),
        # "in_transit" sorts before "picked_up": first what the courier is carrying right now
        "deliver": tasks.filter(status__in=WITH_CARGO).order_by(
            "status", "order__window_end", "pk"
        ),
        "return": tasks.filter(has_cargo_left=True).order_by("pk"),
        "closed": tasks.filter(
            ~is_active,
            Q(Exists(changed_today)) | Q(cargo_returned_at__gte=start),
            has_cargo_left=False,
        ).order_by("-pk"),
    }


def with_workload(couriers):
    """Counts the active tasks of each courier, those with the cargo taken and the overdue."""
    is_active = Q(attempts__status__in=ACTIVE_ATTEMPT_STATUSES)
    return couriers.annotate(
        active_tasks=Count("attempts", is_active),
        overdue_tasks=Count(
            "attempts", is_active & Q(attempts__order__window_end__lt=timezone.now())
        ),
        cargo_tasks=Count("attempts", Q(attempts__status__in=WITH_CARGO)),
    )


def couriers_at_work():
    """Everyone who can take tasks, and those who no longer can but still have them."""
    able = users_with("attempt.perform").filter(is_active=True)
    # disabled couriers come first, nobody carries out their tasks
    return (
        with_workload(User.objects.all())
        .filter(Q(pk__in=able.values("pk")) | Q(active_tasks__gt=0))
        .order_by("is_active", "-active_tasks", "name")
    )


def planned_later(attempts, day):
    _, end = day_bounds(day)
    return attempts.filter(status=AttemptStatus.ASSIGNED, order__window_start__gte=end)


@transaction.atomic
def return_cargo(user, attempt_id):
    """The courier has handed the cargo over after a failure or a withdrawal."""
    require(user, "attempt.perform")
    order_id = get_object_or_404(own_attempts(user), pk=attempt_id).order_id
    order = Order.objects.select_for_update().get(pk=order_id)
    attempt = DeliveryAttempt.objects.select_for_update().get(pk=attempt_id)
    if attempt.cargo_returned_at:
        return attempt
    if not with_cargo_left(DeliveryAttempt.objects.filter(pk=attempt_id)).get().has_cargo_left:
        raise TaskError("По этому заданию груза у вас нет, обновите страницу")
    attempt.cargo_returned_at = timezone.now()
    attempt.save()
    OutboxEvent.objects.create(
        event_type="attempt.cargo_returned",
        payload={"order": order.number, "attempt": attempt.number},
    )
    return attempt
