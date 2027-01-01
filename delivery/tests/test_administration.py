import threading

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from delivery.models import Capability, FailureReason, Role, User
from delivery.services import administration
from delivery.services.transitions import assign_courier, cancel_order, change_attempt_status
from delivery.tests.factories import create_order, create_reason, create_user

PASSWORD = "long enough 48"


class AdministrationTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = create_user("admin", "admin")
        cls.dispatcher = create_user("dispatcher", "dispatcher")
        cls.courier = create_user("courier", "courier")
        cls.sender = create_user("client", "client")
        cls.reason = create_reason("delivery", counts=True)

    def setUp(self):
        self.client.force_login(self.admin)

    def give_task(self):
        return assign_courier(self.dispatcher, create_order(self.sender).pk, self.courier)

    def role(self, code):
        return Role.objects.get(code=code)

    def capabilities(self, *codes):
        found = Capability.objects.filter(code__in=codes)
        self.assertEqual(len(found), len(codes))
        return [capability.pk for capability in found]


class AccessTests(AdministrationTestCase):
    def pages(self):
        return [
            ("user.manage", reverse("users")),
            ("user.manage", reverse("user_create")),
            ("user.manage", reverse("user_edit", args=[self.courier.pk])),
            ("role.manage", reverse("roles")),
            ("role.manage", reverse("role_edit", args=[self.courier.role_id])),
            ("reason.manage", reverse("reasons")),
            ("reason.manage", reverse("reason_create")),
            ("reason.manage", reverse("reason_edit", args=[self.reason.pk])),
        ]

    def test_home_opens_users(self):
        self.assertRedirects(self.client.get("/"), reverse("users"))

    def test_other_roles_cannot_open_the_pages(self):
        lists = [reverse("users"), reverse("roles"), reverse("reasons")]
        for user in [self.dispatcher, self.courier, self.sender, create_user("s", "supervisor")]:
            self.client.force_login(user)
            for _, url in self.pages():
                with self.subTest(user=user.username, url=url):
                    self.assertEqual(self.client.get(url).status_code, 403)
                    if url not in lists:
                        self.assertEqual(self.client.post(url).status_code, 403)

    def test_each_page_needs_its_own_capability(self):
        for code, url in self.pages():
            with self.subTest(url):
                self.assertEqual(self.client.get(url).status_code, 200)
                capability = Capability.objects.get(code=code)
                self.admin.role.capabilities.remove(capability)
                self.assertEqual(self.client.get(url).status_code, 403)
                self.admin.role.capabilities.add(capability)

    def test_services_check_the_right_too(self):
        role = self.courier.role
        calls = [
            lambda: administration.create_user(self.courier, "new", "Новый", role, PASSWORD),
            lambda: administration.edit_user(self.courier, self.sender.pk, "Имя", role, True),
            lambda: administration.set_capabilities(self.courier, role.pk, []),
            lambda: administration.create_reason(self.courier, "Новая", "pickup", False),
            lambda: administration.edit_reason(self.courier, self.reason.pk, "Имя", False),
        ]
        for number, call in enumerate(calls):
            with self.subTest(number), self.assertRaises(PermissionDenied):
                call()


