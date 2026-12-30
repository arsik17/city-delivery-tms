from django.db import migrations

CAPABILITIES = {
    "order.view_all": "Видеть все заявки",
    "order.view_own": "Видеть свои заявки",
    "order.create": "Создавать заявки",
    "order.edit": "Менять адрес и окно доставки",
    "order.cancel": "Отменять заявки",
    "order.manage_code": "Видеть и перевыпускать код подтверждения",
    "attempt.assign": "Назначать и менять курьера",
    "attempt.perform": "Выполнять доставку",
    "attempt.reassign_bulk": "Переназначать все заявки курьера",
    "report.view": "Смотреть отчет",
    "outbox.view": "Смотреть очередь событий",
    "user.manage": "Управлять пользователями",
    "role.manage": "Управлять правами ролей",
    "reason.manage": "Управлять справочником причин",
}

DISPATCHER = [
    "order.view_all",
    "order.create",
    "order.edit",
    "order.cancel",
    "order.manage_code",
    "attempt.assign",
]

ROLES = {
    "dispatcher": ("Диспетчер", DISPATCHER),
    "courier": ("Курьер", ["attempt.perform"]),
    "supervisor": (
        "Супервайзер",
        [*DISPATCHER, "attempt.reassign_bulk", "report.view", "outbox.view"],
    ),
    "admin": ("Администратор", ["user.manage", "role.manage", "reason.manage", "outbox.view"]),
    "client": ("Клиент", ["order.view_own", "order.create"]),
}


def create(apps, schema_editor):
    Capability = apps.get_model("delivery", "Capability")
    Role = apps.get_model("delivery", "Role")
    capabilities = {
        code: Capability.objects.create(code=code, name=name) for code, name in CAPABILITIES.items()
    }
    for code, (name, codes) in ROLES.items():
        role = Role.objects.create(code=code, name=name)
        role.capabilities.set(capabilities[c] for c in codes)


def delete(apps, schema_editor):
    apps.get_model("delivery", "Role").objects.filter(code__in=ROLES).delete()
    apps.get_model("delivery", "Capability").objects.filter(code__in=CAPABILITIES).delete()


class Migration(migrations.Migration):
    dependencies = [("delivery", "0002_append_only")]

    operations = [migrations.RunPython(create, delete)]
