from django import forms
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from django.utils import timezone

from delivery.models import (
    ACTIVE_ATTEMPT_STATUSES,
    Capability,
    DeliveryAttempt,
    FailureReason,
    Order,
    OrderOutcome,
    OrderStatus,
    ReasonScope,
    User,
)
from delivery.services.permissions import users_with
from delivery.services.photos import PhotoError, clean_photo
from delivery.services.tasks import with_workload
from delivery.services.transitions import failure_scope


def validate_year(value):
    # dates at the edges of the calendar cannot be converted between time zones
    if not 2000 <= value.year <= 2100:
        raise ValidationError("Проверьте год")


class DateTimeInput(forms.DateTimeInput):
    input_type = "datetime-local"

    def __init__(self):
        super().__init__(format="%Y-%m-%dT%H:%M")


class OrderEditForm(forms.ModelForm):
    class Meta:
        model = Order
        fields = ["delivery_address", "window_start", "window_end"]
        widgets = {"window_start": DateTimeInput, "window_end": DateTimeInput}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ["window_start", "window_end"]:
            self.fields[name].validators.append(validate_year)

    def clean(self):
        data = super().clean()
        start, end = data.get("window_start"), data.get("window_end")
        if start and end and end <= start:
            self.add_error("window_end", "Конец окна должен быть позже начала")
        # an overdue order still can get a new address with its old window
        elif end and end < timezone.now() and "window_end" in self.changed_data:
            self.add_error("window_end", "Это время уже прошло, проверьте дату")
        return data


