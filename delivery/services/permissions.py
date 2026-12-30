from django.core.exceptions import PermissionDenied

from delivery.models import DeliveryAttempt, Order


def can(user, capability):
    return user.is_active and user.role.capabilities.filter(code=capability).exists()


def require(user, capability):
    if not can(user, capability):
        raise PermissionDenied


def visible_orders(user):
    if can(user, "order.view_all"):
        return Order.objects.all()
    if can(user, "order.view_own"):
        return Order.objects.filter(sender=user)
    return Order.objects.none()


def own_attempts(user):
    """Attempts the user carries out as a courier."""
    if can(user, "attempt.perform"):
        return DeliveryAttempt.objects.filter(courier=user)
    return DeliveryAttempt.objects.none()
