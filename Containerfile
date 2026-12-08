# Multi-stage build, see https://docs.astral.sh/uv/guides/integration/docker/
FROM ghcr.io/astral-sh/uv:python3.15-trixie-slim AS builder
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.15-slim-trixie
COPY --from=builder /app/.venv /app/.venv
USER 65534
EXPOSE 8000
ENTRYPOINT ["/app/.venv/bin/z2m-config", "--config", "/etc/z2m-config/config.yaml"]
