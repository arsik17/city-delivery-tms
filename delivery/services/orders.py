from secrets import randbelow

from django.core.exceptions import PermissionDenied
from django.db import transaction

from delivery.models import AuditEvent, AuditLog, Order, OutboxEvent
from delivery.services.permissions import can, require


@transaction.atomic
def create_order(user, sender, **fields):
    require(user, "order.create")
    # only those who see every order may create one for somebody else
    if sender != user and not can(user, "order.view_all"):
        raise PermissionDenied
    order = Order.objects.create(
        sender=sender, confirmation_code=f"{randbelow(10_000):04}", **fields
    )
    AuditLog.objects.create(order=order, event=AuditEvent.CREATED, actor=user)
    OutboxEvent.objects.create(
        event_type="order.created", payload={"order": order.number, "status": order.status}
    )
    return order
