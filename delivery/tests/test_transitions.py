import threading

from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.http import Http404
from django.test import TestCase, TransactionTestCase, override_settings

from delivery.models import AttemptStatusHistory, AuditLog, Order, OutboxEvent, ProofOfDelivery
from delivery.services.transitions import (
    Proof,
    TransitionError,
    assign_courier,
    cancel_order,
    change_attempt_status,
    reassign_all,
)
from delivery.tests.factories import create_order, create_reason, create_user


class TransitionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.dispatcher = create_user("dispatcher", "dispatcher")
        cls.supervisor = create_user("supervisor", "supervisor")
        cls.courier = create_user("courier", "courier")
        cls.other_courier = create_user("other", "courier")
        cls.client_user = create_user("client", "client")
        cls.not_ready = create_reason("pickup")
        cls.not_home = create_reason("delivery", counts=True)
        cls.postponed = create_reason("delivery")
        cls.sick = create_reason("withdrawal")
        cls.refused = create_reason("cancellation")
        cls.order = create_order(cls.client_user)

    def assign(self, courier=None, reason=None):
        return assign_courier(self.dispatcher, self.order.pk, courier or self.courier, reason)

    def move(self, attempt, *statuses, **kwargs):
        for status in statuses:
            attempt = change_attempt_status(self.courier, attempt.pk, status, **kwargs)
        return attempt

    def in_transit(self):
        return self.move(self.assign(), "accepted", "picked_up", "in_transit")

    def fail(self, reason):
        return self.move(self.in_transit(), "failed", reason=reason)

    def deliver(self, attempt, code="1234", photo=b"photo"):
        return self.move(attempt, "delivered", proof=Proof(code=code, photo=photo))

    def counts(self):
        models = [AttemptStatusHistory, AuditLog, OutboxEvent, ProofOfDelivery]
        return [model.objects.count() for model in models]

    def assert_order(self, **fields):
        self.order.refresh_from_db()
        for name, value in fields.items():
            self.assertEqual(getattr(self.order, name), value)

    def assert_refused(self, error, action, *args, **kwargs):
        before = self.counts()
        with self.assertRaises(error):
            action(*args, **kwargs)
        self.assertEqual(self.counts(), before)

    def test_full_delivery(self):
        attempt = self.deliver(self.in_transit())
        self.assert_order(status="delivered")
        self.assertEqual(bytes(attempt.proof.photo), b"photo")
        self.assertEqual(
            list(attempt.history.order_by("pk").values_list("from_status", "to_status")),
            [
                (None, "assigned"),
                ("assigned", "accepted"),
                ("accepted", "picked_up"),
                ("picked_up", "in_transit"),
                ("in_transit", "delivered"),
            ],
        )
        self.assertEqual(
            list(OutboxEvent.objects.order_by("pk").values_list("event_type", flat=True)),
            [
                "attempt.assigned",
                "order.in_progress",
                "attempt.accepted",
                "attempt.picked_up",
                "attempt.in_transit",
                "attempt.delivered",
                "order.delivered",
            ],
        )

    def test_events_hold_only_numbers_and_statuses(self):
        self.deliver(self.in_transit())
        for payload in OutboxEvent.objects.values_list("payload", flat=True):
            self.assertLessEqual(set(payload), {"order", "attempt", "status"})

    def test_steps_cannot_be_skipped(self):
        attempt = self.assign()
        for status in ["picked_up", "in_transit", "delivered", "failed", "withdrawn", "nonsense"]:
            with self.subTest(status):
                self.assert_refused(
                    TransitionError, self.move, attempt, status, reason=self.not_home
                )

    def test_finished_attempt_cannot_move(self):
        attempt = self.fail(self.not_home)
        self.assert_refused(TransitionError, self.move, attempt, "accepted")

    def test_repeated_request_writes_nothing(self):
        attempt = self.move(self.assign(), "accepted")
        before = self.counts()
        self.move(attempt, "accepted")
        self.assign()
        self.assertEqual(self.counts(), before)

    def test_courier_cannot_move_a_foreign_attempt(self):
        attempt = self.assign()
        self.assert_refused(
            Http404, change_attempt_status, self.other_courier, attempt.pk, "accepted"
        )

    def test_only_courier_role_moves_attempts(self):
        attempt = self.assign()
        for user in [self.dispatcher, self.client_user]:
            with self.subTest(user.username):
                self.assert_refused(
                    PermissionDenied, change_attempt_status, user, attempt.pk, "accepted"
                )

    def test_disabled_courier_cannot_work(self):
        attempt = self.assign()
        self.courier.is_active = False
        self.assert_refused(PermissionDenied, self.move, attempt, "accepted")

    def test_only_dispatcher_assigns_and_cancels(self):
        for user in [self.courier, self.client_user]:
            with self.subTest(user.username):
                self.assert_refused(
                    PermissionDenied, assign_courier, user, self.order.pk, self.courier
                )
                self.assert_refused(
                    PermissionDenied, cancel_order, user, self.order.pk, self.refused
                )

    def test_only_courier_can_be_assigned(self):
        self.assert_refused(TransitionError, self.assign, self.client_user)

    def test_failure_needs_a_reason_of_the_right_kind(self):
        accepted = self.move(self.assign(), "accepted")
        for reason in [None, self.not_home]:
            self.assert_refused(TransitionError, self.move, accepted, "failed", reason=reason)
        in_transit = self.move(accepted, "picked_up", "in_transit")
        for reason in [None, self.not_ready]:
            self.assert_refused(TransitionError, self.move, in_transit, "failed", reason=reason)

    def test_order_returns_after_three_counted_failures(self):
        for _ in range(2):
            self.fail(self.not_home)
            self.assert_order(status="in_progress")
        self.fail(self.not_home)
        self.assert_order(status="returned")
        entry = AuditLog.objects.get(event="returned")
        self.assertEqual((entry.actor, entry.reason), (self.courier, self.not_home))
        self.assert_refused(TransitionError, self.assign)

    def test_other_failures_do_not_count(self):
        for _ in range(3):
            self.fail(self.postponed)
            self.move(self.move(self.assign(), "accepted"), "failed", reason=self.not_ready)
        self.assert_order(status="in_progress")

    @override_settings(FAILED_ATTEMPTS_LIMIT=1)
    def test_limit_comes_from_settings(self):
        self.fail(self.not_home)
        self.assert_order(status="returned")

    def test_reassignment_withdraws_the_active_attempt(self):
        first = self.in_transit()
        self.assert_refused(TransitionError, self.assign, self.other_courier)
        second = self.assign(self.other_courier, self.sick)
        first.refresh_from_db()
        self.assertEqual((first.status, second.status, second.number), ("withdrawn", "assigned", 2))
        self.assertEqual(first.history.get(to_status="withdrawn").reason, self.sick)

    def test_all_tasks_of_a_courier_are_reassigned(self):
        in_transit = self.in_transit()
        second = create_order(self.client_user)
        assign_courier(self.dispatcher, second.pk, self.courier)
        foreign = create_order(self.client_user)
        untouched = assign_courier(self.dispatcher, foreign.pk, self.other_courier)
        moved = reassign_all(self.supervisor, self.courier, self.other_courier, self.sick)
        self.assertEqual(moved, 2)
        for order in [self.order, second]:
            old, new = order.attempts.order_by("number")
            self.assertEqual((old.status, new.status), ("withdrawn", "assigned"))
            self.assertEqual((new.courier, new.assigned_by), (self.other_courier, self.supervisor))
            self.assertEqual(old.history.latest("pk").reason, self.sick)
        self.assertEqual(in_transit.order.attempts.count(), 2)
        self.assertEqual(foreign.attempts.get(), untouched)
        before = self.counts()
        self.assertEqual(
            reassign_all(self.supervisor, self.courier, self.other_courier, self.sick), 0
        )
        self.assertEqual(self.counts(), before)

    def test_reassigning_everything_can_be_refused(self):
        self.assign()
        disabled = create_user("disabled", "courier")
        disabled.is_active = False
        for user in [self.dispatcher, self.courier, self.client_user]:
            args = (user, self.courier, self.other_courier, self.sick)
            self.assert_refused(PermissionDenied, reassign_all, *args)
        for courier, reason in [
            (self.courier, self.sick),
            (self.client_user, self.sick),
            (disabled, self.sick),
            (self.other_courier, self.refused),
            (self.other_courier, None),
        ]:
            args = (self.supervisor, self.courier, courier, reason)
            self.assert_refused(TransitionError, reassign_all, *args)

    def test_cancel_withdraws_the_active_attempt(self):
        attempt = self.in_transit()
        self.assert_refused(
            TransitionError, cancel_order, self.dispatcher, self.order.pk, self.sick
        )
        cancel_order(self.dispatcher, self.order.pk, self.refused)
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, "withdrawn")
        self.assert_order(status="cancelled")
        self.assertEqual(AuditLog.objects.get().reason, self.refused)

    def test_delivered_order_cannot_be_cancelled(self):
        self.deliver(self.in_transit())
        self.assert_refused(
            TransitionError, cancel_order, self.dispatcher, self.order.pk, self.refused
        )

    def test_delivery_needs_a_photo(self):
        attempt = self.in_transit()
        self.assert_refused(TransitionError, self.deliver, attempt, photo=b"")
        self.assert_refused(TransitionError, self.move, attempt, "delivered")
        self.assert_order(code_failures=0)

    def test_code_is_locked_after_five_wrong_entries(self):
        attempt = self.in_transit()
        for failures in range(1, 6):
            self.assert_refused(TransitionError, self.deliver, attempt, code="0000")
            self.assert_order(code_failures=failures, status="in_progress")
        self.assert_refused(TransitionError, self.deliver, attempt, code="1234")
        self.assert_order(code_failures=5)


