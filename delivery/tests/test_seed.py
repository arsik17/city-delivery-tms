import os
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from delivery.models import (
    AttemptStatus,
    AttemptStatusHistory,
    DeliveryAttempt,
    Order,
    OrderStatus,
    User,
)
from delivery.services.reports import delivery_report


def seed(password="secret"):  # noqa: S107
    with mock.patch.dict(os.environ, {"SEED_PASSWORD": password}):
        call_command("seed", stdout=StringIO())


def failures_before_return():
    return {order.attempts.count() for order in Order.objects.filter(status="returned")}


class SeedTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()

    def test_seed_shows_every_branch(self):
        roles = set(User.objects.values_list("role__code", flat=True))
        self.assertEqual(roles, {"dispatcher", "courier", "supervisor", "admin", "client"})
        self.assertEqual(
            set(Order.objects.values_list("status", flat=True)), set(OrderStatus.values)
        )
        statuses = set(DeliveryAttempt.objects.values_list("status", flat=True))
        self.assertLessEqual(
            {AttemptStatus.WITHDRAWN, AttemptStatus.FAILED, AttemptStatus.DELIVERED}, statuses
        )
        self.assertEqual(failures_before_return(), {3})
        self.assertTrue(
            Order.objects.filter(status="in_progress", window_end__lt=timezone.now()).exists()
        )

    def test_second_run_changes_nothing(self):
        before = (User.objects.count(), Order.objects.count(), DeliveryAttempt.objects.count())
        seed()
        after = (User.objects.count(), Order.objects.count(), DeliveryAttempt.objects.count())
        self.assertEqual(before, after)

    def test_past_weeks_fill_the_report(self):
        today = timezone.localdate()
        report = delivery_report(
            User.objects.get(username="supervisor"), today - timedelta(days=6), today
        )
        for period in [report["totals"], report["earlier"]]:
            self.assertGreater(period["delivered"], period["on_time"])
            self.assertGreater(period["delivered"], period["first_trip"])
            self.assertGreater(period["travel_time"], timedelta(minutes=30))
        names = {row["name"] for row in report["couriers"] if row["id"]}
        self.assertEqual(len(names), 4)
        self.assertGreater(len(report["reasons"]), 1)
        midnight = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
        past = Order.objects.filter(created_at__lt=midnight)
        self.assertEqual(
            set(past.values_list("status", flat=True)),
            {OrderStatus.DELIVERED, OrderStatus.RETURNED},
        )


class SettingsTests(TestCase):
    @override_settings(FAILED_ATTEMPTS_LIMIT=2)
    def test_seed_follows_the_failure_limit(self):
        seed()
        self.assertEqual(failures_before_return(), {2})

    @override_settings(FAILED_ATTEMPTS_LIMIT=9)
    def test_nothing_happens_in_the_future(self):
        seed()
        self.assertFalse(
            AttemptStatusHistory.objects.filter(changed_at__gt=timezone.now()).exists()
        )

    def test_password_is_required(self):
        with self.assertRaises(CommandError):
            seed(password="")
        self.assertFalse(User.objects.exists())
