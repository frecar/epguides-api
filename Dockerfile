
FROM python:3.14.11-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS builder

COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /usr/local/bin/uv

WORKDIR /build

ARG OS_SECURITY_EPOCH
RUN : "${OS_SECURITY_EPOCH:?OS_SECURITY_EPOCH build-arg is required}" \
    && sed -i 's|^URIs: http://|URIs: https://|' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libc-dev \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml uv.lock ./

ENV UV_LINK_MODE=copy
RUN uv sync --frozen --no-dev --no-install-project

FROM python:3.14.11-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS runtime

LABEL org.opencontainers.image.title="Epguides API" \
      org.opencontainers.image.description="REST API for TV show metadata, episodes, and air dates" \
      org.opencontainers.image.source="https://github.com/frecar/epguides-api" \
      org.opencontainers.image.licenses="MIT"

ARG APP_VERSION=dev
ARG GIT_SHA=

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONOPTIMIZE=2 \
    APP_VERSION=${APP_VERSION} \
    GIT_SHA=${GIT_SHA} \
    PATH="/build/.venv/bin:$PATH"

ARG OS_SECURITY_EPOCH
RUN : "${OS_SECURITY_EPOCH:?OS_SECURITY_EPOCH build-arg is required}" \
    && sed -i 's|^URIs: http://|URIs: https://|' /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

RUN python -m pip uninstall --yes pip

RUN groupadd -r -g 1000 appgroup && \
    useradd -r -u 1000 -g appgroup -s /sbin/nologin appuser

WORKDIR /app

COPY --from=builder /build/.venv /build/.venv

COPY --chown=appuser:appgroup . .

USER appuser

RUN --network=none python -E -c "from epguides_api.main import app; assert callable(app) and app.routes"

EXPOSE 3000

HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \
    CMD ["python", "healthcheck.py"]

CMD ["uvicorn", "epguides_api.main:app", "--host", "0.0.0.0", "--port", "3000"]
