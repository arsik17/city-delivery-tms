from datetime import timedelta

from django.core.exceptions import PermissionDenied
from django.test import TestCase
from django.utils import timezone

from delivery.models import Order, OutboxEvent
from delivery.services.orders import create_order
from delivery.tests.factories import create_user

NOW = timezone.now()
FIELDS = {
    "recipient_name": "Получатель",
    "recipient_phone": "+77000000000",
    "pickup_address": "Склад",
    "delivery_address": "Дом",
    "window_start": NOW,
    "window_end": NOW + timedelta(hours=2),
    "weight_kg": 1,
    "length_cm": 10,
    "width_cm": 10,
    "height_cm": 10,
}


class CreateOrderTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.client_user = create_user("client", "client")

    def test_creation_is_logged_without_personal_data(self):
        order = create_order(self.client_user, self.client_user, **FIELDS)
        self.assertRegex(order.confirmation_code, r"^\d{4}$")
        self.assertEqual(order.audit.get().event, "created")
        event = OutboxEvent.objects.get()
        self.assertEqual(event.payload, {"order": order.number, "status": "created"})

    def test_client_cannot_create_for_another_client(self):
        with self.assertRaises(PermissionDenied):
            create_order(self.client_user, create_user("other", "client"), **FIELDS)
        self.assertFalse(Order.objects.exists())

    def test_dispatcher_creates_for_a_client(self):
        order = create_order(create_user("d", "dispatcher"), self.client_user, **FIELDS)
        self.assertEqual(order.sender, self.client_user)

    def test_courier_cannot_create(self):
        courier = create_user("courier", "courier")
        with self.assertRaises(PermissionDenied):
            create_order(courier, courier, **FIELDS)
