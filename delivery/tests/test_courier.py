from datetime import timedelta
from io import BytesIO
from unittest import mock

from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import Http404
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from PIL.PngImagePlugin import PngInfo

from delivery.models import (
    AttemptStatusHistory,
    DeliveryAttempt,
    Order,
    OutboxEvent,
    ProofOfDelivery,
)
from delivery.services import photos
from delivery.services.orders import reissue_code
from delivery.services.tasks import return_cargo
from delivery.services.transitions import (
    Proof,
    TransitionError,
    assign_courier,
    cancel_order,
    change_attempt_status,
)
from delivery.tests.factories import create_order, create_reason, create_user


def picture(kind="JPEG", size=(40, 30), **options):
    result = BytesIO()
    Image.new("RGB", size, "teal").save(result, kind, **options)
    return SimpleUploadedFile("photo", result.getvalue())


def with_big_text():
    """A small PNG whose compressed comment unpacks into megabytes."""
    info = PngInfo()
    info.add_text("comment", "a" * 3_000_000, zip=True)
    return picture("PNG", pnginfo=info)


class CourierTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.dispatcher = create_user("dispatcher", "dispatcher")
        cls.courier = create_user("courier", "courier")
        cls.stranger = create_user("stranger", "courier")
        cls.sender = create_user("client", "client")
        cls.not_home = create_reason("delivery", counts=True)
        cls.not_ready = create_reason("pickup")
        cls.sick = create_reason("withdrawal")
        cls.order = create_order(
            cls.sender,
            confirmation_code="4821",
            comment="Домофон 7",
            recipient_phone="+77011112233",
        )
        cls.task = assign_courier(cls.dispatcher, cls.order.pk, cls.courier)

    def setUp(self):
        self.client.force_login(self.courier)

    def url(self, name="task"):
        return reverse(name, args=[self.task.pk])

    def reach(self, *statuses):
        for status in statuses:
            change_attempt_status(self.courier, self.task.pk, status)

    def reach_transit(self):
        self.reach("accepted", "picked_up", "in_transit")

    def deliver(self, **changes):
        data = {"code": "4821", "photo": picture()} | changes
        return self.client.post(self.url("task_deliver"), data, follow=True)

    def status(self):
        self.task.refresh_from_db()
        return self.task.status


class AccessTests(CourierTestCase):
    def test_another_courier_gets_404_on_every_page(self):
        self.reach_transit()
        self.client.force_login(self.stranger)
        for name in ["task", "task_move", "task_deliver", "task_fail", "task_return"]:
            for method in ["get"] if name == "task" else ["get", "post"]:
                with self.subTest(page=name, method=method):
                    response = getattr(self.client, method)(self.url(name))
                    self.assertEqual(response.status_code, 404)
        for tab in ["pickup", "deliver", "return", "closed"]:
            page = self.client.get(reverse("tasks"), {"tab": tab})
            self.assertNotContains(page, self.order.number)

    def test_other_roles_are_refused(self):
        for user in [self.dispatcher, self.sender, create_user("a", "admin")]:
            self.client.force_login(user)
            for url in [reverse("tasks"), self.url(), self.url("task_deliver")]:
                with self.subTest(user=user.username, url=url):
                    self.assertEqual(self.client.get(url).status_code, 403)

    def test_home_opens_the_work_of_the_role(self):
        self.assertRedirects(self.client.get("/", follow=True), "/tasks/?tab=pickup")
        self.client.force_login(self.dispatcher)
        self.assertRedirects(self.client.get("/"), reverse("orders"))

    def test_code_is_never_shown_to_the_courier(self):
        self.reach_transit()
        pages = ["/tasks/?tab=deliver", self.url(), self.url("task_deliver"), self.url("task_fail")]
        for url in pages:
            self.assertNotContains(self.client.get(url), "4821")
        self.assertNotContains(self.deliver(code="1111"), "4821")

    def test_courier_can_reach_the_dispatcher(self):
        self.reach_transit()
        pages = ["/tasks/?tab=deliver", self.url(), self.url("task_deliver"), self.url("task_fail")]
        for url in pages:
            with self.subTest(url), override_settings(SUPPORT_PHONE="+7 (700) 000-00-00"):
                page = self.client.get(url)
                self.assertContains(page, 'href="tel:+77000000000"')
                self.assertContains(page, 'href="https://wa.me/77000000000"')
            with self.subTest(url), override_settings(SUPPORT_PHONE=""):
                self.assertNotContains(self.client.get(url), "wa.me")

    def test_contacts_are_hidden_when_the_task_is_over(self):
        self.assertContains(self.client.get(self.url()), self.order.recipient_phone)
        assign_courier(self.dispatcher, self.order.pk, self.stranger, self.sick)
        page = self.client.get(self.url())
        for secret in [self.order.recipient_phone, self.order.recipient_name, "Домофон 7"]:
            self.assertNotContains(page, secret)

    def test_new_address_is_not_shown_after_the_task_is_over(self):
        self.reach("accepted")
        change_attempt_status(self.courier, self.task.pk, "failed", reason=self.not_ready)
        Order.objects.filter(pk=self.order.pk).update(delivery_address="Новый дом")
        page = self.client.get("/tasks/?tab=closed")
        self.assertContains(page, self.order.number)
        self.assertNotContains(page, "Новый дом")
        self.assertNotContains(self.client.get(self.url()), "Новый дом")


