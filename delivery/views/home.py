from django.shortcuts import redirect

from delivery.services.permissions import can


def home(request):
    """Opens the first page of the user's work."""
    return redirect("tasks" if can(request.user, "attempt.perform") else "orders")
