from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET

from delivery.forms import ReassignAllForm
from delivery.models import ACTIVE_ATTEMPT_STATUSES, User
from delivery.services.permissions import require, users_with, visible_orders
from delivery.services.tasks import WITH_CARGO, couriers_at_work, with_workload
from delivery.services.transitions import TransitionError, reassign_all

PAGE_SIZE = 25


@require_GET
def courier_list(request):
    require(request.user, "attempt.reassign_bulk")
    couriers = couriers_at_work()
    page = Paginator(couriers, PAGE_SIZE).get_page(request.GET.get("page"))
    busy = couriers.filter(active_tasks__gt=0).count()
    context = {
        "page": page,
        "busy": [courier for courier in page if courier.active_tasks],
        "free": [courier for courier in page if not courier.active_tasks],
        "busy_count": busy,
        "free_count": page.paginator.count - busy,
        "nav": "couriers",
    }
    return render(request, "delivery/courier_list.html", context)


def courier_reassign(request, pk):
    require(request.user, "attempt.reassign_bulk")
    # those who had tasks before stay available, so a repeated request is not an error
    known = Q(pk__in=users_with("attempt.perform").values("pk")) | Q(attempts__isnull=False)
    found = User.objects.filter(pk__in=User.objects.filter(known).values("pk"))
    courier = get_object_or_404(with_workload(found), pk=pk)
    form = ReassignAllForm(courier, request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            moved = reassign_all(request.user, courier, **form.cleaned_data)
        except TransitionError as error:
            form.add_error(None, str(error))
        else:
            to_courier = form.cleaned_data["courier"]
            text = f"{to_courier.name}: передано заявок {moved}" if moved else "Передавать нечего"
            messages.success(request, text)
            return redirect("couriers")
    tasks = courier.attempts.filter(
        status__in=ACTIVE_ATTEMPT_STATUSES, order__in=visible_orders(request.user)
    ).select_related("order")
    page = Paginator(tasks.order_by("order__window_end", "pk"), PAGE_SIZE)
    context = {
        "courier": courier,
        "form": form,
        "page": page.get_page(request.GET.get("page")),
        "with_cargo": WITH_CARGO,
        "now": timezone.now(),
        "nav": "couriers",
    }
    return render(request, "delivery/courier_reassign.html", context)