class ListTests(CourierTestCase):
    def shown(self, tab):
        page = self.client.get(reverse("tasks"), {"tab": tab}).context["page"]
        return [task.order_id for task in page]

    def assert_only_in(self, tab):
        for name in ["pickup", "deliver", "return", "closed"]:
            with self.subTest(status=self.status(), tab=name):
                self.assertEqual(self.shown(name), [self.order.pk] if name == tab else [])

    def assign(self, days):
        start = timezone.localtime().replace(hour=12) + timedelta(days=days)
        order = create_order(
            self.sender, window_start=start, window_end=start + timedelta(minutes=30)
        )
        return assign_courier(self.dispatcher, order.pk, self.courier)

    def tomorrow(self):
        day = timezone.localdate() + timedelta(days=1)
        return mock.patch("delivery.views.courier.timezone.localdate", return_value=day)

    def test_a_task_is_always_in_one_section(self):
        self.assert_only_in("pickup")
        for status, tab in [
            ("accepted", "pickup"),
            ("picked_up", "deliver"),
            ("in_transit", "deliver"),
        ]:
            self.reach(status)
            self.assert_only_in(tab)
        change_attempt_status(self.courier, self.task.pk, "failed", reason=self.not_home)
        self.assert_only_in("return")
        self.client.post(self.url("task_return"))
        self.assert_only_in("closed")

    def test_pickup_shows_older_tasks_first_and_later_days_last(self):
        Order.objects.filter(pk=self.order.pk).update(window_end=timezone.now() + timedelta(days=3))
        future = self.assign(days=1)
        late = self.assign(days=-1)
        response = self.client.get(reverse("tasks"), {"tab": "pickup"})
        shown = [(task.order_id, task.is_overdue) for task in response.context["page"]]
        expected = [(late.order_id, True), (self.order.pk, False), (future.order_id, False)]
        self.assertEqual(shown, expected)
        self.assertEqual([task.is_later for task in response.context["page"]], [False, False, True])
        self.assertContains(response, "На следующие дни", count=1)
        self.assertEqual(self.client.get(reverse("task", args=[future.pk])).status_code, 200)

    def test_what_is_carried_now_goes_first(self):
        self.reach("accepted", "picked_up")
        other = self.assign(days=0)
        for status in ["accepted", "picked_up", "in_transit"]:
            change_attempt_status(self.courier, other.pk, status)
        self.assertEqual(self.shown("deliver"), [other.order_id, self.order.pk])

    def test_closed_tasks_are_kept_until_tomorrow(self):
        self.reach("accepted")
        change_attempt_status(self.courier, self.task.pk, "failed", reason=self.not_ready)
        self.assert_only_in("closed")
        with self.tomorrow():
            self.assertEqual(self.shown("closed"), [])

    def test_first_open_section_with_work(self):
        self.assertRedirects(self.client.get(reverse("tasks")), "/tasks/?tab=pickup")
        self.reach("accepted", "picked_up")
        self.assertRedirects(self.client.get(reverse("tasks")), "/tasks/?tab=deliver")
        self.assertRedirects(self.client.get("/tasks/?tab=x"), "/tasks/?tab=deliver")