class OwnOrderForm(OrderEditForm):
    """An order of the user who fills the form in, the sender is not asked."""

    class Meta(OrderEditForm.Meta):
        fields = [
            "recipient_name",
            "recipient_phone",
            "pickup_address",
            "delivery_address",
            "window_start",
            "window_end",
            "weight_kg",
            "length_cm",
            "width_cm",
            "height_cm",
            "comment",
            "code_required",
        ]
        widgets = OrderEditForm.Meta.widgets | {"comment": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["recipient_phone"].validators.append(
            RegexValidator(r"^\+?[0-9 ()-]{10,20}$", "Введите телефон, например +7 700 000 00 00")
        )
        for name, minimum in [
            ("weight_kg", 0.01),
            ("length_cm", 1),
            ("width_cm", 1),
            ("height_cm", 1),
        ]:
            self.fields[name].validators.append(
                MinValueValidator(minimum, "Значение должно быть больше нуля")
            )
            self.fields[name].widget.attrs["min"] = minimum


class OrderCreateForm(OwnOrderForm):
    class Meta(OwnOrderForm.Meta):
        fields = ["sender", *OwnOrderForm.Meta.fields]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["sender"].queryset = users_with("order.view_own").filter(is_active=True)
        self.fields["sender"].empty_label = "Выберите отправителя"


class OrderFilterForm(forms.Form):
    search = forms.CharField(
        label="Поиск",
        required=False,
        max_length=100,
        widget=forms.TextInput(
            attrs={"type": "search", "placeholder": "Номер заявки, телефон или имя получателя"}
        ),
    )
    status = forms.ChoiceField(
        label="Статус", required=False, choices=[("", "Все"), *OrderStatus.choices]
    )
    day = forms.DateField(
        label="День доставки",
        required=False,
        validators=[validate_year],
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    courier = forms.ModelChoiceField(
        label="Курьер", required=False, queryset=None, empty_label="Все"
    )
    problems = forms.BooleanField(label="Только проблемные", required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["courier"].queryset = users_with("attempt.perform")


class PeriodForm(forms.Form):
    MAX_DAYS = 366

    first = forms.DateField(
        label="С какого дня",
        validators=[validate_year],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    last = forms.DateField(
        label="По какой день",
        validators=[validate_year],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )

    def clean(self):
        data = super().clean()
        first, last = data.get("first"), data.get("last")
        if first and last:
            if last < first:
                self.add_error("last", "Последний день раньше первого")
            elif (last - first).days >= self.MAX_DAYS:
                self.add_error("last", "Выберите не больше года")
        return data


class ReportOrdersForm(PeriodForm):
    outcome = forms.ChoiceField(
        label="Итог",
        required=False,
        choices=[("", "Все"), *OrderOutcome.choices],
    )
    reason = forms.ModelChoiceField(
        label="Почему не вручили",
        required=False,
        queryset=FailureReason.objects.filter(
            applies_to__in=[ReasonScope.PICKUP, ReasonScope.DELIVERY]
        ).order_by("name"),
        empty_label="Все",
    )
    courier = forms.ModelChoiceField(
        label="Курьер", required=False, queryset=None, empty_label="Все"
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # those who are no longer couriers stay in the report of the past
        self.fields["courier"].queryset = User.objects.filter(
            pk__in=DeliveryAttempt.objects.values("courier")
        ).order_by("name")


class CourierWithWorkload(forms.ModelChoiceField):
    def label_from_instance(self, courier):
        return f"{courier.name} ({courier.active_tasks})"


class AssignForm(forms.Form):
    courier = CourierWithWorkload(
        label="Курьер, в скобках число заданий", queryset=None, empty_label="Выберите курьера"
    )
    reason = forms.ModelChoiceField(
        label="Причина замены",
        queryset=FailureReason.objects.filter(applies_to=ReasonScope.WITHDRAWAL),
        empty_label="Выберите причину",
    )

    def __init__(self, order, *args, **kwargs):
        super().__init__(*args, **kwargs)
        couriers = users_with("attempt.perform").filter(is_active=True)
        active = order.attempts.filter(status__in=ACTIVE_ATTEMPT_STATUSES).first()
        # a repeated request names the courier who is already assigned, it needs no reason
        is_repeated = active and self.data.get("courier") == str(active.courier_id)
        if active and not is_repeated:
            couriers = couriers.exclude(pk=active.courier_id)
        else:
            del self.fields["reason"]
        self.fields["courier"].queryset = with_workload(couriers)


class ReassignAllForm(forms.Form):
    courier = CourierWithWorkload(
        label="Кому, в скобках число заданий", queryset=None, empty_label="Выберите курьера"
    )
    reason = forms.ModelChoiceField(
        label="Причина замены",
        queryset=FailureReason.objects.filter(applies_to=ReasonScope.WITHDRAWAL),
        empty_label="Выберите причину",
    )

    def __init__(self, from_courier, *args, **kwargs):
        super().__init__(*args, **kwargs)
        couriers = users_with("attempt.perform").filter(is_active=True)
        self.fields["courier"].queryset = with_workload(couriers.exclude(pk=from_courier.pk))


class CancelForm(forms.Form):
    reason = forms.ModelChoiceField(
        label="Причина отмены",
        queryset=FailureReason.objects.filter(applies_to=ReasonScope.CANCELLATION),
        empty_label="Выберите причину",
    )


class WaiveCodeForm(forms.Form):
    reason = forms.ModelChoiceField(
        label="Причина",
        queryset=FailureReason.objects.filter(applies_to=ReasonScope.CODE_WAIVER),
        empty_label="Выберите причину",
    )


class DeliveryForm(forms.Form):
    code = forms.CharField(
        label="Код от получателя",
        validators=[RegexValidator(r"^[0-9]{4}$", "Введите четыре цифры")],
        widget=forms.TextInput(
            attrs={
                "inputmode": "numeric",
                "pattern": "[0-9]{4}",
                "maxlength": 4,
                "autocomplete": "off",
                "title": "Введите четыре цифры",
            }
        ),
    )
    photo = forms.FileField(
        label="Фото вручения",
        widget=forms.FileInput(attrs={"accept": "image/*", "capture": "environment"}),
    )
    latitude = forms.DecimalField(
        required=False,
        min_value=-90,
        max_value=90,
        max_digits=9,
        decimal_places=6,
        widget=forms.HiddenInput,
    )
    longitude = forms.DecimalField(
        required=False,
        min_value=-180,
        max_value=180,
        max_digits=9,
        decimal_places=6,
        widget=forms.HiddenInput,
    )

    def __init__(self, code_required, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not code_required:
            del self.fields["code"]

    def clean_photo(self):
        try:
            return clean_photo(self.cleaned_data["photo"])
        except PhotoError as error:
            raise ValidationError(str(error)) from error

    def clean(self):
        data = super().clean()
        data.setdefault("code", "")
        place = [data.get("latitude"), data.get("longitude")]
        if None in place:
            # a bad or missing place must not stop the delivery
            data["latitude"] = data["longitude"] = None
            self.errors.pop("latitude", None)
            self.errors.pop("longitude", None)
        return data


class FailureForm(forms.Form):
    reason = forms.ModelChoiceField(
        label="Причина", queryset=None, empty_label=None, widget=forms.RadioSelect
    )

    def __init__(self, status, *args, **kwargs):
        super().__init__(*args, **kwargs)
        reasons = FailureReason.objects.filter(applies_to=failure_scope(status))
        self.fields["reason"].queryset = reasons.order_by("name")


class UserEditForm(forms.ModelForm):
    password = forms.CharField(
        label="Новый пароль",
        required=False,
        strip=False,
        help_text="Оставьте пустым, чтобы не менять",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    class Meta:
        model = User
        fields = ["name", "role", "is_active"]
        labels = {"is_active": "Может входить в систему"}
        help_texts = {"is_active": "Отключенный пользователь сразу теряет доступ."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["role"].empty_label = "Выберите роль"

    def clean(self):
        data = super().clean()
        password = data.get("password")
        if password:
            username = data.get("username", self.instance.username)
            try:
                validate_password(password, User(username=username, name=data.get("name", "")))
            except ValidationError as error:
                self.add_error("password", error)
        return data


class UserCreateForm(UserEditForm):
    class Meta(UserEditForm.Meta):
        fields = ["username", "name", "role"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].validators.append(
            RegexValidator(
                r"^[a-z0-9._-]+$", "Только маленькие латинские буквы, цифры, точка, дефис и _"
            )
        )
        password = self.fields["password"]
        password.label, password.required = "Пароль", True
        password.help_text = "Не короче 8 знаков, не только цифры"


class RoleForm(forms.Form):
    capabilities = forms.ModelMultipleChoiceField(
        label="Что можно этой роли",
        queryset=Capability.objects.order_by("pk"),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )


class ReasonEditForm(forms.ModelForm):
    class Meta:
        model = FailureReason
        fields = ["name", "counts_toward_limit"]
        labels = {"counts_toward_limit": "Засчитывать в лимит"}
        help_texts = {
            "name": "Новое название появится и в старых заявках. Для другого случая добавьте "
            "новую причину.",
            "counts_toward_limit": "После нескольких таких попыток заявка возвращается "
            "отправителю. Только для причин вручения.",
        }

    def clean(self):
        data = super().clean()
        scope = data.get("applies_to", self.instance.applies_to)
        if data.get("counts_toward_limit") and scope != ReasonScope.DELIVERY:
            self.add_error("counts_toward_limit", "В лимит идут только причины вручения")
        return data


class ReasonCreateForm(ReasonEditForm):
    class Meta(ReasonEditForm.Meta):
        fields = ["name", "applies_to", "counts_toward_limit"]
        labels = ReasonEditForm.Meta.labels | {"applies_to": "Когда выбирают"}
        help_texts = ReasonEditForm.Meta.help_texts | {"name": ""}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["applies_to"].choices = [("", "Выберите случай"), *ReasonScope.choices]
