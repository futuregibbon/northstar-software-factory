FROM python:3.13-slim-bookworm AS builder

COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
# Install only locked production wheels; run the application directly from src.
RUN uv sync --locked --no-dev --no-install-project --no-build --no-cache --no-python-downloads

FROM python:3.13-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app/src

RUN groupadd --gid 10001 northstar \
    && useradd --uid 10001 --gid northstar --no-create-home --shell /usr/sbin/nologin northstar
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY src/ /app/src/

USER 10001:10001
EXPOSE 8000
# The approved initial API deployment runs on the host. The image has no database defaults.
CMD ["uvicorn", "northstar_orders.main:app", "--host", "127.0.0.1", "--port", "8000", "--workers", "1", "--lifespan", "on"]