class ReturnTests(CourierTestCase):
    def shown(self, tab="return"):
        return list(self.client.get(reverse("tasks"), {"tab": tab}).context["page"])

    def fail(self):
        self.reach_transit()
        change_attempt_status(self.courier, self.task.pk, "failed", reason=self.not_home)

    def events(self):
        return OutboxEvent.objects.filter(event_type="attempt.cargo_returned")

    def test_cargo_stays_in_the_section_until_it_is_returned(self):
        self.fail()
        day = timezone.localdate() + timedelta(days=3)
        with mock.patch("delivery.views.courier.timezone.localdate", return_value=day):
            self.assertEqual(self.shown(), [self.task])

    def test_cargo_returned_later_is_closed_on_that_day(self):
        self.fail()
        later = timezone.now() + timedelta(days=3)
        DeliveryAttempt.objects.filter(pk=self.task.pk).update(cargo_returned_at=later)
        day = timezone.localdate(later)
        with mock.patch("delivery.views.courier.timezone.localdate", return_value=day):
            self.assertEqual(self.shown("closed"), [self.task])

    def test_return_is_saved_once(self):
        self.fail()
        page = self.client.post(self.url("task_return"), follow=True)
        self.assertContains(page, "Груз сдан")
        self.task.refresh_from_db()
        first = self.task.cargo_returned_at
        page = self.client.post(self.url("task_return"), follow=True)
        self.assertNotContains(page, "груза у вас нет")
        self.task.refresh_from_db()
        self.assertEqual(self.task.cargo_returned_at, first)
        payload = {"order": self.order.number, "attempt": 1}
        self.assertEqual([event.payload for event in self.events()], [payload])

    def test_cancelled_order_leaves_the_cargo_to_return(self):
        self.reach("accepted", "picked_up")
        cancel_order(self.dispatcher, self.order.pk, create_reason("cancellation"))
        self.assertEqual(self.shown(), [self.task])
        self.assertContains(self.client.get(self.url()), "Верните груз")

    def test_next_courier_takes_the_cargo_over(self):
        self.reach("accepted", "picked_up")
        second = assign_courier(self.dispatcher, self.order.pk, self.stranger, self.sick)
        change_attempt_status(self.stranger, second.pk, "accepted")
        self.assertEqual(self.shown(), [self.task])
        change_attempt_status(self.stranger, second.pk, "picked_up")
        self.assertEqual(self.shown(), [])
        self.client.post(self.url("task_return"))
        self.assertEqual(self.events().count(), 0)

    def test_service_checks_the_rights_itself(self):
        self.fail()
        with self.assertRaises(Http404):
            return_cargo(self.stranger, self.task.pk)
        with self.assertRaises(PermissionDenied):
            return_cargo(self.dispatcher, self.task.pk)

    def test_nothing_to_return(self):
        self.client.post(self.url("task_return"))
        self.reach_transit()
        self.client.post(self.url("task_return"))
        self.assertEqual((self.status(), self.events().count()), ("in_transit", 0))
        self.client.get(self.url("task_return"))
        self.assertIsNone(self.task.cargo_returned_at)

    def test_reading_does_not_return(self):
        self.fail()
        self.assertRedirects(self.client.get(self.url("task_return")), self.url())
        self.assertEqual(self.events().count(), 0)

    def test_dispatcher_sees_where_the_cargo_is(self):
        self.fail()
        self.client.force_login(self.dispatcher)
        url = reverse("order", args=[self.order.pk])
        self.assertContains(self.client.get(url), "Груз у курьера, еще не сдан")
        self.assertContains(self.client.get(url), "Груз еще не сдан, он у курьера")
        return_cargo(self.courier, self.task.pk)
        self.assertContains(self.client.get(url), "Груз сдан")
        self.assertNotContains(self.client.get(url), "Груз еще не сдан")


