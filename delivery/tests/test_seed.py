import os
from io import StringIO
from unittest import mock

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from delivery.models import AttemptStatus, DeliveryAttempt, Order, OrderStatus, User


class SeedTests(TestCase):
    def seed(self, password="secret"):  # noqa: S107
        with mock.patch.dict(os.environ, {"SEED_PASSWORD": password}):
            call_command("seed", stdout=StringIO())

    def test_seed_shows_every_branch(self):
        self.seed()
        roles = set(User.objects.values_list("role__code", flat=True))
        self.assertEqual(roles, {"dispatcher", "courier", "supervisor", "admin", "client"})
        self.assertEqual(
            set(Order.objects.values_list("status", flat=True)), set(OrderStatus.values)
        )
        statuses = set(DeliveryAttempt.objects.values_list("status", flat=True))
        self.assertLessEqual(
            {AttemptStatus.WITHDRAWN, AttemptStatus.FAILED, AttemptStatus.DELIVERED}, statuses
        )
        self.assertEqual(Order.objects.get(status="returned").attempts.count(), 3)
        self.assertTrue(
            Order.objects.filter(status="in_progress", window_end__lt=timezone.now()).exists()
        )

    def test_second_run_changes_nothing(self):
        self.seed()
        before = (User.objects.count(), Order.objects.count(), DeliveryAttempt.objects.count())
        self.seed()
        after = (User.objects.count(), Order.objects.count(), DeliveryAttempt.objects.count())
        self.assertEqual(before, after)

    @override_settings(FAILED_ATTEMPTS_LIMIT=2)
    def test_seed_follows_the_failure_limit(self):
        self.seed()
        self.assertEqual(Order.objects.get(status="returned").attempts.count(), 2)

    def test_password_is_required(self):
        with self.assertRaises(CommandError):
            self.seed(password="")
        self.assertFalse(User.objects.exists())
