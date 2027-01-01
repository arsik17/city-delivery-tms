from django.contrib.auth.models import AbstractBaseUser, BaseUserManager
from django.db import models
from django.db.models import F, Func, Q, Value
from django.db.models.functions import Lower


class OrderStatus(models.TextChoices):
    CREATED = "created", "создана"
    IN_PROGRESS = "in_progress", "в работе"
    DELIVERED = "delivered", "доставлена"
    RETURNED = "returned", "возвращена отправителю"
    CANCELLED = "cancelled", "отменена"


OPEN_ORDER_STATUSES = [OrderStatus.CREATED, OrderStatus.IN_PROGRESS]


class AttemptStatus(models.TextChoices):
    ASSIGNED = "assigned", "назначена"
    ACCEPTED = "accepted", "принята"
    PICKED_UP = "picked_up", "забрана"
    IN_TRANSIT = "in_transit", "в пути"
    DELIVERED = "delivered", "вручена"
    FAILED = "failed", "не вручена"
    WITHDRAWN = "withdrawn", "снята"


ACTIVE_ATTEMPT_STATUSES = [
    AttemptStatus.ASSIGNED,
    AttemptStatus.ACCEPTED,
    AttemptStatus.PICKED_UP,
    AttemptStatus.IN_TRANSIT,
]


class ReasonScope(models.TextChoices):
    PICKUP = "pickup", "забор"
    DELIVERY = "delivery", "вручение"
    WITHDRAWAL = "withdrawal", "снятие попытки"
    CANCELLATION = "cancellation", "отмена заявки"
    CODE_WAIVER = "code_waiver", "вручение без кода"


class AuditEvent(models.TextChoices):
    CREATED = "created", "создана"
    EDITED = "edited", "изменена"
    CODE_REISSUED = "code_reissued", "выдан новый код"
    CODE_WAIVED = "code_waived", "разрешено вручить без кода"
    CANCELLED = "cancelled", "отменена"
    RETURNED = "returned", "возвращена отправителю"


class Capability(models.Model):
    code = models.CharField("код", max_length=50, unique=True)
    name = models.CharField("название", max_length=100)

    def __str__(self):
        return self.name


class Role(models.Model):
    code = models.CharField("код", max_length=50, unique=True)
    name = models.CharField("название", max_length=100)
    capabilities = models.ManyToManyField(Capability, verbose_name="возможности")

    def __str__(self):
        return self.name


class UserManager(BaseUserManager):
    def create_user(self, username, password, **fields):
        user = self.model(username=username, **fields)
        user.set_password(password)
        user.save(using=self._db)
        return user


class User(AbstractBaseUser):
    username = models.CharField("логин", max_length=50, unique=True)
    name = models.CharField("имя", max_length=100)
    role = models.ForeignKey(Role, on_delete=models.PROTECT, verbose_name="роль")
    is_active = models.BooleanField("активен", default=True)

    objects = UserManager()

    USERNAME_FIELD = "username"

    def __str__(self):
        return self.name


