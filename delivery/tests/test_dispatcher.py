from datetime import datetime, timedelta
from unittest import mock
from urllib.parse import parse_qsl

from django.core.exceptions import PermissionDenied
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from delivery.models import DeliveryAttempt, Order
from delivery.services import orders
from delivery.services.permissions import visible_orders
from delivery.services.transitions import Proof, assign_courier, cancel_order, change_attempt_status
from delivery.tests.factories import create_order, create_reason, create_user
from delivery.views.windows import ready_windows

NEW_ORDER = {
    "recipient_name": "Получатель",
    "recipient_phone": "+7 700 000 00 00",
    "pickup_address": "Склад",
    "delivery_address": "Дом",
    "window_start": "2099-01-10T10:00",
    "window_end": "2099-01-10T14:00",
    "weight_kg": "1.5",
    "length_cm": "10",
    "width_cm": "10",
    "height_cm": "10",
}
EDIT = {key: NEW_ORDER[key] for key in ["delivery_address", "window_start", "window_end"]}
ACTIONS = ["order_assign", "order_cancel", "order_code", "order_waive_code"]


class DispatcherTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.dispatcher = create_user("dispatcher", "dispatcher")
        cls.courier = create_user("courier", "courier")
        cls.other_courier = create_user("other", "courier")
        cls.sender = create_user("client", "client")
        cls.not_home = create_reason("delivery", counts=True)
        cls.sick = create_reason("withdrawal")
        cls.refused = create_reason("cancellation")
        cls.order = create_order(cls.sender)

    def setUp(self):
        self.client.force_login(self.dispatcher)

    def url(self, name, order=None):
        return reverse(name, args=[(order or self.order).pk])

    def assign(self, order=None, courier=None):
        order = order or self.order
        return assign_courier(self.dispatcher, order.pk, courier or self.courier)

    def move(self, attempt, *statuses, **details):
        for status in statuses:
            change_attempt_status(attempt.courier, attempt.pk, status, **details)

    def found(self, **params):
        page = self.client.get(reverse("orders"), params).context["page"]
        return {order.pk for order in page}


