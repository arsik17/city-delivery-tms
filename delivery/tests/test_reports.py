import re
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from html import unescape
from itertools import pairwise
from unittest import mock
from zoneinfo import ZoneInfo

from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from delivery.models import Order, OrderOutcome
from delivery.services.reports import delivery_report, report_orders
from delivery.services.transitions import (
    Proof,
    assign_courier,
    cancel_order,
    change_attempt_status,
)
from delivery.tests.factories import create_order, create_reason, create_user

ALMATY = ZoneInfo("Asia/Almaty")
DAY = date(2027, 3, 10)


@contextmanager
def at(moment):
    with mock.patch("django.utils.timezone.now", return_value=moment.astimezone(UTC)):
        yield


class ReportTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.supervisor = create_user("supervisor", "supervisor")
        cls.sender = create_user("client", "client")
        cls.courier = create_user("courier", "courier")
        cls.other = create_user("other", "courier")
        cls.not_home = create_reason("delivery", counts=True)
        cls.not_ready = create_reason("pickup")
        cls.sick = create_reason("withdrawal")

    def order(self, day=DAY, **changes):
        """The window is from 10:00 to 14:00 in Almaty."""
        start = datetime(day.year, day.month, day.day, 10, tzinfo=ALMATY)
        window = {"window_start": start, "window_end": start + timedelta(hours=4)}
        return create_order(self.sender, **(window | changes))

    def finish(self, order, status, hour=12, minute=0, day=DAY, courier=None, travel=60):
        """Leads one attempt to its end at the given local time."""
        end = datetime(day.year, day.month, day.day, hour, minute, tzinfo=ALMATY)
        with at(end - timedelta(minutes=travel + 25)):
            attempt = assign_courier(self.supervisor, order.pk, courier or self.courier, self.sick)
            change_attempt_status(attempt.courier, attempt.pk, "accepted")
        with at(end - timedelta(minutes=travel)):
            for step in ["picked_up", "in_transit"]:
                change_attempt_status(attempt.courier, attempt.pk, step)
        details = {"proof": Proof("1234", b"photo")}
        if status == "failed":
            details = {"reason": self.not_home}
        with at(end):
            change_attempt_status(attempt.courier, attempt.pk, status, **details)
        return attempt

    def cargo_not_ready(self, order, courier=None):
        with at(datetime(2027, 3, 10, 8, tzinfo=ALMATY)):
            attempt = assign_courier(self.supervisor, order.pk, courier or self.courier)
            change_attempt_status(attempt.courier, attempt.pk, "accepted")
            change_attempt_status(attempt.courier, attempt.pk, "failed", reason=self.not_ready)

    def every_outcome(self):
        """One order of each kind, the returned one has three failures."""
        orders = {name: self.order() for name in OrderOutcome.values}
        self.finish(orders["on_time"], "failed", hour=9)
        self.finish(orders["on_time"], "delivered")
        self.finish(orders["late"], "delivered", hour=15)
        self.finish(orders["open"], "failed")
        for hour in [11, 12, 13]:
            self.finish(orders["returned"], "failed", hour=hour)
        cancel_order(self.supervisor, orders["cancelled"].pk, create_reason("cancellation"))
        return orders

    def report(self, first=DAY, last=DAY):
        return delivery_report(self.supervisor, first, last)