class MoveTests(CourierTestCase):
    def test_one_button_for_every_allowed_move(self):
        buttons = {
            "assigned": ["Принять задание"],
            "accepted": ["Груз у меня", "Груз не готов"],
            "picked_up": ["Выезжаю к получателю"],
            "in_transit": ["Вручить", "Не удалось вручить"],
        }
        every = {label for labels in buttons.values() for label in labels}
        for status, labels in buttons.items():
            if status != "assigned":
                self.client.post(self.url("task_move"), {"status": status})
            self.assertEqual(self.status(), status)
            bar = self.client.get(self.url()).content.decode().split('class="bar"')[1]
            found = {label for label in every if f"{label}</" in bar}
            self.assertEqual(found, set(labels))

    def test_repeated_tap_writes_nothing(self):
        for _ in range(2):
            self.client.post(self.url("task_move"), {"status": "accepted"})
        history = AttemptStatusHistory.objects.filter(attempt=self.task, to_status="accepted")
        self.assertEqual(history.count(), 1)

    def test_a_tap_cannot_skip_a_step_or_the_forms(self):
        self.client.post(self.url("task_move"), {"status": "in_transit"})
        self.assertEqual(self.status(), "assigned")
        self.reach_transit()
        for status in ["delivered", "failed", "withdrawn", "x", ""]:
            self.client.post(self.url("task_move"), {"status": status})
            self.assertEqual(self.status(), "in_transit")

    def test_reading_changes_nothing(self):
        self.assertRedirects(self.client.get(self.url("task_move")), self.url())
        self.assertRedirects(self.client.get(self.url("task_deliver")), self.url())
        self.assertRedirects(self.client.get(self.url("task_fail")), self.url())
        self.assertEqual(self.status(), "assigned")

    def test_failure_offers_only_suitable_reasons(self):
        self.reach("accepted")
        page = self.client.get(self.url("task_fail"))
        self.assertEqual(list(page.context["form"].fields["reason"].queryset), [self.not_ready])
        self.client.post(self.url("task_fail"), {"reason": self.not_home.pk})
        self.assertEqual(self.status(), "accepted")
        page = self.client.post(self.url("task_fail"), {"reason": self.not_ready.pk}, follow=True)
        self.assertEqual(self.status(), "failed")
        self.assertNotContains(page, "Верните груз")

    def test_failure_on_the_way_tells_to_return_the_cargo(self):
        self.reach_transit()
        page = self.client.post(self.url("task_fail"), {"reason": self.not_home.pk}, follow=True)
        self.assertContains(page, "Верните груз")


class LateFormTests(CourierTestCase):
    def test_form_sent_after_a_withdrawal(self):
        self.reach_transit()
        assign_courier(self.dispatcher, self.order.pk, self.stranger, self.sick)
        for page in [
            self.deliver(),
            self.deliver(code=""),
            self.client.post(self.url("task_fail"), {"reason": self.not_home.pk}, follow=True),
        ]:
            self.assertContains(page, "Задание уже изменилось")
            self.assertNotContains(page, self.order.recipient_name)
        self.assertEqual(self.status(), "withdrawn")

    def test_repeated_form_is_not_an_error(self):
        self.reach_transit()
        for _ in range(2):
            self.assertNotContains(self.deliver(), "Задание уже изменилось")
        self.assertEqual(ProofOfDelivery.objects.count(), 1)