class AccessTests(DispatcherTestCase):
    def test_login_and_logout(self):
        self.client.logout()
        response = self.client.get(reverse("orders"))
        self.assertRedirects(response, "/login/?next=/orders/")
        data = {"username": "dispatcher", "password": "secret"}
        response = self.client.post("/login/", data, follow=True)
        self.assertRedirects(response, "/orders/")
        self.client.post("/logout/")
        self.assertEqual(self.client.get(reverse("orders")).status_code, 302)

    def test_disabled_user_loses_access_at_once(self):
        self.dispatcher.is_active = False
        self.dispatcher.save()
        self.assertEqual(self.client.get(reverse("orders")).status_code, 302)

    def test_strangers_get_404_on_every_order_page(self):
        pages = [("get", "order"), ("get", "order_edit"), ("post", "order_edit")]
        pages += [("post", name) for name in ACTIONS]
        for user in [self.courier, create_user("stranger", "client"), create_user("a", "admin")]:
            self.client.force_login(user)
            for method, name in pages:
                with self.subTest(user=user.username, page=name):
                    response = getattr(self.client, method)(self.url(name))
                    self.assertEqual(response.status_code, 404)

    def test_client_cannot_manage_their_own_order(self):
        self.client.force_login(self.sender)
        pages = [("get", "order"), ("get", "order_edit"), ("post", "order_edit")]
        pages += [("post", name) for name in ACTIONS]
        for method, name in pages:
            with self.subTest(page=name, method=method):
                self.assertEqual(getattr(self.client, method)(self.url(name)).status_code, 403)
        start, end = self.order.window_start, self.order.window_end
        with self.assertRaises(PermissionDenied):
            orders.edit_order(self.sender, self.order.pk, "Другой дом", start, end)
        with self.assertRaises(PermissionDenied):
            orders.reissue_code(self.sender, self.order.pk)
        with self.assertRaises(PermissionDenied):
            orders.waive_code(self.sender, self.order.pk, create_reason("code_waiver"))

    def test_other_roles_cannot_open_the_list_and_the_form(self):
        for user in [self.courier, self.sender, create_user("a", "admin")]:
            self.client.force_login(user)
            for name in ["orders", "order_create"]:
                with self.subTest(user=user.username, page=name):
                    self.assertEqual(self.client.get(reverse(name)).status_code, 403)

    def test_changes_need_post_and_csrf_token(self):
        for name in ACTIONS:
            self.assertRedirects(self.client.get(self.url(name)), self.url("order"))
        self.assertFalse(self.order.audit.exists())
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.dispatcher)
        response = client.post(self.url("order_code"))
        self.assertContains(response, "Форма устарела", status_code=403)

    def test_server_error_page_is_ours(self):
        self.client.raise_request_exception = False
        with mock.patch("delivery.views.dispatcher.visible_orders", side_effect=RuntimeError):
            with self.assertLogs("django.request", "ERROR"):
                response = self.client.get(reverse("orders"))
        self.assertContains(response, "Что-то сломалось", status_code=500)

    def test_browser_is_told_to_load_only_our_files(self):
        policy = self.client.get(reverse("orders"))["Content-Security-Policy"]
        self.assertIn("default-src 'self'", policy)
        self.assertNotIn("unsafe", policy)

    def test_browser_keeps_no_copies_of_pages(self):
        for url in [reverse("orders"), self.url("order"), reverse("order_create")]:
            with self.subTest(url):
                self.assertIn("no-store", self.client.get(url)["Cache-Control"])

    def test_search_finds_nothing_for_those_who_cannot_see_the_order(self):
        params = {"search": self.order.recipient_name}
        self.assertEqual(self.found(**params), {self.order.pk})
        for user in [self.courier, create_user("stranger", "client"), create_user("a", "admin")]:
            with self.subTest(user.username):
                self.assertFalse(orders.matching(visible_orders(user), params["search"]).exists())
                self.client.force_login(user)
                response = self.client.get(reverse("orders"), params)
                self.assertEqual(response.status_code, 403)
                self.assertNotContains(response, self.order.recipient_name, status_code=403)

    def test_search_text_is_neither_run_nor_trusted(self):
        for text in ["' OR 1=1 --", "<script>alert(1)</script>", "1'); DROP TABLE x; --", "\x00"]:
            with self.subTest(text):
                response = self.client.get(reverse("orders"), {"search": text})
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, "<script>alert")

    def test_script_gets_the_address_instead_of_a_redirect(self):
        headers = {"X-Form": "script"}
        response = self.client.post(self.url("order_code"), headers=headers)
        self.assertEqual((response.status_code, response["X-Location"]), (204, self.url("order")))
        self.assertContains(self.client.get(self.url("order")), "Выдан новый код", count=2)
        self.client.logout()
        response = self.client.post(self.url("order_code"), headers=headers)
        self.assertTrue(response["X-Location"].startswith("/login/"))

    def test_photo_is_shown_only_to_those_who_see_the_order(self):
        attempt = self.assign()
        self.move(attempt, "accepted", "picked_up", "in_transit")
        self.move(attempt, "delivered", proof=Proof("1234", b"photo"))
        url = reverse("delivery_photo", args=[self.order.pk, attempt.pk])
        self.assertEqual(self.client.get(url).content, b"photo")
        foreign = reverse("delivery_photo", args=[create_order(self.sender).pk, attempt.pk])
        self.assertEqual(self.client.get(foreign).status_code, 404)
        self.client.force_login(self.other_courier)
        self.assertEqual(self.client.get(url).status_code, 404)


