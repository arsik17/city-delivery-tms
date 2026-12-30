from datetime import timedelta

from django.utils import timezone

from delivery.models import FailureReason, Order, Role, User


def create_user(username, role):
    return User.objects.create_user(
        username, "secret", name=username, role=Role.objects.get(code=role)
    )


def create_order(sender, **changes):
    now = timezone.now()
    fields = {
        "sender": sender,
        "recipient_name": "Получатель",
        "recipient_phone": "+77000000000",
        "pickup_address": "Склад",
        "delivery_address": "Дом",
        "window_start": now,
        "window_end": now + timedelta(hours=2),
        "weight_kg": 1,
        "length_cm": 10,
        "width_cm": 10,
        "height_cm": 10,
        "confirmation_code": "1234",
    }
    return Order.objects.create(**(fields | changes))


def create_reason(scope, counts=False):
    return FailureReason.objects.create(
        name=f"{scope} {counts}", applies_to=scope, counts_toward_limit=counts
    )
