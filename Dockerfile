# syntax=docker/dockerfile:1
# Dormouse: one long-lived container serving feeds and running scheduled checks.
# Debian trixie because Dormouse needs git >= 2.44 (bookworm ships 2.39).

FROM ghcr.io/astral-sh/uv:0.11.23@sha256:d0a0a753ab981624b49c97abc98821c1c09f4ca69d1ef5cee69c501be3d88479 AS uv

FROM python:3.12-slim-trixie@sha256:cb33f7f771ecec2ef1225cf39b159591a040391bd73e4c01f00fdfc4c47611d2 AS build
COPY --from=uv /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project
COPY README.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim-trixie@sha256:cb33f7f771ecec2ef1225cf39b159591a040391bd73e4c01f00fdfc4c47611d2
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates tini \
    && rm -rf /var/lib/apt/lists/* \
    && git --version | awk '{ split($3, v, "."); if (v[1] < 2 || (v[1] == 2 && v[2] < 44)) exit 1 }' \
    && git config --system safe.directory '*' \
    && useradd --system --uid 10001 --create-home --home-dir /home/dormouse dormouse \
    && install -d -o dormouse -g dormouse /data
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    HOME=/home/dormouse \
    GIT_OPTIONAL_LOCKS=0 \
    DORMOUSE_DATA_DIR=/data \
    DORMOUSE_CONFIG=/config/dormouse.yml
USER dormouse
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request as u; u.urlopen(u.Request('http://127.0.0.1:8080/livez', headers={'Host': 'localhost'}), timeout=4)"]
ENTRYPOINT ["tini", "--"]
# 0.0.0.0 inside the container is reachable only through the 127.0.0.1 publish in compose.yml.
CMD ["dormouse", "serve", "--host", "0.0.0.0"]