class UserTests(AdministrationTestCase):
    def edit(self, user, **changes):
        data = {"name": user.name, "role": user.role_id, "is_active": "on", "password": ""}
        response = self.client.post(reverse("user_edit", args=[user.pk]), data | changes)
        user.refresh_from_db()
        return response

    def create(self, **changes):
        data = {"username": "new.user", "name": "Новый", "role": self.courier.role_id}
        return self.client.post(reverse("user_create"), data | {"password": PASSWORD} | changes)

    def test_new_user_can_log_in(self):
        self.assertRedirects(self.create(), reverse("users"))
        self.assertTrue(Client().login(username="new.user", password=PASSWORD))
        self.assertNotEqual(User.objects.get(username="new.user").password, PASSWORD)

    def test_bad_values_are_refused(self):
        cases = {"username": ["courier", "Имя", "a b"], "role": [""], "name": [""]}
        cases["password"] = ["", "short1", "password", "8492047561", "new.user1"]
        for field, values in cases.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    form = self.create(**{field: value}).context["form"]
                    self.assertEqual(list(form.errors), [field])
        self.assertFalse(User.objects.filter(username="new.user").exists())

    def test_empty_password_keeps_the_old_one(self):
        self.edit(self.courier, name="Другое имя")
        self.assertEqual(self.courier.name, "Другое имя")
        self.assertTrue(self.courier.check_password("secret"))

    def test_new_password_ends_the_sessions_of_the_user(self):
        other = Client()
        other.force_login(self.courier)
        self.edit(self.courier, password=PASSWORD)
        self.assertTrue(self.courier.check_password(PASSWORD))
        self.assertEqual(other.get(reverse("tasks")).status_code, 302)

    def test_own_new_password_keeps_this_session(self):
        self.edit(self.admin, password=PASSWORD)
        self.assertEqual(self.client.get(reverse("users")).status_code, 200)

    def test_weak_new_password_is_refused(self):
        self.edit(self.courier, password="courier1")
        self.assertTrue(self.courier.check_password("secret"))

    def test_disabled_user_loses_access_and_tasks_are_mentioned(self):
        self.give_task()
        other = Client()
        other.force_login(self.courier)
        self.edit(self.courier, is_active="")
        self.assertFalse(self.courier.is_active)
        self.assertEqual(other.get(reverse("tasks")).status_code, 302)
        self.assertContains(self.client.get(reverse("users")), "Остались задания: 1")

    def test_administrator_cannot_lock_themselves_out(self):
        self.assertContains(self.edit(self.admin, is_active=""), "Себя отключить нельзя")
        self.assertTrue(self.admin.is_active)
        response = self.edit(self.admin, role=self.courier.role_id)
        self.assertContains(response, "Свою роль менять нельзя")
        self.assertEqual(self.admin.role, self.role("admin"))

    def test_administrator_disabled_a_moment_ago_changes_nothing(self):
        User.objects.filter(pk=self.admin.pk).update(is_active=False)
        with self.assertRaises(PermissionDenied):
            administration.edit_user(self.admin, self.courier.pk, "Имя", self.courier.role, False)

    def test_managing_users_is_not_enough_to_become_an_administrator(self):
        self.dispatcher.role.capabilities.add(Capability.objects.get(code="user.manage"))
        self.client.force_login(self.dispatcher)
        admin_role = self.admin.role_id
        text = "Администраторов меняет только тот"
        self.assertContains(self.create(role=admin_role), text)
        self.assertFalse(User.objects.filter(username="new.user").exists())
        self.assertContains(self.edit(self.courier, role=admin_role), text)
        self.assertEqual(self.courier.role, self.role("courier"))
        self.assertContains(self.edit(self.admin, password=PASSWORD), text)
        self.assertTrue(self.admin.check_password("secret"))
        self.assertContains(self.edit(self.admin, role=self.courier.role_id), text)
        self.assertEqual(self.admin.role_id, admin_role)
        self.assertRedirects(self.create(), reverse("users"))
        self.assertRedirects(self.edit(self.courier, name="Другое имя"), reverse("users"))

    def test_role_of_a_courier_with_tasks_cannot_be_changed(self):
        self.give_task()
        response = self.edit(self.courier, role=self.sender.role_id)
        self.assertContains(response, "сначала их надо передать")
        self.assertEqual(self.courier.role, self.role("courier"))

    def test_role_can_be_changed(self):
        self.edit(self.courier, role=self.sender.role_id)
        self.assertEqual(self.courier.role, self.role("client"))

    def test_unknown_user_is_404(self):
        self.assertEqual(self.client.get(reverse("user_edit", args=[0])).status_code, 404)


class RoleTests(AdministrationTestCase):
    def save(self, role, *codes):
        url = reverse("role_edit", args=[role.pk])
        return self.client.post(url, {"capabilities": self.capabilities(*codes)})

    def test_change_works_at_once(self):
        other = Client()
        other.force_login(self.dispatcher)
        self.assertEqual(other.get(reverse("report")).status_code, 403)
        self.save(self.dispatcher.role, "order.view_all", "report.view")
        self.assertEqual(other.get(reverse("report")).status_code, 200)
        self.assertEqual(other.get(reverse("order_create")).status_code, 403)

    def test_message_names_what_was_added_and_removed(self):
        self.save(self.courier.role, "report.view")
        page = self.client.get(reverse("roles"))
        self.assertContains(page, "Добавлено: Смотреть отчет. Убрано: Выполнять доставку")

    def test_role_that_lost_the_right_a_moment_ago_changes_nothing(self):
        # the old role is already loaded, as it is in a request
        self.assertEqual(self.admin.role.code, "admin")
        other = Role.objects.create(code="second", name="Второй")
        User.objects.filter(pk=self.admin.pk).update(role=other)
        with self.assertRaises(PermissionDenied):
            administration.set_capabilities(self.admin, self.courier.role_id, [])

    def test_own_role_keeps_users_and_rights(self):
        for left in [["user.manage"], ["role.manage"], []]:
            with self.subTest(left):
                response = self.save(self.admin.role, *left)
                self.assertContains(response, "У своей роли нельзя забрать")
        self.assertEqual(self.admin.role.capabilities.count(), 4)
        self.assertRedirects(
            self.save(self.admin.role, "user.manage", "role.manage"), reverse("roles")
        )

    def test_delivery_cannot_be_taken_while_there_are_tasks(self):
        self.give_task()
        self.assertContains(self.save(self.courier.role), "доставку забрать нельзя")
        self.assertEqual(self.courier.role.capabilities.count(), 1)


