from delivery.services import permissions


def capabilities(request):
    """Templates use it to hide what the user cannot do, the services still check it."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"capabilities": set()}
    return {"capabilities": permissions.capabilities(user)}