class ReportTests(ReportTestCase):
    def assert_totals(self, totals, **expected):
        self.assertEqual({name: totals[name] for name in expected}, expected)

    def test_empty_period(self):
        report = self.report()
        self.assert_totals(report["totals"], orders=0, delivered=0, returned=0, travel_time=None)
        self.assertEqual((report["reasons"], report["couriers"]), ([], []))

    def test_every_order_is_counted_once(self):
        self.every_outcome()
        report = self.report()
        totals = report["totals"]
        self.assert_totals(totals, orders=5, on_time=1, late=1, open=1, returned=1, cancelled=1)
        self.assertEqual(sum(totals[outcome] for outcome in OrderOutcome.values), 5)
        self.assertEqual(sum(row["orders"] for row in report["couriers"]), 5)
        self.assertEqual(sum(row["orders"] for row in report["reasons"]), 3)

    def test_delivery_is_on_time_until_the_window_ends(self):
        self.finish(self.order(), "delivered", hour=14)
        self.finish(self.order(), "delivered", hour=14, minute=1)
        self.finish(self.order(), "delivered", hour=9)
        self.assert_totals(self.report()["totals"], delivered=3, on_time=2, late=1)

    def test_day_of_the_window_in_almaty_is_counted(self):
        for hours in [-1, 0, 23, 24]:
            start = datetime(2027, 3, 10, tzinfo=ALMATY) + timedelta(hours=hours)
            order = self.order(window_start=start, window_end=start + timedelta(hours=4))
            self.cargo_not_ready(order)
        report = self.report()
        self.assertEqual(report["totals"]["orders"], 2)
        self.assertEqual(report["reasons"][0]["orders"], 2)
        self.assertEqual(report["couriers"][0]["orders"], 2)

    def test_day_of_the_delivery_does_not_matter(self):
        self.finish(self.order(), "delivered", day=DAY + timedelta(days=3))
        self.assert_totals(self.report()["totals"], orders=1, late=1)

    def test_overdue_orders_are_still_open(self):
        past = date(2026, 1, 10)
        self.order(past)
        self.finish(self.order(past), "delivered", day=past)
        self.assert_totals(self.report(past, past)["totals"], open=1, overdue=1)
        self.order(date(2100, 1, 10))
        future = self.report(date(2100, 1, 10), date(2100, 1, 10))
        self.assert_totals(future["totals"], open=1, overdue=0)

    def test_first_trip(self):
        for failures in [0, 0, 1, 2]:
            order = self.order()
            for hour in range(failures):
                self.finish(order, "failed", hour=9 + hour)
            self.finish(order, "delivered")
        # neither the change of the courier nor cargo that was not ready is a trip
        changed = self.order()
        self.cargo_not_ready(changed, self.other)
        assign_courier(self.supervisor, changed.pk, self.other)
        self.finish(changed, "delivered")
        self.finish(self.order(), "failed")
        self.assert_totals(self.report()["totals"], delivered=5, first_trip=3)

    def test_travel_time_is_the_average_of_delivered_orders(self):
        for minutes in [20, 30, 70]:
            self.finish(self.order(), "delivered", hour=13, travel=minutes)
        self.finish(self.order(), "failed", travel=600)
        self.assertEqual(self.report()["totals"]["travel_time"], timedelta(minutes=40))

    def test_the_same_number_of_days_before_is_compared(self):
        for days in [1, 3, 4]:
            day = DAY - timedelta(days=days)
            self.finish(self.order(day), "delivered", day=day)
        report = self.report(DAY - timedelta(days=1), DAY)
        first, last = DAY - timedelta(days=3), DAY - timedelta(days=2)
        self.assertEqual(report["earlier_dates"], (first, last))
        self.assert_totals(report["totals"], delivered=1)
        self.assert_totals(report["earlier"], delivered=1)

    def test_order_is_listed_under_its_last_reason(self):
        self.every_outcome()
        both = self.order()
        self.finish(both, "failed", hour=7)
        self.cargo_not_ready(both)
        no_failures = {"delivered": 0, "returned": 0, "cancelled": 0, "open": 0}
        self.assertEqual(
            self.report()["reasons"],
            [
                {"id": self.not_home.pk, "name": self.not_home.name, "orders": 3}
                | {"delivered": 1, "returned": 1, "cancelled": 0, "open": 1},
                {"id": self.not_ready.pk, "name": self.not_ready.name, "orders": 1}
                | no_failures
                | {"open": 1},
            ],
        )

    def test_order_belongs_to_the_last_courier(self):
        self.every_outcome()
        order = self.order()
        self.finish(order, "failed", hour=9, courier=self.other)
        self.finish(order, "delivered")
        assign_courier(self.supervisor, self.order().pk, self.other)
        self.order()
        empty = {"delivered": 0, "on_time": 0, "open": 0, "returned": 0, "cancelled": 0}
        self.assertEqual(
            self.report()["couriers"],
            [
                {"id": self.courier.pk, "name": "courier", "orders": 5}
                | {"delivered": 3, "on_time": 2, "open": 1, "returned": 1, "cancelled": 0},
                {"id": self.other.pk, "name": "other", "orders": 1} | empty | {"open": 1},
                {"id": None, "name": None, "orders": 2} | empty | {"open": 1, "cancelled": 1},
            ],
        )

    def test_right_to_the_report_and_to_all_orders_is_needed(self):
        dispatcher, admin = create_user("d", "dispatcher"), create_user("a", "admin")
        for user in [dispatcher, admin, self.courier, self.sender]:
            with self.subTest(user=user), self.assertRaises(PermissionDenied):
                delivery_report(user, DAY, DAY)
        capabilities = self.supervisor.role.capabilities
        capabilities.remove(capabilities.get(code="order.view_all"))
        with self.assertRaises(PermissionDenied):
            self.report()
        self.assertFalse(Order.objects.exists())


