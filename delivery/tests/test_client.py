from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from delivery.models import Capability, Order
from delivery.services.transitions import assign_courier, change_attempt_status
from delivery.tests.factories import create_order, create_reason, create_user
from delivery.tests.test_dispatcher import NEW_ORDER


class ClientTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.dispatcher = create_user("dispatcher", "dispatcher")
        cls.courier = create_user("Марат", "courier")
        cls.sender = create_user("client", "client")
        cls.stranger = create_user("stranger", "client")
        cls.not_home = create_reason("delivery", counts=True)
        cls.order = create_order(cls.sender, confirmation_code="4821")
        cls.foreign = create_order(cls.stranger, recipient_name="Чужой получатель")

    def setUp(self):
        self.client.force_login(self.sender)

    def fail(self, order):
        attempt = assign_courier(self.dispatcher, order.pk, self.courier)
        for status in ["accepted", "picked_up", "in_transit"]:
            change_attempt_status(self.courier, attempt.pk, status)
        change_attempt_status(self.courier, attempt.pk, "failed", reason=self.not_home)

    def shown(self):
        page = self.client.get(reverse("own_orders")).context["page"]
        return [order.pk for order in page]

    def test_home_opens_own_orders(self):
        self.assertRedirects(self.client.get("/"), reverse("own_orders"))

    def test_only_own_orders_are_shown(self):
        self.assertEqual(self.shown(), [self.order.pk])
        self.assertNotContains(self.client.get(reverse("own_orders")), "Чужой получатель")

    def test_role_that_sees_everything_still_gets_only_own_orders(self):
        self.sender.role.capabilities.add(Capability.objects.get(code="order.view_all"))
        self.assertEqual(self.shown(), [self.order.pk])

    def test_other_roles_cannot_open_the_pages(self):
        for user in [self.dispatcher, self.courier, create_user("a", "admin")]:
            self.client.force_login(user)
            for name in ["own_orders", "own_order_create"]:
                with self.subTest(user=user.username, page=name):
                    self.assertEqual(self.client.get(reverse(name)).status_code, 403)

    def test_role_without_the_right_to_create_only_sees_the_list(self):
        self.sender.role.capabilities.remove(Capability.objects.get(code="order.create"))
        self.assertNotContains(self.client.get(reverse("own_orders")), "Создать заявку")
        self.assertEqual(self.client.get(reverse("own_order_create")).status_code, 403)

    def test_progress_is_shown_without_the_code_and_the_courier(self):
        self.fail(self.order)
        page = self.client.get(reverse("own_orders"))
        self.assertContains(page, "Не вручена")
        self.assertContains(page, self.not_home.name)
        self.assertNotContains(page, "4821")
        self.assertNotContains(page, self.courier.name)

    def test_last_attempt_is_shown(self):
        self.fail(self.order)
        assign_courier(self.dispatcher, self.order.pk, self.courier)
        page = self.client.get(reverse("own_orders"))
        self.assertContains(page, "<strong>Назначена</strong>")
        self.assertNotContains(page, self.not_home.name)

    def test_create(self):
        response = self.client.post(reverse("own_order_create"), NEW_ORDER)
        self.assertRedirects(response, reverse("own_orders"))
        order = Order.objects.latest("pk")
        self.assertEqual((order.sender, order.status), (self.sender, "created"))
        self.assertEqual(order.audit.get().actor, self.sender)

    def test_sender_cannot_be_replaced(self):
        self.client.post(reverse("own_order_create"), NEW_ORDER | {"sender": self.stranger.pk})
        self.assertEqual(Order.objects.latest("pk").sender, self.sender)

    def test_bad_values_are_refused(self):
        past = {"window_start": "2026-01-10T10:00", "window_end": "2026-01-10T14:00"}
        for changes in [past, {"weight_kg": "0"}, {"recipient_phone": "phone"}]:
            with self.subTest(changes):
                page = self.client.post(reverse("own_order_create"), NEW_ORDER | changes)
                self.assertTrue(page.context["form"].errors)
        self.assertEqual(Order.objects.count(), 2)

    def test_number_of_queries_does_not_grow(self):
        self.fail(self.order)
        with CaptureQueriesContext(connection) as few:
            self.shown()
        for _ in range(3):
            self.fail(create_order(self.sender))
        with self.assertNumQueries(len(few)):
            self.shown()
