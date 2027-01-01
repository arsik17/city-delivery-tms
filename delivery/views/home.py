from django.shortcuts import redirect

from delivery.services.permissions import capabilities

FIRST_PAGES = [
    ("attempt.perform", "tasks"),
    ("order.view_all", "orders"),
    ("order.view_own", "own_orders"),
    ("user.manage", "users"),
    ("role.manage", "roles"),
    ("reason.manage", "reasons"),
]


def home(request):
    """Opens the first page of the user's work."""
    allowed = capabilities(request.user)
    return redirect(next((page for code, page in FIRST_PAGES if code in allowed), "orders"))
