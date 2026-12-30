from delivery.models import ACTIVE_ATTEMPT_STATUSES, AttemptStatus

ROUTE = [*ACTIVE_ATTEMPT_STATUSES, AttemptStatus.DELIVERED]
AHEAD = {
    AttemptStatus.ACCEPTED: "ожидает принятия",
    AttemptStatus.PICKED_UP: "ожидает забора",
    AttemptStatus.IN_TRANSIT: "ожидает выезда",
    AttemptStatus.DELIVERED: "ожидает вручения",
}


def attempt_steps(attempt):
    """The path of an attempt: what has happened, where it is now and what is ahead."""
    steps = []
    previous = None
    for entry in sorted(attempt.history.all(), key=lambda entry: entry.pk):
        steps.append(
            {
                "status": entry.to_status,
                "label": entry.get_to_status_display(),
                "state": "done",
                "entry": entry,
                "previous": previous,
            }
        )
        previous = entry
    if attempt.status in ACTIVE_ATTEMPT_STATUSES:
        steps[-1]["state"] = "current"
        for status in ROUTE[ROUTE.index(attempt.status) + 1 :]:
            steps.append({"status": status, "label": AHEAD[status], "state": "ahead"})
    elif attempt.status != AttemptStatus.DELIVERED:
        steps[-1]["state"] = "stopped"
    return steps


def last_change(attempt):
    return max(attempt.history.all(), key=lambda entry: entry.pk)