class Order(models.Model):
    number = models.BigIntegerField(
        "номер",
        unique=True,
        editable=False,
        db_default=Func(Value("order_number_seq"), function="nextval"),
    )
    sender = models.ForeignKey(User, on_delete=models.PROTECT, verbose_name="отправитель")
    recipient_name = models.CharField("имя получателя", max_length=100)
    recipient_phone = models.CharField("телефон получателя", max_length=20)
    pickup_address = models.CharField("адрес забора", max_length=300)
    delivery_address = models.CharField("адрес доставки", max_length=300)
    window_start = models.DateTimeField("начало окна доставки")
    window_end = models.DateTimeField("конец окна доставки")
    comment = models.TextField("комментарий", blank=True)
    weight_kg = models.DecimalField("вес, кг", max_digits=7, decimal_places=2)
    length_cm = models.PositiveSmallIntegerField("длина, см")
    width_cm = models.PositiveSmallIntegerField("ширина, см")
    height_cm = models.PositiveSmallIntegerField("высота, см")
    status = models.CharField(
        "статус", max_length=20, choices=OrderStatus.choices, default=OrderStatus.CREATED
    )
    code_required = models.BooleanField("нужен код от получателя", default=True)
    confirmation_code = models.CharField("код подтверждения", max_length=4)
    code_failures = models.PositiveSmallIntegerField("неверных вводов кода", default=0)
    created_at = models.DateTimeField("создана", auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                name="order_status_valid",
                condition=Q(status__in=OrderStatus.values),
            ),
            models.CheckConstraint(
                name="order_window_valid", condition=Q(window_end__gt=F("window_start"))
            ),
            models.CheckConstraint(
                name="order_size_positive",
                condition=Q(weight_kg__gt=0, length_cm__gt=0, width_cm__gt=0, height_cm__gt=0),
            ),
            models.CheckConstraint(
                name="order_code_four_digits", condition=Q(confirmation_code__regex=r"^[0-9]{4}$")
            ),
        ]
        indexes = [
            models.Index(name="order_status_window", fields=["status", "window_start"]),
            models.Index(name="order_window", fields=["window_start"]),
            models.Index(name="order_sender_created", fields=["sender", "-created_at"]),
        ]


class DeliveryAttempt(models.Model):
    order = models.ForeignKey(
        Order, on_delete=models.PROTECT, related_name="attempts", verbose_name="заявка"
    )
    courier = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="attempts", verbose_name="курьер"
    )
    number = models.PositiveSmallIntegerField("номер попытки")
    status = models.CharField(
        "статус", max_length=20, choices=AttemptStatus.choices, default=AttemptStatus.ASSIGNED
    )
    assigned_by = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="+", verbose_name="кто назначил"
    )
    assigned_at = models.DateTimeField("назначена", auto_now_add=True)
    cargo_returned_at = models.DateTimeField("груз сдан", null=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                name="attempt_status_valid",
                condition=Q(status__in=AttemptStatus.values),
            ),
            models.CheckConstraint(
                name="attempt_returned_only_when_over",
                condition=Q(cargo_returned_at__isnull=True)
                | Q(status__in=[AttemptStatus.FAILED, AttemptStatus.WITHDRAWN]),
            ),
            models.UniqueConstraint(name="attempt_number_unique", fields=["order", "number"]),
            models.UniqueConstraint(
                name="attempt_one_active_per_order",
                fields=["order"],
                condition=Q(status__in=ACTIVE_ATTEMPT_STATUSES),
            ),
        ]
        indexes = [models.Index(name="attempt_courier_status", fields=["courier", "status"])]


class FailureReason(models.Model):
    name = models.CharField("название", max_length=100)
    applies_to = models.CharField("к чему относится", max_length=20, choices=ReasonScope.choices)
    counts_toward_limit = models.BooleanField("засчитывать в лимит", default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                name="reason_name_unique",
                violation_error_message="Такая причина уже есть",
            ),
            models.CheckConstraint(
                name="reason_applies_to_valid",
                condition=Q(applies_to__in=ReasonScope.values),
            ),
            models.CheckConstraint(
                name="reason_only_delivery_counts",
                condition=Q(counts_toward_limit=False) | Q(applies_to=ReasonScope.DELIVERY),
            ),
        ]

    def __str__(self):
        return self.name


class OrderOutcome(models.TextChoices):
    ON_TIME = "on_time", "вручена вовремя"
    LATE = "late", "вручена с опозданием"
    OPEN = "open", "в работе"
    RETURNED = "returned", "возвращена"
    CANCELLED = "cancelled", "отменена"


