from datetime import timedelta

from django.db import IntegrityError, connection, transaction
from django.db.models import ProtectedError
from django.test import TestCase
from django.utils import timezone

from delivery.models import (
    AttemptStatus,
    AttemptStatusHistory,
    AuditLog,
    DeliveryAttempt,
    FailureReason,
    Order,
    ProofOfDelivery,
    Role,
    User,
)


class ConstraintTests(TestCase):
    """Writes go straight to the database, no form or service checks them first."""

    @classmethod
    def setUpTestData(cls):
        role = Role.objects.create(code="any", name="Любая")
        cls.user = User.objects.create_user("user", "secret", name="Имя", role=role)
        cls.reason = FailureReason.objects.create(name="Нет дома", applies_to="delivery")
        cls.order = cls.create_order()
        cls.attempt = cls.create_attempt()

    @classmethod
    def create_order(cls, **changes):
        now = timezone.now()
        fields = {
            "sender": cls.user,
            "recipient_name": "Получатель",
            "recipient_phone": "+77000000000",
            "pickup_address": "Склад",
            "delivery_address": "Дом",
            "window_start": now,
            "window_end": now + timedelta(hours=2),
            "weight_kg": 1,
            "length_cm": 10,
            "width_cm": 10,
            "height_cm": 10,
            "confirmation_code": "1234",
        }
        return Order.objects.create(**(fields | changes))

    @classmethod
    def create_attempt(cls, **changes):
        fields = {"order": cls.order, "courier": cls.user, "assigned_by": cls.user, "number": 1}
        return DeliveryAttempt.objects.create(**(fields | changes))

    def create_history(self, **changes):
        fields = {"attempt": self.attempt, "to_status": "assigned", "changed_by": self.user}
        return AttemptStatusHistory.objects.create(**(fields | changes))

    def create_audit(self, **changes):
        fields = {"order": self.order, "event": "created", "actor": self.user}
        return AuditLog.objects.create(**(fields | changes))

    def assert_rejected(self, rule, action, *args, **kwargs):
        with self.assertRaisesRegex(IntegrityError, rule), transaction.atomic():
            action(*args, **kwargs)

    def test_order_number_comes_from_the_database(self):
        # gaps are normal: a rejected insert also takes a number
        self.assertGreater(self.create_order().number, self.order.number)

    def test_order_number_is_unique(self):
        self.assert_rejected("number", self.create_order, number=self.order.number)

    def test_order_status_must_be_known(self):
        self.assert_rejected("order_status_valid", self.create_order, status="lost")

    def test_order_window_must_end_after_start(self):
        now = timezone.now()
        self.assert_rejected(
            "order_window_valid", self.create_order, window_start=now, window_end=now
        )

    def test_order_size_must_be_positive(self):
        for field in ["weight_kg", "length_cm", "width_cm", "height_cm"]:
            with self.subTest(field):
                self.assert_rejected("order_size_positive", self.create_order, **{field: 0})

    def test_order_code_must_have_four_digits(self):
        for code in ["123", "12a4", ""]:
            with self.subTest(code):
                self.assert_rejected(
                    "order_code_four_digits", self.create_order, confirmation_code=code
                )

    def test_attempt_status_must_be_known(self):
        self.assert_rejected(
            "attempt_status_valid", self.create_attempt, number=2, status="teleported"
        )

    def test_order_has_one_active_attempt(self):
        for status in ["assigned", "accepted", "picked_up", "in_transit"]:
            with self.subTest(status):
                self.assert_rejected(
                    "attempt_one_active_per_order", self.create_attempt, number=2, status=status
                )

    def test_new_attempt_is_allowed_after_a_finished_one(self):
        for number, status in enumerate(["delivered", "failed", "withdrawn"], start=2):
            self.create_attempt(number=number, status=status)
        DeliveryAttempt.objects.filter(pk=self.attempt.pk).update(status=AttemptStatus.FAILED)
        self.create_attempt(number=5)

    def test_attempt_number_is_unique_within_order(self):
        self.assert_rejected(
            "attempt_number_unique", self.create_attempt, number=1, status="failed"
        )

    def test_history_requires_reason(self):
        for status in ["failed", "withdrawn"]:
            with self.subTest(status):
                self.assert_rejected(
                    "history_reason_required", self.create_history, to_status=status
                )
                self.create_history(to_status=status, reason=self.reason)

    def test_history_statuses_must_be_known(self):
        self.assert_rejected("history_statuses_valid", self.create_history, to_status="lost")
        self.assert_rejected("history_statuses_valid", self.create_history, from_status="failed")

    def test_history_is_append_only(self):
        rows = AttemptStatusHistory.objects.filter(pk=self.create_history().pk)
        self.assert_rejected("append only", rows.update, to_status="accepted")
        self.assert_rejected("append only", self.delete_row, "delivery_attemptstatushistory")

    def test_audit_is_append_only(self):
        rows = AuditLog.objects.filter(pk=self.create_audit().pk)
        self.assert_rejected("append only", rows.update, event="edited")
        self.assert_rejected("append only", self.delete_row, "delivery_auditlog")

    def delete_row(self, table):
        with connection.cursor() as cursor:
            cursor.execute(f"DELETE FROM {table}")  # noqa: S608

    def test_audit_event_must_be_known(self):
        self.assert_rejected("audit_event_valid", self.create_audit, event="burned")

    def test_audit_requires_reason(self):
        for event in ["cancelled", "returned"]:
            with self.subTest(event):
                self.assert_rejected("audit_reason_required", self.create_audit, event=event)

    def test_reason_scope_must_be_known(self):
        self.assert_rejected(
            "reason_applies_to_valid", FailureReason.objects.create, name="x", applies_to="weather"
        )

    def test_only_delivery_reasons_count_toward_the_limit(self):
        for scope in ["pickup", "withdrawal", "cancellation"]:
            with self.subTest(scope):
                self.assert_rejected(
                    "reason_only_delivery_counts",
                    FailureReason.objects.create,
                    name=scope,
                    applies_to=scope,
                    counts_toward_limit=True,
                )

    def test_attempt_has_one_proof(self):
        ProofOfDelivery.objects.create(attempt=self.attempt, photo=b"x")
        self.assert_rejected(
            "attempt_id", ProofOfDelivery.objects.create, attempt=self.attempt, photo=b"y"
        )

    def test_proof_coordinates_come_in_pairs_and_in_range(self):
        for latitude, longitude in [(43, None), (None, 76), (91, 76), (43, 181)]:
            with self.subTest(latitude=latitude, longitude=longitude):
                self.assert_rejected(
                    "proof_coordinates_valid",
                    ProofOfDelivery.objects.create,
                    attempt=self.attempt,
                    photo=b"x",
                    latitude=latitude,
                    longitude=longitude,
                )

    def test_user_with_orders_cannot_be_deleted(self):
        with self.assertRaises(ProtectedError):
            self.user.delete()
