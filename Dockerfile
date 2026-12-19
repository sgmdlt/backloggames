FROM python:3.13-slim-bookworm AS build
WORKDIR /app
RUN pip install --no-cache-dir uv==0.10.4
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project --no-cache
COPY backlog ./backlog
RUN uv sync --locked --no-dev --no-editable --no-cache

FROM python:3.13-slim-bookworm
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BACKLOG_HOST=0.0.0.0 \
    BACKLOG_DATA_DIR=/data \
    PORT=8000
RUN groupadd --gid 10001 backlog && useradd --uid 10001 --gid backlog --no-create-home backlog \
    && install -d -o backlog -g backlog /data && command -v setpriv
COPY --from=build /app/.venv ./.venv
COPY config.toml ./
COPY --chmod=755 scripts/container-start.sh /usr/local/bin/container-start
EXPOSE 8000
ENTRYPOINT ["container-start"]
CMD ["backlog-server"]
