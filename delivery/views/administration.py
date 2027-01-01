from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET

from delivery.forms import (
    ReasonCreateForm,
    ReasonEditForm,
    RoleForm,
    UserCreateForm,
    UserEditForm,
)
from delivery.models import FailureReason, Role, User
from delivery.services import administration
from delivery.services.permissions import require

PAGE_SIZE = 25


@require_GET
def user_list(request):
    require(request.user, "user.manage")
    users = User.objects.select_related("role").order_by("-is_active", "role__name", "name", "pk")
    page = Paginator(users, PAGE_SIZE).get_page(request.GET.get("page"))
    return render(request, "delivery/user_list.html", {"page": page, "nav": "users"})


def user_create(request):
    require(request.user, "user.manage")
    form = UserCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            user = administration.create_user(request.user, **form.cleaned_data)
        except administration.AdministrationError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f"{user.name}: пользователь создан")
            return redirect("users")
    return _form(request, form, "Новый пользователь", "users")


def user_edit(request, pk):
    require(request.user, "user.manage")
    user = get_object_or_404(User, pk=pk)
    title = user.name
    form = UserEditForm(request.POST or None, instance=user)
    if request.method == "POST" and form.is_valid():
        try:
            user = administration.edit_user(request.user, pk, **form.cleaned_data)
        except administration.AdministrationError as error:
            form.add_error(None, str(error))
        else:
            if user == request.user:
                # a new password ends the other sessions, this one stays
                update_session_auth_hash(request, user)
            messages.success(request, f"{user.name}: изменения сохранены")
            left = 0 if user.is_active else administration.active_tasks(courier=user).count()
            if left:
                messages.warning(request, f"Остались задания: {left}. Их передает супервайзер.")
            return redirect("users")
    return _form(request, form, title, "users")


@require_GET
def role_list(request):
    require(request.user, "role.manage")
    roles = Role.objects.prefetch_related("capabilities").order_by("pk")
    roles = roles.annotate(active_users=Count("user", Q(user__is_active=True)))
    return render(request, "delivery/role_list.html", {"roles": roles, "nav": "roles"})


def role_edit(request, pk):
    require(request.user, "role.manage")
    role = get_object_or_404(Role, pk=pk)
    # a role may be left with nothing, so an empty form is still a sent one
    data = request.POST if request.method == "POST" else None
    form = RoleForm(data, initial={"capabilities": role.capabilities.all()})
    if request.method == "POST" and form.is_valid():
        before = set(role.capabilities.all())
        try:
            administration.set_capabilities(request.user, pk, **form.cleaned_data)
        except administration.AdministrationError as error:
            form.add_error(None, str(error))
        else:
            after = set(form.cleaned_data["capabilities"])
            messages.success(
                request,
                f"{role.name}: права сохранены{_names('добавлено', after - before)}"
                f"{_names('убрано', before - after)}",
            )
            return redirect("roles")
    return _form(request, form, f"Права роли: {role.name}", "roles")


@require_GET
def reason_list(request):
    require(request.user, "reason.manage")
    reasons = administration.reasons_with_usage().order_by("applies_to", "name")
    page = Paginator(reasons, PAGE_SIZE).get_page(request.GET.get("page"))
    return render(request, "delivery/reason_list.html", {"page": page, "nav": "reasons"})


def reason_create(request):
    require(request.user, "reason.manage")
    form = ReasonCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        reason = administration.create_reason(request.user, **form.cleaned_data)
        messages.success(request, f"Причина «{reason.name}» добавлена")
        return redirect("reasons")
    return _form(request, form, "Новая причина", "reasons")


def reason_edit(request, pk):
    require(request.user, "reason.manage")
    reason = get_object_or_404(FailureReason, pk=pk)
    title = reason.name
    form = ReasonEditForm(request.POST or None, instance=reason)
    if request.method == "POST" and form.is_valid():
        try:
            reason = administration.edit_reason(request.user, pk, **form.cleaned_data)
        except administration.AdministrationError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f"Причина «{reason.name}» сохранена")
            return redirect("reasons")
    return _form(request, form, title, "reasons")


def _names(label, found):
    """Shows what has changed, so that a mistake is seen at once."""
    names = ", ".join(sorted(capability.name for capability in found))
    return f". {label.capitalize()}: {names}" if names else ""


def _form(request, form, title, back):
    context = {"form": form, "title": title, "back": back, "nav": back}
    return render(request, "delivery/administration_form.html", context)
