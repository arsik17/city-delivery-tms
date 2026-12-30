from django.conf import settings

from delivery.services import permissions


def capabilities(request):
    """Templates use it to hide what the user cannot do, the services still check it."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"capabilities": set()}
    return {"capabilities": permissions.capabilities(user)}


def support(request):
    """The phone of the dispatchers and the same number the way WhatsApp takes it."""
    phone = settings.SUPPORT_PHONE
    digits = "".join(char for char in phone if char.isdigit())
    return {"support_phone": phone, "support_digits": digits}