class CommitTests(TransactionTestCase):
    """Real commits: what survives an error and what waits for a lock."""

    serialized_rollback = True

    def setUp(self):
        self.dispatcher = create_user("dispatcher", "dispatcher")
        self.courier = create_user("courier", "courier")
        self.order = create_order(self.dispatcher)
        self.attempt = assign_courier(self.dispatcher, self.order.pk, self.courier)

    def test_wrong_code_counter_survives_the_refusal(self):
        for status in ["accepted", "picked_up", "in_transit"]:
            change_attempt_status(self.courier, self.attempt.pk, status)
        with self.assertRaises(TransitionError):
            change_attempt_status(
                self.courier, self.attempt.pk, "delivered", proof=Proof("0000", b"photo")
            )
        self.order.refresh_from_db()
        self.assertEqual(self.order.code_failures, 1)

    def test_everything_is_rolled_back_if_the_event_is_not_written(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "ALTER TABLE delivery_outboxevent ADD CONSTRAINT broken CHECK (false) NOT VALID"
            )
        try:
            with self.assertRaisesRegex(Exception, "broken"):
                change_attempt_status(self.courier, self.attempt.pk, "accepted")
        finally:
            with connection.cursor() as cursor:
                cursor.execute("ALTER TABLE delivery_outboxevent DROP CONSTRAINT broken")
        self.attempt.refresh_from_db()
        self.assertEqual(self.attempt.status, "assigned")
        self.assertEqual(self.attempt.history.count(), 1)

    def test_transition_waits_for_the_order_lock(self):
        done = threading.Event()

        def accept():
            change_attempt_status(self.courier, self.attempt.pk, "accepted")
            done.set()
            connection.close()

        thread = threading.Thread(target=accept)
        with transaction.atomic():
            Order.objects.select_for_update().get(pk=self.order.pk)
            thread.start()
            self.assertFalse(done.wait(0.5))
        thread.join(5)
        self.assertTrue(done.is_set())

    def test_task_finished_during_the_wait_is_not_reassigned(self):
        supervisor = create_user("supervisor", "supervisor")
        other, sick = create_user("other", "courier"), create_reason("withdrawal")
        moved = []

        def reassign():
            moved.append(reassign_all(supervisor, self.courier, other, sick))
            connection.close()

        thread = threading.Thread(target=reassign)
        with transaction.atomic():
            Order.objects.select_for_update().get(pk=self.order.pk)
            thread.start()
            thread.join(0.5)
            self.assertTrue(thread.is_alive())
            self.attempt.status = "failed"
            self.attempt.save()
        thread.join(5)
        self.assertEqual(moved, [0])
        self.assertEqual(self.order.attempts.count(), 1)

    def test_two_taps_at_once_write_one_row(self):
        barrier = threading.Barrier(2)
        errors = []

        def accept():
            try:
                barrier.wait()
                change_attempt_status(self.courier, self.attempt.pk, "accepted")
            except Exception as error:
                errors.append(error)
            finally:
                connection.close()

        threads = [threading.Thread(target=accept) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        self.assertEqual(errors, [])
        self.assertEqual(self.attempt.history.filter(to_status="accepted").count(), 1)
