from django.contrib.auth.views import LoginView, LogoutView
from django.urls import path

from delivery.views import administration, client, courier, dispatcher, report, supervisor
from delivery.views.home import home

urlpatterns = [
    path("", home, name="home"),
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
    path("orders/<int:pk>/waive-code/", dispatcher.order_waive_code, name="order_waive_code"),
    path(
        "orders/<int:pk>/photo/<int:attempt_pk>/", dispatcher.delivery_photo, name="delivery_photo"
    ),
    path("my-orders/", client.own_order_list, name="own_orders"),
    path("my-orders/new/", client.own_order_create, name="own_order_create"),
    path("couriers/", supervisor.courier_list, name="couriers"),
    path("couriers/<int:pk>/reassign/", supervisor.courier_reassign, name="courier_reassign"),
    path("report/", report.report, name="report"),
    path("report/orders/", report.report_order_list, name="report_orders"),
    path("users/", administration.user_list, name="users"),
    path("users/new/", administration.user_create, name="user_create"),
    path("users/<int:pk>/", administration.user_edit, name="user_edit"),
    path("roles/", administration.role_list, name="roles"),
    path("roles/<int:pk>/", administration.role_edit, name="role_edit"),
    path("reasons/", administration.reason_list, name="reasons"),
    path("reasons/new/", administration.reason_create, name="reason_create"),
    path("reasons/<int:pk>/", administration.reason_edit, name="reason_edit"),
    path("tasks/", courier.task_list, name="tasks"),
    path("tasks/<int:pk>/", courier.task_detail, name="task"),
    path("tasks/<int:pk>/move/", courier.task_move, name="task_move"),
    path("tasks/<int:pk>/return/", courier.task_return, name="task_return"),
    path("tasks/<int:pk>/deliver/", courier.task_deliver, name="task_deliver"),
    path("tasks/<int:pk>/fail/", courier.task_fail, name="task_fail"),
]
