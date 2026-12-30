from django.test import TestCase

from delivery.services.permissions import visible_orders
from delivery.tests.factories import create_order, create_user


class VisibleOrdersTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.client_user = create_user("client", "client")
        cls.own = create_order(cls.client_user)
        cls.foreign = create_order(create_user("other", "client"))

    def test_client_sees_only_own_orders(self):
        self.assertCountEqual(visible_orders(self.client_user), [self.own])

    def test_dispatcher_and_supervisor_see_all_orders(self):
        for role in ["dispatcher", "supervisor"]:
            with self.subTest(role):
                self.assertCountEqual(
                    visible_orders(create_user(role, role)), [self.own, self.foreign]
                )

    def test_courier_and_admin_do_not_see_orders(self):
        for role in ["courier", "admin"]:
            with self.subTest(role):
                self.assertCountEqual(visible_orders(create_user(role, role)), [])