class PageTests(ReportTestCase):
    def setUp(self):
        self.client.force_login(self.supervisor)
        self.url = reverse("report")

    def page(self, first=DAY, last=DAY, **more):
        return self.client.get(self.url, {"first": first, "last": last} | more)

    def test_only_the_right_role_opens_the_page(self):
        for role in ["dispatcher", "admin", "courier", "client"]:
            self.client.force_login(create_user(f"other {role}", role))
            with self.subTest(role):
                self.assertNotContains(self.client.get(self.url), "Отчет", status_code=403)
                self.assertEqual(self.page(first="").status_code, 403)

    def test_last_seven_days_are_shown_first(self):
        with at(datetime(2027, 3, 10, 0, 30, tzinfo=ALMATY)):
            self.client.force_login(self.supervisor)
            context = self.client.get(self.url).context
        self.assertEqual((context["first"], context["last"]), (date(2027, 3, 4), DAY))

    def test_numbers_are_shown_with_the_whole(self):
        self.finish(self.order(), "delivered", travel=80)
        self.finish(self.order(), "delivered", travel=80)
        self.finish(self.order(), "delivered", hour=15, travel=80)
        self.finish(self.order(), "failed")
        cancel_order(self.supervisor, self.order().pk, create_reason("cancellation"))
        before = DAY - timedelta(days=1)
        self.finish(self.order(before), "delivered", day=before, hour=15)
        page = self.page()
        texts = [
            "75%",
            "3 из 4 закрытых, еще 1 в работе",
            "67%",
            "2 из 3 врученных",
            "было 0%, 0 из 1",
        ]
        for text in [*texts, "1 ч 20 мин", "было 1 ч 0 мин"]:
            self.assertContains(page, text)
        self.assertContains(page, self.not_home.name)
        self.assertContains(page, reverse("courier_reassign", args=[self.courier.pk]))

    def test_empty_period_has_no_shares(self):
        page = self.page()
        self.assertContains(page, "На эти дни заявок нет")
        self.assertNotContains(page, "%</b>")

    def test_wrong_period_is_explained(self):
        for first, last, text in [
            (DAY, DAY - timedelta(days=1), "Последний день раньше первого"),
            (DAY, DAY + timedelta(days=366), "Выберите не больше года"),
            ("0001-01-01", DAY, "Проверьте год"),
            ("' OR 1=1 --", DAY, "Введите правильную дату"),
            ("", DAY, "Обязательное поле"),
        ]:
            with self.subTest(first=first, last=last):
                page = self.page(first, last)
                self.assertContains(page, text)
                self.assertNotContains(page, "На эти дни заявок нет")
        self.assertEqual(self.page(DAY, DAY + timedelta(days=365)).context["totals"]["orders"], 0)

    def test_failed_orders_are_explained_by_their_outcome(self):
        self.every_outcome()
        page = self.page()
        self.assertContains(page, "Так было у 3 из 5 заявок")
        self.assertEqual([count for _, count in page.context["failed_outcomes"]], [1, 1, 1, 0])

    def test_nothing_closed_has_no_share(self):
        self.order()
        page = self.page()
        self.assertContains(page, "все заявки еще в работе")
        self.assertNotContains(page, "None")

    def test_number_of_queries_does_not_grow(self):
        self.every_outcome()
        with CaptureQueriesContext(connection) as few:
            self.page()
        for number in range(3):
            courier = create_user(f"extra {number}", "courier")
            self.finish(self.order(), "failed", courier=courier)
        with self.assertNumQueries(len(few)):
            self.page()

    def test_parts_of_the_bar_have_no_gaps(self):
        self.every_outcome()
        self.order()
        parts = self.page().context["outcomes"]
        self.assertEqual(sum(part["width"] for part in parts), 100)
        for part, following in pairwise(parts):
            self.assertEqual(part["start"] + part["width"], following["start"])

    def test_every_number_opens_as_many_orders(self):
        self.every_outcome()
        self.order()
        links = re.findall(r'<a href="(/report/orders/[^"]+)">(\d+)</a>', self.page().text)
        # all orders, five outcomes, one reason and one courier
        self.assertEqual(len(links), 8)
        for link, count in links:
            with self.subTest(link):
                page = self.client.get(unescape(link))
                self.assertEqual(page.context["page"].paginator.count, int(count))

    def test_couriers_are_split_into_pages(self):
        self.finish(self.order(), "delivered")
        self.finish(self.order(), "failed", courier=self.other)
        with mock.patch("delivery.views.report.PAGE_SIZE", 1):
            page = self.page(page=2)
        self.assertEqual([row["name"] for row in page.context["page"]], ["other"])
        self.assertContains(page, f"first={DAY}")


