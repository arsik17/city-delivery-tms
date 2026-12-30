from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from delivery.models import ACTIVE_ATTEMPT_STATUSES, AttemptStatus, AttemptStatusHistory
from delivery.services.orders import day_bounds


def sections(attempts, day):
    """Tasks of a courier by what has to be done with them, each task is in one section."""
    start, end = day_bounds(day)
    changed_today = AttemptStatusHistory.objects.filter(
        attempt=OuterRef("pk"), to_status=OuterRef("status"), changed_at__gte=start
    )
    is_active = Q(status__in=ACTIVE_ATTEMPT_STATUSES)
    tasks = attempts.annotate(
        is_overdue=Q(is_active, order__window_end__lt=timezone.now())
    ).select_related("order")
    is_planned = Q(status=AttemptStatus.ASSIGNED, order__window_start__lt=end)
    return {
        "pickup": tasks.filter(is_planned | Q(status=AttemptStatus.ACCEPTED)).order_by(
            "order__window_end", "pk"
        ),
        # "in_transit" sorts before "picked_up": first what the courier is carrying right now
        "deliver": tasks.filter(
            status__in=[AttemptStatus.PICKED_UP, AttemptStatus.IN_TRANSIT]
        ).order_by("status", "order__window_end", "pk"),
        "closed": tasks.filter(~is_active, Exists(changed_today)).order_by("-pk"),
    }


def planned_later(attempts, day):
    _, end = day_bounds(day)
    return attempts.filter(status=AttemptStatus.ASSIGNED, order__window_start__gte=end)