class DeliveryTests(CourierTestCase):
    def setUp(self):
        super().setUp()
        self.reach_transit()

    def test_delivery(self):
        page = self.deliver(latitude="43.238949", longitude="76.889709")
        self.assertContains(page, "Груз вручен")
        self.order.refresh_from_db()
        proof = ProofOfDelivery.objects.get(attempt=self.task)
        self.assertEqual((self.status(), self.order.status), ("delivered", "delivered"))
        self.assertEqual((str(proof.latitude), str(proof.longitude)), ("43.238949", "76.889709"))
        self.deliver()
        self.assertEqual(ProofOfDelivery.objects.count(), 1)

    def test_delivery_without_the_code(self):
        Order.objects.filter(pk=self.order.pk).update(code_required=False)
        self.assertNotContains(self.client.get(self.url("task_deliver")), 'name="code"')
        self.deliver(code="", photo="")
        self.assertEqual(self.status(), "in_transit")
        self.assertContains(self.deliver(code=""), "Груз вручен")

    def test_permission_works_for_a_form_that_is_already_open(self):
        Order.objects.filter(pk=self.order.pk).update(code_required=False, code_failures=5)
        self.assertContains(self.deliver(code="1111"), "Груз вручен")

    def test_code_asked_for_again_while_the_form_is_being_sent(self):
        Order.objects.filter(pk=self.order.pk).update(code_required=False)

        def ask_again(*args, **kwargs):
            reissue_code(self.dispatcher, self.order.pk)
            return change_attempt_status(*args, **kwargs)

        with mock.patch("delivery.views.courier.change_attempt_status", ask_again):
            page = self.deliver(code="")
        self.assertContains(page, "Теперь нужен код")
        # the version differs from the fresh page, so live.js brings the code field
        self.assertContains(page, 'data-version="photo-False"')
        fresh = self.client.get(self.url("task_deliver"))
        self.assertContains(fresh, 'data-version="code-False"')

    def test_empty_code_is_refused_but_not_counted(self):
        self.assertContains(self.deliver(code=""), "Обязательное поле")
        with self.assertRaisesMessage(TransitionError, "Теперь нужен код"):
            change_attempt_status(
                self.courier, self.task.pk, "delivered", proof=Proof("", b"photo")
            )
        self.order.refresh_from_db()
        self.assertEqual((self.status(), self.order.code_failures), ("in_transit", 0))

    def test_bad_or_missing_place_does_not_stop_the_delivery(self):
        self.deliver(latitude="999", longitude="76.889709")
        self.assertEqual(self.status(), "delivered")
        self.assertIsNone(ProofOfDelivery.objects.get().longitude)

    def test_wrong_code_is_counted_and_then_locked(self):
        for _ in range(5):
            self.assertContains(self.deliver(code="1111"), "Неверный код")
        self.assertContains(self.deliver(), "Код заблокирован")
        self.order.refresh_from_db()
        self.assertEqual((self.status(), self.order.code_failures), ("in_transit", 5))

    def test_incomplete_form_does_not_spend_an_attempt(self):
        for data in [{"code": "12"}, {"code": "1111", "photo": ""}]:
            self.assertEqual(self.deliver(**data).status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual((self.status(), self.order.code_failures), ("in_transit", 0))

    def test_photo_is_drawn_anew_without_hidden_data(self):
        exif = Image.Exif()
        exif[0x010E] = "secret place"
        exif[0x0112] = 6
        self.deliver(photo=picture(size=(3200, 2400), exif=exif))
        saved = bytes(ProofOfDelivery.objects.get().photo)
        self.assertNotIn(b"secret place", saved)
        with Image.open(BytesIO(saved)) as image:
            self.assertEqual((image.format, len(image.getexif())), ("JPEG", 0))
            # turned upright and made smaller
            self.assertEqual(image.size, (1200, 1600))

    def test_damaged_hidden_data_does_not_stop_the_delivery(self):
        exif = Image.Exif()
        exif[0x0112] = 6
        exif[0x011A] = 72.0
        file = picture(size=(40, 30), exif=exif).read()
        # the resolution is declared as text, Pillow reads it but cannot write it back
        tag = b"\x01\x1a\x00\x05"
        self.assertIn(tag, file)
        self.deliver(photo=SimpleUploadedFile("photo", file.replace(tag, b"\x01\x1a\x00\x02")))
        with Image.open(BytesIO(bytes(ProofOfDelivery.objects.get().photo))) as image:
            self.assertEqual(image.size, (30, 40))

    def test_other_formats_become_jpeg(self):
        self.deliver(photo=picture("PNG"))
        self.assertTrue(bytes(ProofOfDelivery.objects.get().photo).startswith(b"\xff\xd8"))

    def test_bad_files_are_refused(self):
        whole = picture(size=(400, 300)).read()
        cases = {
            "text": SimpleUploadedFile("photo.jpg", b"<script>alert(1)</script>"),
            "gif": picture("GIF"),
            "big text": with_big_text(),
            "cut": SimpleUploadedFile("photo.jpg", whole[: len(whole) // 2]),
        }
        for name, file in cases.items():
            with self.subTest(name):
                self.assertContains(self.deliver(photo=file), "Файл не похож на фото")
        with mock.patch.object(photos, "MAX_BYTES", 100):
            self.assertContains(self.deliver(), "Фото больше 5 МБ")
        with mock.patch.object(photos, "MAX_PIXELS", 100):
            self.assertContains(self.deliver(), "Слишком большой снимок")
        self.assertEqual(self.status(), "in_transit")
