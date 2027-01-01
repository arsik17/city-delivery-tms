from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Prefetch
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET

from delivery.forms import OwnOrderForm
from delivery.models import DeliveryAttempt
from delivery.services import orders
from delivery.services.permissions import require, visible_orders
from delivery.views.steps import attempt_steps, last_change
from delivery.views.windows import ready_windows

PAGE_SIZE = 25


@require_GET
def own_order_list(request):
    require(request.user, "order.view_own")
    attempts = DeliveryAttempt.objects.prefetch_related("history__reason").order_by("-number")
    # a role may see every order, here are only those the user has sent
    found = (
        visible_orders(request.user)
        .filter(sender=request.user)
        .prefetch_related(Prefetch("attempts", attempts))
        .order_by("-pk")
    )
    page = Paginator(found, PAGE_SIZE).get_page(request.GET.get("page"))
    rows = []
    for order in page:
        latest = next(iter(order.attempts.all()), None)
        steps = attempt_steps(latest) if latest else []
        rows.append((order, steps, last_change(latest) if latest else None))
    return render(
        request, "delivery/own_order_list.html", {"page": page, "rows": rows, "nav": "own_orders"}
    )


def own_order_create(request):
    require(request.user, "order.create")
    require(request.user, "order.view_own")
    form = OwnOrderForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        order = orders.create_order(request.user, sender=request.user, **form.cleaned_data)
        messages.success(request, f"Заявка {order.number} создана, диспетчер назначит курьера")
        return redirect("own_orders")
    context = {"form": form, "windows": ready_windows(timezone.localtime())}
    return render(request, "delivery/order_form.html", context)