class ListTests(DispatcherTestCase):
    def test_filters(self):
        working = create_order(self.sender)
        self.assign(working)
        self.assertEqual(self.found(status="created"), {self.order.pk})
        self.assertEqual(self.found(status="in_progress"), {working.pk})
        self.assertEqual(self.found(courier=self.courier.pk), {working.pk})
        self.assertEqual(self.found(courier=self.other_courier.pk), set())

    def test_courier_filter_uses_the_latest_attempt(self):
        self.assign()
        assign_courier(self.dispatcher, self.order.pk, self.other_courier, self.sick)
        self.assertEqual(self.found(courier=self.courier.pk), set())
        self.assertEqual(self.found(courier=self.other_courier.pk), {self.order.pk})

    def test_search(self):
        fields = {"recipient_name": "Алия Тестова", "recipient_phone": "+7 (701) 555-12-34"}
        order = create_order(self.sender, **fields)
        order.refresh_from_db()
        number = str(order.number)
        for text in [number, f" {number} ", "алия", "Тестова", "87015551234", "+7 701 555", "1234"]:
            with self.subTest(text):
                self.assertEqual(self.found(search=text), {order.pk})
        for text in ["Нет такого", number[1:], "555-99", "%", "701"]:
            with self.subTest(text):
                self.assertEqual(self.found(search=text), set())
        self.assertEqual(self.found(search=number, status="delivered"), set())

    def test_day_filter_uses_almaty_time(self):
        # 20:00 UTC on January 9 is already January 10 in Almaty
        start = datetime.fromisoformat("2099-01-09T20:00:00+00:00")
        order = create_order(self.sender, window_start=start, window_end=start + timedelta(hours=2))
        self.assertEqual(self.found(day="2099-01-10"), {order.pk})
        self.assertEqual(self.found(day="2099-01-09"), set())

    def test_problem_orders(self):
        self.assign(create_order(self.sender))
        past = timezone.now() - timedelta(days=1)
        window = {"window_start": past - timedelta(hours=1), "window_end": past}
        overdue = create_order(self.sender, **window)
        closed = create_order(self.sender, **window)
        cancel_order(self.dispatcher, closed.pk, self.refused)

        failed, retried = create_order(self.sender), create_order(self.sender)
        for order in [failed, retried]:
            attempt = self.assign(order)
            self.move(attempt, "accepted", "picked_up", "in_transit")
            self.move(attempt, "failed", reason=self.not_home)
        self.assign(retried)

        abandoned = create_order(self.sender)
        self.assign(abandoned, self.other_courier)
        self.other_courier.is_active = False
        self.other_courier.save()

        self.assertEqual(self.found(problems="on"), {overdue.pk, failed.pk, abandoned.pk})
        response = self.client.get(reverse("orders"))
        for text in ["просрочена", "нужна новая попытка", "курьер отключен"]:
            self.assertContains(response, text, count=1)

    def test_urgent_problems_come_first(self):
        created = []
        for days in [1, 3, 2]:
            end = timezone.now() - timedelta(days=days)
            window = {"window_start": end - timedelta(hours=1), "window_end": end}
            created.append(create_order(self.sender, **window))
        yesterday, oldest, older = created
        page = self.client.get(reverse("orders"), {"problems": "on"}).context["page"]
        self.assertEqual(list(page), [oldest, older, yesterday])

    def test_number_of_orders_above_the_list(self):
        total = Order.objects.count()
        self.assertContains(self.client.get(reverse("orders")), f"Всего заявок: {total}")
        page = self.client.get(reverse("orders"), {"status": "delivered"})
        self.assertNotContains(page, "Всего заявок")
        create_order(self.sender, recipient_name="Алия")
        page = self.client.get(reverse("orders"), {"search": "Алия"})
        self.assertContains(page, f"Найдено 1 из {total + 1}")

    def test_pages_keep_filters_and_do_not_add_queries(self):
        with mock.patch("delivery.views.dispatcher.PAGE_SIZE", 2):
            for _ in range(2):
                self.assign(create_order(self.sender))
            response = self.client.get(reverse("orders"), {"status": "in_progress"})
            self.assertNotContains(response, "Вперед")
            self.assign(create_order(self.sender))
            response = self.client.get(reverse("orders"), {"status": "in_progress"})
            self.assertContains(response, "?status=in_progress&amp;page=2")
        with self.assertNumQueries(14):
            self.client.get(reverse("orders"))

    def test_counters_match_the_lists_they_open(self):
        today = timezone.localdate()
        noon = timezone.localtime().replace(hour=12, minute=0)
        self.assign(create_order(self.sender))
        cancel_order(self.dispatcher, create_order(self.sender).pk, self.refused)
        past = timezone.now() - timedelta(days=1)
        create_order(self.sender, window_start=past - timedelta(hours=1), window_end=past)
        for start in [noon, noon - timedelta(days=1)]:
            order = create_order(
                self.sender, window_start=start, window_end=start + timedelta(hours=2)
            )
            attempt = self.assign(order)
            self.move(attempt, "accepted", "picked_up", "in_transit")
            self.move(attempt, "delivered", proof=Proof("1234", b"photo"))

        counters = self.client.get(reverse("orders")).context["counters"]
        expected = {"all": 6, "created": 2, "in_progress": 1, "problems": 1, "delivered": 1}
        self.assertEqual(counters, expected)
        lists = {
            "all": {},
            "created": {"status": "created"},
            "in_progress": {"status": "in_progress"},
            "problems": {"problems": "on"},
            "delivered": {"status": "delivered", "day": today.isoformat()},
        }
        for name, params in lists.items():
            with self.subTest(name):
                self.assertEqual(len(self.found(**params)), counters[name])
                response = self.client.get(reverse("orders"), params)
                self.assertEqual(response.context["tile"], name)
                self.assertContains(response, 'aria-current="true"', count=1)
        mixed = self.client.get(reverse("orders"), {"status": "created", "problems": "on"})
        self.assertIsNone(mixed.context["tile"])
        self.assertNotContains(mixed, 'aria-current="true"')

    def test_wrong_filter_does_not_break_the_page(self):
        response = self.client.get(reverse("orders"), {"day": "x", "courier": "x", "page": "x"})
        self.assertEqual(response.status_code, 200)
        response = self.client.get(reverse("orders"), {"day": "9999-12-31"})
        self.assertEqual(response.status_code, 200)


