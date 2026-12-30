# city-delivery-tms

Сервис управления адресной доставкой по городу: от подачи заявки до вручения
получателю.

Django 5.2, Postgres 17, серверные шаблоны.

## Запуск

Нужен только Docker с docker compose.

1. Создать `.env` со случайными значениями:

   ```bash
   printf 'SECRET_KEY=%s\nPOSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 32)" "$(openssl rand -hex 16)" > .env
   ```

   В Windows скопировать `.env.example` в `.env` и заполнить обе строки вручную.

2. Запустить:

   ```bash
   docker compose up
   ```

Сервис откроется на http://localhost:8000. Миграции применяются при запуске.

Пароль базы запоминается при первом запуске. Если `.env` создан заново, базу
тоже надо создать заново: `docker compose down -v` удалит ее вместе с данными.

## Проверки

На каждый push GitHub Actions запускает линтер, проверку миграций, боевых настроек
и тесты. Каждый PR получает комментарий автоматического ревью. Для него в секретах
репозитория нужен `ANTHROPIC_API_KEY`.

## Команды

Выполняются при запущенном сервисе.

| Что | Команда |
|---|---|
| Линтер | `docker compose exec web ruff check .` |
| Форматтер | `docker compose exec web ruff format .` |
| Создать миграции | `docker compose exec web python manage.py makemigrations` |
| Консоль базы | `docker compose exec db psql -U delivery` |