class ReasonTests(AdministrationTestCase):
    def test_create(self):
        data = {"name": "Домофон не работает", "applies_to": "delivery"}
        data["counts_toward_limit"] = "on"
        self.assertRedirects(self.client.post(reverse("reason_create"), data), reverse("reasons"))
        reason = FailureReason.objects.get(name="Домофон не работает")
        self.assertEqual((reason.applies_to, reason.counts_toward_limit), ("delivery", True))

    def test_only_delivery_reasons_count(self):
        data = {"name": "Новая", "applies_to": "pickup", "counts_toward_limit": "on"}
        response = self.client.post(reverse("reason_create"), data)
        self.assertContains(response, "В лимит идут только причины вручения")
        other = create_reason("cancellation")
        url = reverse("reason_edit", args=[other.pk])
        response = self.client.post(url, {"name": "Имя", "counts_toward_limit": "on"})
        self.assertContains(response, "В лимит идут только причины вручения")

    def test_edit_does_not_change_the_scope(self):
        data = {"name": "Другое имя", "applies_to": "pickup"}
        self.client.post(reverse("reason_edit", args=[self.reason.pk]), data)
        self.reason.refresh_from_db()
        self.assertEqual(self.reason.name, "Другое имя")
        self.assertEqual(self.reason.applies_to, "delivery")
        self.assertFalse(self.reason.counts_toward_limit)

    def check_cannot_be_changed(self, reason):
        url = reverse("reason_edit", args=[reason.pk])
        self.assertNotContains(self.client.get(reverse("reasons")), url)
        response = self.client.post(url, {"name": "Другое имя"})
        self.assertContains(response, "Причину уже выбирали")
        before = (reason.name, reason.counts_toward_limit)
        reason.refresh_from_db()
        self.assertEqual((reason.name, reason.counts_toward_limit), before)

    def test_reason_of_an_attempt_cannot_be_changed(self):
        attempt = self.give_task()
        for status in ["accepted", "picked_up", "in_transit"]:
            change_attempt_status(self.courier, attempt.pk, status)
        change_attempt_status(self.courier, attempt.pk, "failed", reason=self.reason)
        self.check_cannot_be_changed(self.reason)

    def test_reason_of_an_order_cannot_be_changed(self):
        reason = create_reason("cancellation")
        cancel_order(self.dispatcher, create_order(self.sender).pk, reason)
        self.check_cannot_be_changed(reason)

    def test_unused_reason_is_open_for_changes(self):
        url = reverse("reason_edit", args=[self.reason.pk])
        self.assertContains(self.client.get(reverse("reasons")), url)

    def test_same_name_is_refused(self):
        FailureReason.objects.create(name="Груз не готов", applies_to="pickup")
        for name in ["Груз не готов", "груз НЕ готов", " Груз не готов "]:
            with self.subTest(name):
                data = {"name": name, "applies_to": "pickup"}
                response = self.client.post(reverse("reason_create"), data)
                self.assertContains(response, "Такая причина уже есть")

    def test_database_refuses_the_same_name(self):
        FailureReason.objects.create(name="Груз не готов", applies_to="pickup")
        with self.assertRaisesRegex(IntegrityError, "reason_name_unique"):
            FailureReason.objects.create(name="груз не готов", applies_to="pickup")


class SimultaneousChangesTests(TransactionTestCase):
    """Two administrators must not take the access from each other at the same moment."""

    serialized_rollback = True

    def setUp(self):
        self.first = create_user("first", "admin")
        second_role = Role.objects.create(code="second", name="Второй администратор")
        second_role.capabilities.set(self.first.role.capabilities.all())
        self.second = create_user("second", "second")

    def check(self, first_change, second_change):
        refused = []

        def run():
            try:
                second_change()
            except PermissionDenied:
                refused.append(True)
            finally:
                connection.close()

        thread = threading.Thread(target=run)
        with transaction.atomic():
            first_change()
            thread.start()
            thread.join(0.5)
            self.assertTrue(thread.is_alive(), "the second change did not wait")
        thread.join(10)
        self.assertEqual(refused, [True])

    def disable(self, actor, user):
        return lambda: administration.edit_user(actor, user.pk, user.name, user.role, False)

    def strip(self, actor, user):
        return lambda: administration.set_capabilities(actor, user.role_id, [])

    def test_disable_each_other(self):
        self.check(self.disable(self.first, self.second), self.disable(self.second, self.first))

    def test_take_rights_from_each_other(self):
        self.check(self.strip(self.first, self.second), self.strip(self.second, self.first))

    def test_rights_against_disabling(self):
        self.check(self.strip(self.first, self.second), self.disable(self.second, self.first))
