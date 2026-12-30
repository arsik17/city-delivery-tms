from django.contrib.auth.views import LoginView, LogoutView
from django.urls import path
from django.views.generic import RedirectView

from delivery.views import dispatcher

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="orders")),
    path(
        "login/",
        LoginView.as_view(template_name="delivery/login.html", redirect_authenticated_user=True),
        name="login",
    ),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("orders/", dispatcher.order_list, name="orders"),
    path("orders/new/", dispatcher.order_create, name="order_create"),
    path("orders/<int:pk>/", dispatcher.order_detail, name="order"),
    path("orders/<int:pk>/edit/", dispatcher.order_edit, name="order_edit"),
    path("orders/<int:pk>/assign/", dispatcher.order_assign, name="order_assign"),
    path("orders/<int:pk>/cancel/", dispatcher.order_cancel, name="order_cancel"),
    path("orders/<int:pk>/code/", dispatcher.order_code, name="order_code"),
    path(
        "orders/<int:pk>/photo/<int:attempt_pk>/", dispatcher.delivery_photo, name="delivery_photo"
    ),
]
