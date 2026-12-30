# city-delivery-tms

Сервис управления адресной доставкой по городу: от подачи заявки до вручения
получателю.

Django 5.2, Postgres 17, серверные шаблоны.

## Запуск

Нужен только Docker с docker compose.

1. Создать `.env` со случайными значениями:

   ```bash
   printf 'SECRET_KEY=%s\nPOSTGRES_PASSWORD=%s\nSEED_PASSWORD=%s\n' "$(openssl rand -hex 32)" "$(openssl rand -hex 16)" "$(openssl rand -hex 6)" > .env
   ```

   В Windows скопировать `.env.example` в `.env` и заполнить все строки вручную.
   Телефон диспетчера для курьеров задается там же, в строке `SUPPORT_PHONE`. Без
   него кнопок связи у курьера нет.

2. Запустить:

   ```bash
   docker compose up
   ```

3. Заполнить демонстрационными данными, в другом терминале:

   ```bash
   docker compose exec web python manage.py seed
   ```

   Появятся пользователи `dispatcher`, `supervisor`, `admin`, `courier1`,
   `courier2`, `client1`, `client2` и заявки во всех статусах. Пароль у всех один,
   он в `.env` в строке `SEED_PASSWORD`. Все имена и адреса вымышленные. Если
   заявки в базе уже есть, команда ничего не меняет. Если она прервалась на
   середине, базу надо создать заново: `docker compose down -v`.

Сервис откроется на http://localhost:8000. Миграции применяются при запуске.

Экраны диспетчера открываются под `dispatcher` или `supervisor`: список заявок с
поиском и фильтрами, карточка, создание, правка, назначение курьера и отмена.

Экраны курьера открываются под `courier1` или `courier2` и рассчитаны на телефон:
задания по разделам, карточка, вручение с кодом и фото, неудача с причиной, сдача
груза. Код для вручения видит диспетчер в карточке заявки, там же он может
разрешить вручение без кода. Камере и геометке на
телефоне нужен HTTPS.

Пароль базы запоминается при первом запуске. Если `.env` создан заново, базу
тоже надо создать заново: `docker compose down -v` удалит ее вместе с данными.

## Схема базы

```mermaid
erDiagram
  Role }o--o{ Capability : "возможности"
  Role ||--o{ User : "роль"
  User ||--o{ Order : "отправитель"
  Order ||--o{ DeliveryAttempt : "попытки"
  Order ||--o{ AuditLog : "журнал"
  User ||--o{ DeliveryAttempt : "курьер"
  DeliveryAttempt ||--o{ AttemptStatusHistory : "история"
  DeliveryAttempt ||--o| ProofOfDelivery : "вручение"
  FailureReason |o--o{ AttemptStatusHistory : "причина"
  FailureReason |o--o{ AuditLog : "причина"
  OutboxEvent
```

Поля и ограничения описаны в `delivery/models.py`.

## Проверки

На каждый push GitHub Actions запускает линтер, проверку миграций, боевых настроек
и тесты. Каждый PR получает комментарий автоматического ревью. Для него в секретах
репозитория нужен `ANTHROPIC_API_KEY`.

## Настройки

`FAILED_ATTEMPTS_LIMIT`: после скольких засчитанных неудач заявка возвращается
отправителю. По умолчанию 3.

## Ограничения

- Число попыток входа не ограничено.
- Текст поиска виден в адресе страницы и остается в истории браузера.
- Место вручения сообщает телефон, его можно подделать. Время ставит сервер.
- Сервис проверяет, что файл это изображение, но не то, что на нем снято.
- Сдачу груза отмечает сам курьер, вторая сторона ее не подтверждает.

## Команды

Выполняются при запущенном сервисе.

| Что | Команда |
|---|---|
| Линтер | `docker compose exec web ruff check .` |
| Форматтер | `docker compose exec web ruff format .` |
| Тесты | `docker compose exec web python manage.py test` |
| Создать миграции | `docker compose exec web python manage.py makemigrations` |
| Консоль базы | `docker compose exec db psql -U delivery` |