class ReportOrdersTests(ReportTestCase):
    def setUp(self):
        self.client.force_login(self.supervisor)

    def page(self, **filters):
        return self.client.get(reverse("report_orders"), {"first": DAY, "last": DAY} | filters)

    def numbers(self, **filters):
        return {order.number for order, _ in self.page(**filters).context["rows"]}

    def test_filters(self):
        orders = self.every_outcome()
        for days in [-1, 1]:
            self.order(DAY + timedelta(days=days))
        for filters, names in [
            ({}, OrderOutcome.values),
            ({"outcome": "late"}, ["late"]),
            ({"reason": self.not_home.pk}, ["on_time", "open", "returned"]),
            ({"courier": self.courier.pk}, ["on_time", "late", "open", "returned"]),
        ]:
            with self.subTest(filters):
                self.assertEqual(self.numbers(**filters), {orders[name].number for name in names})

    def test_empty_list_says_so_and_keeps_the_period(self):
        page = self.page(outcome="late")
        self.assertContains(page, "Таких заявок нет")
        self.assertContains(page, f"{reverse('report')}?first={DAY}&amp;last={DAY}")

    def test_attempts_are_shown_inside_the_order(self):
        order = self.order()
        self.finish(order, "failed", hour=9, courier=self.other)
        self.finish(order, "delivered")
        page = self.page()
        self.assertContains(page, "<li>", count=2)
        for text in ["other, 10.03.2027 09:00", "courier, 10.03.2027 12:00", self.not_home.name]:
            self.assertContains(page, text)

    def test_number_of_queries_does_not_grow(self):
        self.every_outcome()
        with CaptureQueriesContext(connection) as few:
            self.page()
        for _ in range(3):
            self.finish(self.order(), "failed", courier=self.other)
        with self.assertNumQueries(len(few)):
            self.page()

    def test_right_to_the_report_is_needed(self):
        for role in ["dispatcher", "admin", "courier", "client"]:
            user = create_user(f"other {role}", role)
            self.client.force_login(user)
            with self.subTest(role):
                self.assertEqual(self.page().status_code, 403)
                self.assertEqual(self.page(first="").status_code, 403)
                with self.assertRaises(PermissionDenied):
                    report_orders(user, DAY, DAY)

    def test_orders_the_user_cannot_see_are_not_listed(self):
        self.order()
        capabilities = self.supervisor.role.capabilities
        capabilities.remove(capabilities.get(code="order.view_all"))
        self.assertEqual(self.numbers(), set())

    def test_wrong_period_is_explained(self):
        page = self.client.get(reverse("report_orders"))
        self.assertContains(page, "Обязательное поле")
