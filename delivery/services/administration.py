from django.db import transaction
from django.db.models import Exists, OuterRef
from django.shortcuts import get_object_or_404

from delivery.models import (
    ACTIVE_ATTEMPT_STATUSES,
    AttemptStatusHistory,
    AuditLog,
    DeliveryAttempt,
    FailureReason,
    Role,
    User,
)
from delivery.services.permissions import can, require

# without these an administrator could not undo their own change
OWN_ROLE_KEEPS = {"user.manage", "role.manage"}


class AdministrationError(Exception):
    """The change is refused, the text is shown to the user."""


def active_tasks(**courier):
    return DeliveryAttempt.objects.filter(status__in=ACTIVE_ATTEMPT_STATUSES, **courier)


def _locked_actor(actor, capability):
    """Changes to users and roles go one by one, each one sees the result of the last.

    Otherwise two administrators could take the access from each other at the same moment.
    """
    list(Role.objects.select_for_update().order_by("pk"))
    actor = User.objects.select_related("role").get(pk=actor.pk)
    require(actor, capability)
    return actor


def _check_level(actor, *roles):
    """Only those who manage rights may touch the accounts that manage rights.

    Otherwise the right to manage users would be enough to become an administrator.
    """
    if not can(actor, "role.manage") and any(
        role.capabilities.filter(code="role.manage").exists() for role in roles
    ):
        raise AdministrationError("Администраторов меняет только тот, кто управляет правами ролей")


@transaction.atomic
def create_user(actor, username, name, role, password):
    actor = _locked_actor(actor, "user.manage")
    _check_level(actor, role)
    return User.objects.create_user(username, password, name=name, role=role)


@transaction.atomic
def edit_user(actor, user_id, name, role, is_active, password=""):
    """An empty password leaves the old one."""
    actor = _locked_actor(actor, "user.manage")
    user = get_object_or_404(User.objects.select_for_update(), pk=user_id)
    _check_level(actor, user.role, role)
    if user.pk == actor.pk and not is_active:
        raise AdministrationError("Себя отключить нельзя")
    if role != user.role:
        if user.pk == actor.pk:
            raise AdministrationError("Свою роль менять нельзя")
        if active_tasks(courier=user).exists():
            raise AdministrationError("У курьера есть задания, сначала их надо передать другому")
    user.name, user.role, user.is_active = name, role, is_active
    if password:
        user.set_password(password)
    user.save()
    return user


@transaction.atomic
def set_capabilities(actor, role_id, capabilities):
    actor = _locked_actor(actor, "role.manage")
    role = get_object_or_404(Role, pk=role_id)
    codes = {capability.code for capability in capabilities}
    if role == actor.role and not codes >= OWN_ROLE_KEEPS:
        raise AdministrationError("У своей роли нельзя забрать управление пользователями и правами")
    if "attempt.perform" not in codes and active_tasks(courier__role=role).exists():
        raise AdministrationError("У этой роли есть задания в работе, доставку забрать нельзя")
    role.capabilities.set(capabilities)
    return role


def reasons_with_usage():
    """Old orders point to a used reason, a change would rewrite their past and the report."""
    in_attempts = AttemptStatusHistory.objects.filter(reason=OuterRef("pk"))
    in_orders = AuditLog.objects.filter(reason=OuterRef("pk"))
    return FailureReason.objects.annotate(is_used=Exists(in_attempts) | Exists(in_orders))


def create_reason(actor, name, applies_to, counts_toward_limit):
    require(actor, "reason.manage")
    return FailureReason.objects.create(
        name=name, applies_to=applies_to, counts_toward_limit=counts_toward_limit
    )


@transaction.atomic
def edit_reason(actor, reason_id, name, counts_toward_limit):
    require(actor, "reason.manage")
    reason = get_object_or_404(FailureReason.objects.select_for_update(), pk=reason_id)
    # asked after the lock, so a reason chosen at this moment counts as used
    if reasons_with_usage().get(pk=reason.pk).is_used:
        raise AdministrationError("Причину уже выбирали, менять ее нельзя. Добавьте новую.")
    reason.name, reason.counts_toward_limit = name, counts_toward_limit
    reason.save()
    return reason
