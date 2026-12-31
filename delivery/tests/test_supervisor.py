from datetime import timedelta

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from delivery.models import Order
from delivery.services.transitions import assign_courier
from delivery.tests.factories import create_order, create_reason, create_user


class ReassignTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.supervisor = create_user("supervisor", "supervisor")
        cls.sender = create_user("client", "client")
        cls.courier = create_user("courier", "courier")
        cls.other = create_user("other", "courier")
        cls.sick = create_reason("withdrawal")
        cls.orders = [create_order(cls.sender) for _ in range(2)]
        for order in cls.orders:
            assign_courier(cls.supervisor, order.pk, cls.courier)
        cls.list_url = reverse("couriers")
        cls.url = reverse("courier_reassign", args=[cls.courier.pk])
        cls.data = {"courier": cls.other.pk, "reason": cls.sick.pk}

    def setUp(self):
        self.client.force_login(self.supervisor)

    def test_only_the_right_role_opens_the_pages(self):
        dispatcher, admin = create_user("d", "dispatcher"), create_user("a", "admin")
        for user in [dispatcher, admin, self.courier, self.sender]:
            self.client.force_login(user)
            with self.subTest(user=user):
                self.assertEqual(self.client.get(self.list_url).status_code, 403)
                self.assertEqual(self.client.get(self.url).status_code, 403)
                self.assertEqual(self.client.post(self.url, self.data).status_code, 403)
        self.assertEqual(self.courier.attempts.filter(status="assigned").count(), 2)

    def test_list_shows_the_workload(self):
        self.courier.attempts.filter(order=self.orders[0]).update(status="in_transit")
        past = timezone.now() - timedelta(hours=1)
        Order.objects.filter(pk=self.orders[1].pk).update(
            window_start=past - timedelta(hours=1), window_end=past
        )
        page = self.client.get(self.list_url)
        rows = [(c, c.active_tasks, c.cargo_tasks, c.overdue_tasks) for c in page.context["page"]]
        self.assertEqual(rows, [(self.courier, 2, 1, 1), (self.other, 0, 0, 0)])

    def test_finished_tasks_are_not_overdue(self):
        past = timezone.now() - timedelta(hours=1)
        Order.objects.filter(pk=self.orders[0].pk).update(
            window_start=past - timedelta(hours=1), window_end=past
        )
        self.courier.attempts.filter(order=self.orders[0]).update(status="delivered")
        courier = self.client.get(self.list_url).context["page"][0]
        self.assertEqual((courier.active_tasks, courier.overdue_tasks), (1, 0))

    def test_couriers_without_tasks_are_listed_apart(self):
        page = self.client.get(self.list_url)
        self.assertEqual(page.context["busy"], [self.courier])
        self.assertEqual(page.context["free"], [self.other])
        self.assertContains(page, "Всего курьеров: 2")
        for title in ["С заданиями", "Без заданий"]:
            self.assertContains(page, f'{title} <span class="muted">1</span>')

    def test_disabled_courier_without_tasks_is_not_listed(self):
        self.other.is_active = False
        self.other.save()
        page = self.client.get(self.list_url)
        self.assertEqual(list(page.context["page"]), [self.courier])

    def test_disabled_couriers_come_first(self):
        disabled = create_user("z", "courier")
        assign_courier(self.supervisor, create_order(self.sender).pk, disabled)
        disabled.is_active = False
        disabled.save()
        page = self.client.get(self.list_url)
        self.assertEqual(list(page.context["page"]), [disabled, self.courier, self.other])
        self.assertContains(page, "отключен")

    def test_only_active_tasks_are_listed(self):
        self.courier.attempts.filter(order=self.orders[0]).update(status="delivered")
        page = self.client.get(self.url)
        self.assertContains(page, self.orders[1].number)
        self.assertNotContains(page, self.orders[0].number)

    def test_orders_the_user_cannot_see_are_not_listed(self):
        view_all = self.supervisor.role.capabilities.get(code="order.view_all")
        self.supervisor.role.capabilities.remove(view_all)
        page = self.client.get(self.url)
        for order in self.orders:
            self.assertNotContains(page, order.number)

    def test_all_tasks_are_handed_over(self):
        for text in ["передано заявок 2", "Передавать нечего"]:
            page = self.client.post(self.url, self.data, follow=True)
            self.assertRedirects(page, self.list_url)
            self.assertContains(page, text)
        self.assertEqual(self.other.attempts.filter(status="assigned").count(), 2)

    def test_bad_choice_is_refused(self):
        wrong = [
            {"courier": self.courier.pk, "reason": self.sick.pk},
            {"courier": self.sender.pk, "reason": self.sick.pk},
            {"courier": self.other.pk, "reason": create_reason("cancellation").pk},
            {"courier": self.other.pk},
        ]
        for data in wrong:
            with self.subTest(data=data):
                self.assertContains(self.client.post(self.url, data), 'class="error"')
        self.assertFalse(self.other.attempts.exists())

    def test_free_courier_has_nothing_to_hand_over(self):
        page = self.client.get(reverse("courier_reassign", args=[self.other.pk]))
        self.assertContains(page, "передавать нечего")
        self.assertNotContains(page, "Передать все")

    def test_only_couriers_are_found(self):
        for pk in [self.sender.pk, self.supervisor.pk, 0]:
            url = reverse("courier_reassign", args=[pk])
            self.assertEqual(self.client.get(url).status_code, 404)

    def test_csrf_token_is_needed(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.supervisor)
        self.assertEqual(client.post(self.url, self.data).status_code, 403)
