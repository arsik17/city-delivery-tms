import os
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from delivery.models import AttemptStatus, FailureReason, Order, ReasonScope, Role, User
from delivery.services.orders import create_order
from delivery.services.tasks import return_cargo
from delivery.services.transitions import (
    Proof,
    assign_courier,
    cancel_order,
    change_attempt_status,
)

PHOTO = Path(__file__).with_name("seed_photo.jpg")

USERS = {
    "dispatcher": ("dispatcher", "Дина Диспетчер"),
    "supervisor": ("supervisor", "Семен Супервайзер"),
    "admin": ("admin", "Алия Администратор"),
    "courier1": ("courier", "Камиль Курьеров"),
    "courier2": ("courier", "Кира Курьерова"),
    "client1": ("client", "Магазин Ромашка"),
    "client2": ("client", "Магазин Василек"),
}

REASONS = {
    "not_ready": ("Груз не готов", ReasonScope.PICKUP, False),
    "not_home": ("Получателя нет на месте", ReasonScope.DELIVERY, True),
    "no_answer": ("Получатель не отвечает на звонок", ReasonScope.DELIVERY, True),
    "refused": ("Получатель отказался от груза", ReasonScope.DELIVERY, True),
    "wrong_address": ("Адрес неверный или не найден", ReasonScope.DELIVERY, True),
    "postponed": ("Получатель попросил перенести", ReasonScope.DELIVERY, False),
    "sick": ("Курьер заболел", ReasonScope.WITHDRAWAL, False),
    "other_courier": ("Передано другому курьеру", ReasonScope.WITHDRAWAL, False),
    "by_customer": ("Отменено заказчиком", ReasonScope.CANCELLATION, False),
    "mistake": ("Создана по ошибке", ReasonScope.CANCELLATION, False),
    "no_code": ("Получатель не может назвать код", ReasonScope.CODE_WAIVER, False),
    "other_person": ("Груз принимает другой человек", ReasonScope.CODE_WAIVER, False),
}

ON_THE_WAY = [AttemptStatus.ACCEPTED, AttemptStatus.PICKED_UP, AttemptStatus.IN_TRANSIT]


class Command(BaseCommand):
    help = "Заполняет базу демонстрационными данными"

    def handle(self, **options):
        password = os.environ.get("SEED_PASSWORD")
        if not password:
            raise CommandError("Задайте SEED_PASSWORD в .env, см. README.md")
        if Order.objects.exists():
            self.stdout.write("В базе уже есть заявки, ничего не меняю")
            return
        self.create_users(password)
        self.create_reasons()
        self.create_orders()
        self.stdout.write(
            f"Готово: пользователи {', '.join(USERS)}, заявок {Order.objects.count()}"
        )

    def create_users(self, password):
        for username, (role, name) in USERS.items():
            if not User.objects.filter(username=username).exists():
                User.objects.create_user(
                    username, password, name=name, role=Role.objects.get(code=role)
                )
        self.users = {user.username: user for user in User.objects.filter(username__in=USERS)}

    def create_reasons(self):
        self.reasons = {}
        for key, (name, scope, counts) in REASONS.items():
            self.reasons[key], _ = FailureReason.objects.get_or_create(
                name=name, defaults={"applies_to": scope, "counts_toward_limit": counts}
            )

    def create_orders(self):
        self.order("client1", "Айгерим Примерова", "ул. Примерная, 1", days=0)
        self.order("client2", "Болат Примеров", "ул. Примерная, 2", days=1, code_required=False)

        self.assign(self.order("client1", "Вера Примерова", "ул. Тестовая, 3"))

        accepted = self.assign(self.order("client2", "Глеб Примеров", "ул. Тестовая, 4"))
        self.move(accepted, AttemptStatus.ACCEPTED)

        self.start(self.order("client1", "Дана Примерова", "ул. Тестовая, 5"))

        delivered = self.order("client1", "Ерлан Примеров", "ул. Учебная, 6")
        self.move(
            self.start(delivered),
            AttemptStatus.DELIVERED,
            proof=Proof(
                code=delivered.confirmation_code,
                photo=PHOTO.read_bytes(),
                latitude="43.238900",
                longitude="76.889700",
            ),
        )

        # overdue: the window was yesterday, the courier is still on the way
        self.start(self.order("client2", "Жанна Примерова", "ул. Учебная, 7", days=-1))

        # waits for the dispatcher to correct the address
        self.fail(self.order("client1", "Захар Примеров", "ул. Несуществующая, 0"), "wrong_address")

        returned = self.order("client2", "Ирина Примерова", "ул. Учебная, 9")
        for _ in range(settings.FAILED_ATTEMPTS_LIMIT):
            attempt = self.fail(returned, "not_home")
            return_cargo(attempt.courier, attempt.pk)

        reassigned = self.order("client1", "Карим Примеров", "ул. Учебная, 10")
        self.start(reassigned)
        self.assign(reassigned, "courier2", "sick")

        cancelled = self.order("client2", "Лейла Примерова", "ул. Учебная, 11")
        self.start(cancelled)
        cancel_order(self.users["dispatcher"], cancelled.pk, self.reasons["by_customer"])

    def order(self, sender, recipient, address, days=0, code_required=True):
        today = timezone.localtime().replace(hour=10, minute=0, second=0, microsecond=0)
        start = today + timedelta(days=days)
        return create_order(
            self.users["dispatcher"],
            self.users[sender],
            recipient_name=recipient,
            recipient_phone="+7 700 000 00 00",
            pickup_address="Городской склад, ул. Складская, 1",
            delivery_address=address,
            window_start=start,
            window_end=start + timedelta(hours=12),
            weight_kg=2,
            length_cm=30,
            width_cm=20,
            height_cm=15,
            code_required=code_required,
        )

    def assign(self, order, courier="courier1", reason=None):
        return assign_courier(
            self.users["dispatcher"],
            order.pk,
            self.users[courier],
            self.reasons[reason] if reason else None,
        )

    def move(self, attempt, status, **details):
        return change_attempt_status(attempt.courier, attempt.pk, status, **details)

    def start(self, order):
        attempt = self.assign(order)
        for status in ON_THE_WAY:
            self.move(attempt, status)
        return attempt

    def fail(self, order, reason):
        return self.move(self.start(order), AttemptStatus.FAILED, reason=self.reasons[reason])
