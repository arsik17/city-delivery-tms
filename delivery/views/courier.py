from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from delivery.forms import DeliveryForm, FailureForm
from delivery.models import ACTIVE_ATTEMPT_STATUSES, AttemptStatus
from delivery.services import tasks
from delivery.services.permissions import own_attempts, require
from delivery.services.transitions import (
    ATTEMPT_ARROWS,
    CODE_FAILURES_LIMIT,
    Proof,
    TransitionError,
    change_attempt_status,
)
from delivery.views.steps import attempt_steps, last_change

PAGE_SIZE = 25
SECTIONS = {
    "pickup": ("Забрать", "Забирать сейчас нечего."),
    "deliver": ("Доставить", "Груза для доставки у вас нет."),
    "return": ("Вернуть", "Возвращать нечего."),
    "closed": ("Закрыты", "Сегодня еще ничего не закрыто."),
}
# one tap is enough for these, the other moves need a form
ONE_TAP = {
    AttemptStatus.ACCEPTED: {
        "label": "Принять задание",
        "question": "Принять задание?",
        "hint": "Диспетчер увидит, что вы едете за грузом.",
        "yes": "Да, принимаю",
    },
    AttemptStatus.PICKED_UP: {
        "label": "Груз у меня",
        "question": "Груз у вас в руках?",
        "hint": "Сверьте номер заявки на посылке.",
        "yes": "Да, груз у меня",
    },
    AttemptStatus.IN_TRANSIT: {
        "label": "Выезжаю к получателю",
        "question": "Выезжаете к получателю?",
        "hint": "Проверьте адрес перед выездом.",
        "yes": "Да, выезжаю",
    },
}

RETURN = {
    "label": "Груз сдан",
    "question": "Груз сдан?",
    "hint": "Подтверждайте, когда груз у вас уже приняли.",
    "yes": "Да, груз сдан",
}


@require_GET
def task_list(request):
    require(request.user, "attempt.perform")
    today = timezone.localdate()
    attempts = own_attempts(request.user)
    sections = tasks.sections(attempts, today)
    counts = {name: found.count() for name, found in sections.items()}
    chosen = request.GET.get("tab")
    if chosen not in sections:
        # the address keeps the tab, so a refresh does not move the courier to another one
        chosen = next((name for name in ["deliver", "pickup", "return"] if counts[name]), "pickup")
        return redirect(f"{reverse('tasks')}?tab={chosen}")
    page = Paginator(sections[chosen], PAGE_SIZE).get_page(request.GET.get("page"))
    return render(
        request,
        "delivery/task_list.html",
        {
            "page": page,
            "today": today,
            "tab": chosen,
            "tabs": [(name, label, counts[name]) for name, (label, _) in SECTIONS.items()],
            "empty": SECTIONS[chosen][1],
            "later": tasks.planned_later(attempts, today).count() if chosen == "pickup" else 0,
        },
    )


@require_GET
def task_detail(request, pk):
    task = _get_task(request.user, pk)
    moves = ATTEMPT_ARROWS.get(task.status, ())
    return render(
        request,
        "delivery/task_detail.html",
        {
            "task": task,
            "order": task.order,
            "steps": attempt_steps(task),
            "last": last_change(task),
            "is_active": task.status in ACTIVE_ATTEMPT_STATUSES,
            "one_tap": [(move, ONE_TAP[move]) for move in moves if move in ONE_TAP],
            "return_move": RETURN,
            "can_deliver": AttemptStatus.DELIVERED in moves,
            "can_fail": AttemptStatus.FAILED in moves,
        },
    )


def task_move(request, pk):
    task = _get_task(request.user, pk)
    status = request.POST.get("status")
    # after a login the browser comes here with GET
    if status in ONE_TAP:
        try:
            change_attempt_status(request.user, task.pk, AttemptStatus(status))
        except TransitionError as error:
            messages.error(request, str(error))
    return redirect("task", pk)


def task_return(request, pk):
    task = _get_task(request.user, pk)
    if request.method == "POST":
        try:
            tasks.return_cargo(request.user, task.pk)
        except tasks.TaskError as error:
            messages.error(request, str(error))
    return redirect("task", pk)


def task_deliver(request, pk):
    task = _get_task(request.user, pk)
    if task.status != AttemptStatus.IN_TRANSIT:
        return _leave_form(request, task, AttemptStatus.DELIVERED)
    code_required = task.order.code_required
    form = DeliveryForm(code_required, request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        proof = Proof(**form.cleaned_data)
        field = "code" if code_required else None
        if _finish(request, form, field, task, AttemptStatus.DELIVERED, proof=proof):
            return redirect("task", pk)
    task.order.refresh_from_db()
    code_locked = task.order.code_failures >= CODE_FAILURES_LIMIT
    context = {"form": form, "task": task, "order": task.order, "code_locked": code_locked}
    return render(request, "delivery/task_deliver.html", context)


def task_fail(request, pk):
    task = _get_task(request.user, pk)
    if AttemptStatus.FAILED not in ATTEMPT_ARROWS.get(task.status, ()):
        return _leave_form(request, task, AttemptStatus.FAILED)
    form = FailureForm(task.status, request.POST or None)
    if request.method == "POST" and form.is_valid():
        if _finish(request, form, "reason", task, AttemptStatus.FAILED, **form.cleaned_data):
            return redirect("task", pk)
    context = {
        "form": form,
        "task": task,
        "order": task.order,
        "has_cargo": task.status == AttemptStatus.IN_TRANSIT,
    }
    return render(request, "delivery/task_fail.html", context)


def _get_task(user, pk):
    require(user, "attempt.perform")
    found = tasks.with_cargo_left(own_attempts(user))
    return get_object_or_404(
        found.select_related("order").prefetch_related("history__reason"), pk=pk
    )


def _leave_form(request, task, wanted):
    """The form is not for this status, a repeated request after a success is not an error."""
    if request.method == "POST" and task.status != wanted:
        messages.error(request, "Задание уже изменилось, действие не сохранено")
    return redirect("task", task.pk)


def _finish(request, form, field, task, status, **details):
    try:
        change_attempt_status(request.user, task.pk, status, **details)
    except TransitionError as error:
        form.add_error(field, str(error))
        return False
    return True