class OrderResult(models.Model):
    """A database view with the outcome of every order, see migration 0006. Read only."""

    order = models.OneToOneField(
        Order,
        on_delete=models.DO_NOTHING,
        primary_key=True,
        related_name="result",
        verbose_name="заявка",
    )
    outcome = models.CharField("итог", max_length=20, choices=OrderOutcome.choices)
    courier = models.ForeignKey(
        User, on_delete=models.DO_NOTHING, related_name="+", null=True, verbose_name="курьер"
    )
    failed_trips = models.PositiveIntegerField("неудачных поездок")
    last_reason = models.ForeignKey(
        FailureReason,
        on_delete=models.DO_NOTHING,
        related_name="+",
        null=True,
        verbose_name="причина последней неудачной попытки",
    )

    class Meta:
        managed = False


class AttemptStatusHistory(models.Model):
    attempt = models.ForeignKey(
        DeliveryAttempt, on_delete=models.PROTECT, related_name="history", verbose_name="попытка"
    )
    # null means the attempt has just been assigned and had no status before
    from_status = models.CharField(  # noqa: DJ001
        "из статуса", max_length=20, choices=AttemptStatus.choices, null=True
    )
    to_status = models.CharField("в статус", max_length=20, choices=AttemptStatus.choices)
    changed_by = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="+", verbose_name="кто"
    )
    changed_at = models.DateTimeField("когда", auto_now_add=True)
    reason = models.ForeignKey(
        FailureReason, on_delete=models.PROTECT, null=True, verbose_name="причина"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                name="history_statuses_valid",
                condition=Q(
                    Q(from_status__isnull=True) | Q(from_status__in=ACTIVE_ATTEMPT_STATUSES),
                    to_status__in=AttemptStatus.values,
                ),
            ),
            models.CheckConstraint(
                name="history_reason_required",
                condition=~Q(to_status__in=[AttemptStatus.FAILED, AttemptStatus.WITHDRAWN])
                | Q(reason__isnull=False),
            ),
        ]
        indexes = [models.Index(name="history_status_time", fields=["to_status", "changed_at"])]


class ProofOfDelivery(models.Model):
    attempt = models.OneToOneField(
        DeliveryAttempt, on_delete=models.PROTECT, related_name="proof", verbose_name="попытка"
    )
    photo = models.BinaryField("фото")
    latitude = models.DecimalField("широта", max_digits=9, decimal_places=6, null=True)
    longitude = models.DecimalField("долгота", max_digits=9, decimal_places=6, null=True)
    delivered_at = models.DateTimeField("время вручения", auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                name="proof_coordinates_valid",
                condition=Q(latitude__isnull=True, longitude__isnull=True)
                | Q(
                    latitude__isnull=False,
                    longitude__isnull=False,
                    latitude__range=(-90, 90),
                    longitude__range=(-180, 180),
                ),
            ),
        ]


class AuditLog(models.Model):
    order = models.ForeignKey(
        Order, on_delete=models.PROTECT, related_name="audit", verbose_name="заявка"
    )
    event = models.CharField("событие", max_length=20, choices=AuditEvent.choices)
    actor = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+", verbose_name="кто")
    created_at = models.DateTimeField("когда", auto_now_add=True)
    reason = models.ForeignKey(
        FailureReason, on_delete=models.PROTECT, null=True, verbose_name="причина"
    )
    details = models.JSONField("подробности", default=dict)

    class Meta:
        constraints = [
            models.CheckConstraint(
                name="audit_event_valid",
                condition=Q(event__in=AuditEvent.values),
            ),
            models.CheckConstraint(
                name="audit_reason_required",
                condition=~Q(
                    event__in=[AuditEvent.CANCELLED, AuditEvent.RETURNED, AuditEvent.CODE_WAIVED]
                )
                | Q(reason__isnull=False),
            ),
        ]
        indexes = [models.Index(name="audit_event_time", fields=["event", "created_at"])]


class OutboxEvent(models.Model):
    event_type = models.CharField("тип", max_length=50)
    payload = models.JSONField("данные")
    created_at = models.DateTimeField("создано", auto_now_add=True)
    sent_at = models.DateTimeField("отправлено", null=True)
