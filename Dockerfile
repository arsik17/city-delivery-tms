FROM python:3.13-slim AS base
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv
# the virtualenv lives outside /app so the project folder mounted from the host does not hide it
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 RUFF_CACHE_DIR=/tmp/ruff \
    UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy \
    PATH="/opt/venv/bin:$PATH"
WORKDIR /app
RUN useradd --create-home app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev

FROM base AS dev
RUN uv sync --locked
USER app

FROM base AS prod
COPY . .
USER app
CMD ["gunicorn", "config.wsgi", "--bind", "0.0.0.0:8000"]