class OrderTests(DispatcherTestCase):
    def steps(self):
        attempts = self.client.get(self.url("order")).context["attempts"]
        return [[(step["status"], step["state"]) for step in steps] for _, steps, _ in attempts]

    def test_steps_show_the_past_the_present_and_the_way_ahead(self):
        attempt = self.assign()
        self.move(attempt, "accepted")
        self.assertEqual(
            self.steps(),
            [
                [
                    ("assigned", "done"),
                    ("accepted", "current"),
                    ("picked_up", "ahead"),
                    ("in_transit", "ahead"),
                    ("delivered", "ahead"),
                ]
            ],
        )
        self.move(attempt, "picked_up", "in_transit")
        self.move(attempt, "delivered", proof=Proof("1234", b"photo"))
        self.assertEqual({state for _, state in self.steps()[0]}, {"done"})
        self.assertEqual(len(self.steps()[0]), 5)

    def test_warning_when_the_courier_already_has_the_cargo(self):
        attempt = self.assign()
        self.move(attempt, "accepted")
        self.assertNotContains(self.client.get(self.url("order")), "Груз уже у курьера")
        self.move(attempt, "picked_up")
        self.assertContains(self.client.get(self.url("order")), "Груз уже у курьера", count=2)

    def test_steps_of_a_stopped_attempt_end_where_it_stopped(self):
        attempt = self.assign()
        self.move(attempt, "accepted", "picked_up", "in_transit")
        self.move(attempt, "failed", reason=self.not_home)
        self.assign()
        assign_courier(self.dispatcher, self.order.pk, self.other_courier, self.sick)
        current, withdrawn, failed = self.steps()
        self.assertEqual(current[0], ("assigned", "current"))
        self.assertEqual(withdrawn, [("assigned", "done"), ("withdrawn", "stopped")])
        self.assertEqual(failed[-1], ("failed", "stopped"))
        page = self.client.get(self.url("order"))
        self.assertContains(page, f"<dt>Причина</dt><dd>{self.not_home}</dd>", html=False)
        self.assertContains(page, f"<dt>Кто отметил</dt><dd>{self.courier}</dd>", html=False)

    def test_create(self):
        response = self.client.post(reverse("order_create"), NEW_ORDER | {"sender": self.sender.pk})
        order = Order.objects.latest("pk")
        self.assertRedirects(response, self.url("order", order))
        self.assertEqual(order.window_start.isoformat(), "2099-01-10T05:00:00+00:00")
        self.assertEqual(order.audit.get().actor, self.dispatcher)

    def test_ready_windows_fill_the_form(self):
        now = datetime.fromisoformat("2099-01-10T15:00:00+05:00")
        labels = [label for label, _ in ready_windows(now)]
        expected = ["Сегодня 14 до 18", "Сегодня 18 до 22"]
        expected += ["Завтра 10 до 14", "Завтра 14 до 18", "Завтра 18 до 22"]
        self.assertEqual(labels, expected)
        window = dict(parse_qsl(ready_windows(now)[2][1]))
        self.assertEqual(window["window_start"], "2099-01-11T10:00")
        data = NEW_ORDER | window | {"sender": self.sender.pk}
        self.client.post(reverse("order_create"), data)
        order = Order.objects.latest("pk")
        self.assertEqual(order.window_end.isoformat(), "2099-01-11T09:00:00+00:00")

    def test_create_refuses_bad_values(self):
        cases = {
            "sender": self.courier.pk,
            "recipient_phone": "phone",
            "window_start": "0001-01-01T00:00",
            "window_end": "2099-01-10T09:00",
            "weight_kg": "0",
            "length_cm": "0",
        }
        for field, value in cases.items():
            with self.subTest(field):
                data = NEW_ORDER | {"sender": self.sender.pk, field: value}
                form = self.client.post(reverse("order_create"), data).context["form"]
                self.assertEqual(list(form.errors), [field])
        self.assertEqual(Order.objects.count(), 1)

    def test_window_that_has_passed_is_refused(self):
        past = {"window_start": "2026-01-10T10:00", "window_end": "2026-01-10T14:00"}
        new = NEW_ORDER | past | {"sender": self.sender.pk}
        self.assertContains(self.client.post(reverse("order_create"), new), "Это время уже прошло")
        page = self.client.post(self.url("order_edit"), EDIT | past)
        self.assertContains(page, "Это время уже прошло")
        self.assertEqual(Order.objects.count(), 1)

    def test_overdue_order_can_get_a_new_address(self):
        start = datetime.fromisoformat("2026-01-10T10:00:00+05:00")
        window = {"window_start": start, "window_end": start + timedelta(hours=4)}
        order = create_order(self.sender, **window)
        same = {"window_start": "2026-01-10T10:00", "window_end": "2026-01-10T14:00"}
        self.client.post(self.url("order_edit", order), same | {"delivery_address": "Новый дом"})
        order.refresh_from_db()
        self.assertEqual(order.delivery_address, "Новый дом")

    def test_edit_is_logged(self):
        self.client.post(self.url("order_edit"), EDIT | {"delivery_address": "Новый дом"})
        self.order.refresh_from_db()
        self.assertEqual(self.order.delivery_address, "Новый дом")
        entry = self.order.audit.get()
        self.assertEqual((entry.event, entry.actor), ("edited", self.dispatcher))
        self.assertEqual(entry.details["delivery_address"], ["Дом", "Новый дом"])
        self.assertContains(self.client.get(self.url("order")), "было «Дом», стало «Новый дом»")

    def test_edited_window_is_logged_in_utc_and_shown_in_almaty_time(self):
        self.client.post(self.url("order_edit"), EDIT | {"window_start": "2099-01-10T11:00"})
        old, new = self.order.audit.get().details["window_start"]
        self.assertTrue(old.endswith("+00:00"))
        self.assertEqual(new, "2099-01-10T06:00:00+00:00")
        self.assertContains(self.client.get(self.url("order")), "стало «10.01.2099 11:00»")

    def test_edit_without_changes_is_not_logged(self):
        self.client.post(self.url("order_edit"), EDIT)
        self.client.post(self.url("order_edit"), EDIT)
        self.assertEqual(self.order.audit.count(), 1)

    def test_edit_is_refused_while_the_courier_has_the_order(self):
        self.assign()
        response = self.client.post(self.url("order_edit"), EDIT, follow=True)
        self.assertContains(response, "адрес и окно менять нельзя")
        self.assertFalse(self.order.audit.exists())

    def test_closed_order_cannot_be_changed(self):
        cancel_order(self.dispatcher, self.order.pk, self.refused)
        for name, data in [("order_edit", EDIT), ("order_code", {})]:
            response = self.client.post(self.url(name), data, follow=True)
            self.assertContains(response, "Заявка уже закрыта")
        self.assertEqual(self.order.audit.count(), 1)

    def test_open_card_learns_about_a_new_code(self):
        def version():
            page = self.client.get(self.url("order")).content.decode()
            return page.split('data-version="')[1].split('"')[0]

        before = version()
        self.client.post(self.url("order_code"))
        self.assertNotEqual(version(), before)

    def test_new_code_unlocks_the_delivery(self):
        Order.objects.filter(pk=self.order.pk).update(code_failures=5)
        self.assertContains(self.client.get(self.url("order")), "Код заблокирован")
        with mock.patch("delivery.services.orders.randbelow", return_value=42):
            self.client.post(self.url("order_code"))
        self.order.refresh_from_db()
        self.assertEqual((self.order.confirmation_code, self.order.code_failures), ("0042", 0))
        entry = self.order.audit.get()
        self.assertEqual((entry.event, entry.details), ("code_reissued", {}))

    def test_code_is_chosen_when_the_order_is_created(self):
        for data, required in [({"code_required": "on"}, True), ({}, False)]:
            self.client.post(reverse("order_create"), NEW_ORDER | {"sender": self.sender.pk} | data)
            self.assertIs(Order.objects.latest("pk").code_required, required)

    def test_permission_to_deliver_without_the_code(self):
        reason = create_reason("code_waiver")
        for _ in range(2):
            self.client.post(self.url("order_waive_code"), {"reason": reason.pk})
        self.order.refresh_from_db()
        self.assertFalse(self.order.code_required)
        entry = self.order.audit.get()
        self.assertEqual(
            (entry.event, entry.reason, entry.actor), ("code_waived", reason, self.dispatcher)
        )
        page = self.client.get(self.url("order"))
        self.assertContains(page, "По фото, без кода")
        self.assertNotContains(page, self.order.confirmation_code)
        self.client.post(self.url("order_code"))
        self.order.refresh_from_db()
        self.assertTrue(self.order.code_required)

    def test_permission_needs_a_suitable_reason(self):
        for data in [{}, {"reason": self.not_home.pk}]:
            page = self.client.post(self.url("order_waive_code"), data, follow=True)
            self.assertContains(page, "Заполните все поля")
        with self.assertRaises(orders.OrderError):
            orders.waive_code(self.dispatcher, self.order.pk, self.not_home)
        self.order.refresh_from_db()
        self.assertTrue(self.order.code_required)
        cancel_order(self.dispatcher, self.order.pk, self.refused)
        with self.assertRaises(orders.OrderError):
            orders.waive_code(self.dispatcher, self.order.pk, create_reason("code_waiver"))

    def test_workload_is_shown_when_a_courier_is_chosen(self):
        assign_courier(self.dispatcher, create_order(self.sender).pk, self.courier)
        page = self.client.get(self.url("order"))
        self.assertContains(page, f"{self.courier.name} (1)")
        self.assertContains(page, f"{self.other_courier.name} (0)")

    def test_assign_and_reassign(self):
        self.client.post(self.url("order_assign"), {"courier": self.courier.pk})
        other = {"courier": self.other_courier.pk}
        self.client.post(self.url("order_assign"), other)
        self.assertEqual(DeliveryAttempt.objects.get().courier, self.courier)
        self.client.post(self.url("order_assign"), other | {"reason": self.sick.pk})
        self.assertEqual(
            list(self.order.attempts.order_by("number").values_list("courier", "status")),
            [(self.courier.pk, "withdrawn"), (self.other_courier.pk, "assigned")],
        )

    def test_repeated_assignment_succeeds_and_writes_nothing(self):
        for _ in range(2):
            data = {"courier": self.courier.pk}
            response = self.client.post(self.url("order_assign"), data, follow=True)
            self.assertContains(response, "Курьер назначен")
        self.assertEqual(self.order.attempts.get().history.count(), 1)

    def test_cancel_needs_a_reason(self):
        self.client.post(self.url("order_cancel"))
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "created")
        self.client.post(self.url("order_cancel"), {"reason": self.refused.pk})
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "cancelled")
