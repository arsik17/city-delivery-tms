from django.shortcuts import redirect

from delivery.services.permissions import can


def home(request):
    """Opens the first page of the user's work."""
    if can(request.user, "attempt.perform"):
        return redirect("tasks")
    if can(request.user, "order.view_own") and not can(request.user, "order.view_all"):
        return redirect("own_orders")
    return redirect("orders")
