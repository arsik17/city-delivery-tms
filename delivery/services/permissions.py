from django.core.exceptions import PermissionDenied

from delivery.models import DeliveryAttempt, Order, User


def can(user, capability):
    return user.is_active and user.role.capabilities.filter(code=capability).exists()


def require(user, capability):
    if not can(user, capability):
        raise PermissionDenied


def capabilities(user):
    if not user.is_active:
        return set()
    return set(user.role.capabilities.values_list("code", flat=True))


def can_manage_accounts_of(user, role):
    """Managing users is not enough for accounts that manage rights.

    Otherwise anyone with that right could become an administrator.
    """
    if not can(user, "user.manage"):
        return False
    is_administrator = role.capabilities.filter(code="role.manage").exists()
    return can(user, "role.manage") or not is_administrator


def users_with(capability):
    return User.objects.filter(role__capabilities__code=capability).order_by("name")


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
