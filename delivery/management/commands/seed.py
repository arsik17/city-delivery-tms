import os
from contextlib import contextmanager
from datetime import timedelta
from itertools import cycle
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from delivery.models import (
    AttemptStatus,
    FailureReason,
    Order,
    OrderStatus,
    ReasonScope,
    Role,
    User,
)
from delivery.services.orders import create_order, edit_order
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
    "courier3": ("courier", "Марат Курьеров"),
    "courier4": ("courier", "Асель Курьерова"),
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

# The past weeks repeat these lists. Their lengths have no common divisor, so days differ.
PAST_DAYS = 28
ORDERS_A_DAY = 4
PAST_COURIERS = ["courier1", "courier2", "courier3", "courier4", "courier2"]
PAST_FAILURES = [
    [],
    [],
    ["not_home"],
    [],
    [],
    [],
    ["no_answer"],
    [],
    [],
    ["not_home", "wrong_address"],
    [],
    [],
    ["not_ready"],
    [],
    [],
    ["not_home", "no_answer", "refused"],
    [],
]
# minutes from the beginning of the window, which is four hours long, to the delivery
PAST_ARRIVALS = [40, 95, 150, 70, 205, 120, 265, 180, 55, 130, 230]
PAST_TRAVEL = [35, 50, 70, 95, 40, 120, 55]

ON_THE_WAY = [AttemptStatus.ACCEPTED, AttemptStatus.PICKED_UP, AttemptStatus.IN_TRANSIT]


@contextmanager
def at(moment):
    """The history cannot be edited, so past events are written as if it were that moment."""
    with mock.patch.object(timezone, "now", return_value=moment):
        yield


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
        self.create_past_orders()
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

    def create_past_orders(self):
        """Finished orders of the past weeks, the report and the lists are not empty with them."""
        midnight = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
        plans = zip(
            range(PAST_DAYS * ORDERS_A_DAY),
            cycle(PAST_FAILURES),
            cycle(PAST_COURIERS),
            cycle(PAST_ARRIVALS),
            cycle(PAST_TRAVEL),
            strict=False,
        )
        for number, failures, courier, arrival, travel in plans:
            # the last orders still have time for every trip before today
            days_ago = PAST_DAYS + max(map(len, PAST_FAILURES)) - number // ORDERS_A_DAY
            start = midnight - timedelta(days=days_ago) + timedelta(hours=9 + number % 3 * 4)
            with at(start - timedelta(hours=20)):
                order = create_order(
                    self.users["dispatcher"],
                    self.users["client1" if number % 3 else "client2"],
                    **self.fields(f"Получатель {number + 1}", f"ул. Прошлая, {number + 1}"),
                    window_start=start,
                    window_end=start + timedelta(hours=4),
                    code_required=number % 13 != 0,
                )
            self.finish_past_order(order, failures, courier, start, arrival, travel)

    def finish_past_order(self, order, failures, courier, start, arrival, travel):
        """Every failure moves the order to the next day, then it is delivered or returned."""
        for trip, reason in enumerate([*failures, None]):
            order.refresh_from_db()
            if order.status == OrderStatus.RETURNED:
                return
            window = start + timedelta(days=trip)
            if trip:
                with at(window - timedelta(hours=14)):
                    edit_order(
                        self.users["dispatcher"],
                        order.pk,
                        order.delivery_address,
                        window,
                        window + timedelta(hours=4),
                    )
            self.past_trip(order, reason, courier, window + timedelta(minutes=arrival), travel)

    def past_trip(self, order, reason, courier, end, travel):
        pickup = end - timedelta(minutes=travel)
        with at(pickup - timedelta(minutes=50)):
            attempt = self.assign(order, courier)
        with at(pickup - timedelta(minutes=40)):
            self.move(attempt, AttemptStatus.ACCEPTED)
        if reason == "not_ready":
            with at(pickup):
                self.move(attempt, AttemptStatus.FAILED, reason=self.reasons[reason])
            return
        with at(pickup):
            self.move(attempt, AttemptStatus.PICKED_UP)
        with at(pickup + timedelta(minutes=5)):
            self.move(attempt, AttemptStatus.IN_TRANSIT)
        with at(end):
            if reason is None:
                self.deliver(attempt, order)
                return
            self.move(attempt, AttemptStatus.FAILED, reason=self.reasons[reason])
        with at(end + timedelta(hours=2)):
            return_cargo(attempt.courier, attempt.pk)

    def create_orders(self):
        self.order("client1", "Айгерим Примерова", "ул. Примерная, 1", days=0)
        self.order("client2", "Болат Примеров", "ул. Примерная, 2", days=1, code_required=False)

        self.assign(self.order("client1", "Вера Примерова", "ул. Тестовая, 3"))

        accepted = self.assign(self.order("client2", "Глеб Примеров", "ул. Тестовая, 4"))
        self.move(accepted, AttemptStatus.ACCEPTED)

        self.start(self.order("client1", "Дана Примерова", "ул. Тестовая, 5"))

        delivered = self.order("client1", "Ерлан Примеров", "ул. Учебная, 6")
        self.deliver(self.start(delivered), delivered)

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
            **self.fields(recipient, address),
            window_start=start,
            window_end=start + timedelta(hours=12),
            code_required=code_required,
        )

    def fields(self, recipient, address):
        return {
            "recipient_name": recipient,
            "recipient_phone": "+7 700 000 00 00",
            "pickup_address": "Городской склад, ул. Складская, 1",
            "delivery_address": address,
            "weight_kg": 2,
            "length_cm": 30,
            "width_cm": 20,
            "height_cm": 15,
        }

    def assign(self, order, courier="courier1", reason=None):
        return assign_courier(
            self.users["dispatcher"],
            order.pk,
            self.users[courier],
            self.reasons[reason] if reason else None,
        )

    def move(self, attempt, status, **details):
        return change_attempt_status(attempt.courier, attempt.pk, status, **details)

    def deliver(self, attempt, order):
        proof = Proof(
            code=order.confirmation_code,
            photo=PHOTO.read_bytes(),
            latitude="43.238900",
            longitude="76.889700",
        )
        return self.move(attempt, AttemptStatus.DELIVERED, proof=proof)

    def start(self, order):
        attempt = self.assign(order)
        for status in ON_THE_WAY:
            self.move(attempt, status)
        return attempt

    def fail(self, order, reason):
        return self.move(self.start(order), AttemptStatus.FAILED, reason=self.reasons[reason])
