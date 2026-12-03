# syntax=docker/dockerfile:1.7

ARG PYTHON_IMAGE_DIGEST=sha256:b18992999dbe963a45a8a4da40ac2b1975be1a776d939d098c647482bcad5cba
ARG CONTAINER_BUILD_LOCK=requirements-container-build-py311.lock
ARG CONTAINER_LOCK=requirements-container-py311.lock
ARG CONTAINER_TEST_LOCK=requirements-container-test-py311.lock
ARG DEBIAN_SNAPSHOT=20260730T000000Z
FROM python:3.11-slim-bookworm@${PYTHON_IMAGE_DIGEST} AS base

ARG CONTAINER_BUILD_LOCK
ARG CONTAINER_LOCK
ARG CONTAINER_TEST_LOCK
ARG DEBIAN_SNAPSHOT

COPY --from=ghcr.io/astral-sh/uv:0.11.23@sha256:d0a0a753ab981624b49c97abc98821c1c09f4ca69d1ef5cee69c501be3d88479 /uv /uvx /bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app \
    ANKI_BUILDER_ENV=prod \
    ANKI_BUILDER_RUNTIME_DIR=/var/lib/anki-builder \
    ANKI_BUILDER_DATA_DIR=/var/lib/anki-builder/data \
    INDEXTTS_DIR=/opt/index-tts \
    INDEXTTS_ENABLED=auto \
    INDEXTTS_EDGE_FALLBACK=true \
    INDEXTTS_USE_FP16=false \
    INDEXTTS_USE_CUDA_KERNEL=false \
    INDEXTTS_USE_DEEPSPEED=false \
    MEDIA_DIR=/var/lib/anki-builder/media \
    IMAGE_MAP_PATH=/var/lib/anki-builder/image_map.json \
    TATOEBA_CACHE_PATH=/var/lib/anki-builder/cache/tatoeba_cache.json \
    WIKTIONARY_CACHE_PATH=/var/lib/anki-builder/cache/wiktionary_notes_cache.json \
    HOME=/var/lib/anki-builder \
    XDG_CACHE_HOME=/var/lib/anki-builder/cache

WORKDIR /app

RUN sed -ri \
      -e "s|https?://deb.debian.org/debian-security|https://snapshot.debian.org/archive/debian-security/${DEBIAN_SNAPSHOT}|g" \
      -e "s|https?://deb.debian.org/debian|https://snapshot.debian.org/archive/debian/${DEBIAN_SNAPSHOT}|g" \
      /etc/apt/sources.list.d/debian.sources \
    && echo 'Acquire::Check-Valid-Until "false";' > /etc/apt/apt.conf.d/99snapshot

RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates ffmpeg \
    && groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid 10001 --home-dir /var/lib/anki-builder app \
    && mkdir -p /app/out /opt/index-tts/checkpoints /var/lib/anki-builder/cache /var/lib/anki-builder/media /tmp/anki-builder \
    && chown -R app:app /app/out /opt/index-tts /var/lib/anki-builder /tmp/anki-builder

# Keep the runtime target before the CPU test/app target so deploy builds can
# stop before installing the CPU PyTorch layer.
FROM base AS runtime

COPY ${CONTAINER_BUILD_LOCK} ./requirements-container-build.lock
COPY requirements-container-runtime.lock requirements-indextts-source.txt ./
RUN --mount=type=cache,target=/tmp/uv-cache \
    --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    apt-get update \
    && apt-get install -y --no-install-recommends build-essential git libgl1 libglib2.0-0 libsndfile1 \
    && uv venv --python /usr/local/bin/python /app/.venv \
    && UV_CACHE_DIR=/tmp/uv-cache uv pip install --no-config --require-hashes --only-binary :all: --python /app/.venv/bin/python -r requirements-container-build.lock \
    && UV_CACHE_DIR=/tmp/uv-cache uv pip install --no-config --no-build-isolation --require-hashes --torch-backend cu128 --python /app/.venv/bin/python -r requirements-container-runtime.lock \
    && UV_CACHE_DIR=/tmp/uv-cache uv pip install --no-config --no-build-isolation --no-deps --python /app/.venv/bin/python -r requirements-indextts-source.txt \
    && apt-get purge -y --auto-remove build-essential git \
    && rm -rf /root/.cache/uv \
    && mkdir -p /opt/index-tts/checkpoints /app/.venv/lib/python3.11/site-packages/indextts/utils/tagger_cache \
    && printf '%s\n' 'IndexTTS runtime dependencies installed.' > /opt/index-tts/runtime-image.txt \
    && chown -R app:app /opt/index-tts /app/.venv/lib/python3.11/site-packages/indextts/utils/tagger_cache

COPY anki_builder_app ./anki_builder_app
COPY scripts ./scripts

ARG ANKI_BUILDER_RELEASE_REVISION=development

ENV ANKI_BUILDER_RELEASE_REVISION="${ANKI_BUILDER_RELEASE_REVISION}" \
    INDEXTTS_ENABLED=true \
    INDEXTTS_EDGE_FALLBACK=false \
    INDEXTTS_USE_FP16=true \
    INDEXTTS_USE_CUDA_KERNEL=false \
    INDEXTTS_USE_DEEPSPEED=false

USER 10001:10001

VOLUME ["/var/lib/anki-builder"]

CMD ["python", "-m", "anki_builder_app.interfaces.discord.bot"]

FROM base AS app-deps

COPY ${CONTAINER_BUILD_LOCK} ./requirements-container-build.lock
COPY ${CONTAINER_LOCK} ./requirements-container.lock
COPY pyproject.toml ./
RUN --mount=type=cache,target=/tmp/uv-cache \
    uv venv --python /usr/local/bin/python /app/.venv \
    && UV_CACHE_DIR=/tmp/uv-cache uv pip install --no-config --require-hashes --only-binary :all: --python /app/.venv/bin/python -r requirements-container-build.lock \
    && UV_CACHE_DIR=/tmp/uv-cache uv pip install --no-config --no-build-isolation --require-hashes --torch-backend cpu --python /app/.venv/bin/python -r requirements-container.lock \
    && rm -rf /root/.cache/uv

FROM app-deps AS app

COPY anki_builder_app ./anki_builder_app
COPY scripts ./scripts
COPY tests ./tests

USER 10001:10001
VOLUME ["/var/lib/anki-builder"]

CMD ["python", "-m", "anki_builder_app.interfaces.discord.bot"]

# Stable test packages and browsers must not depend on application or workflow bytes.
FROM app-deps AS test-deps

ENV ANKI_BUILDER_ENV=test \
    ANKI_DRY_RUN=true \
    COVERAGE_FILE=/tmp/anki-builder/.coverage \
    INDEXTTS_ENABLED=false \
    MYPY_CACHE_DIR=/tmp/anki-builder/mypy-cache \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    RUFF_CACHE_DIR=/tmp/anki-builder/ruff-cache

COPY ${CONTAINER_TEST_LOCK} ./requirements-container-test.lock
RUN --mount=type=cache,target=/tmp/uv-cache \
    --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    apt-get update \
    && apt-get install -y --no-install-recommends git \
    && UV_CACHE_DIR=/tmp/uv-cache uv pip install --no-config --no-build-isolation --require-hashes --python /app/.venv/bin/python -r requirements-container-test.lock \
    && rm -rf /root/.cache/uv \
    && chown -R app:app /tmp/anki-builder /var/lib/anki-builder

USER 10001:10001

FROM test-deps AS test-browser-deps

USER root

RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    /app/.venv/bin/python -m playwright install --with-deps chromium \
    && chown -R app:app /ms-playwright /tmp/anki-builder /var/lib/anki-builder

USER 10001:10001

FROM scratch AS test-source

WORKDIR /app

COPY anki_builder_app ./anki_builder_app
COPY scripts ./scripts
COPY tests ./tests
COPY addons ./addons

COPY Dockerfile .dockerignore .python-version ./
COPY .env.example ./
COPY requirements-container*.txt requirements-container*.lock requirements-indextts*.txt ./

FROM test-deps AS test-core

COPY --from=test-source /app/ /app/

USER 10001:10001
VOLUME ["/var/lib/anki-builder"]
CMD ["python", "-m", "anki_builder_app.interfaces.discord.bot"]

FROM test-browser-deps AS test

COPY --from=test-source /app/ /app/

USER 10001:10001
VOLUME ["/var/lib/anki-builder"]
CMD ["sh", "-c", "ruff check anki_builder_app addons tests scripts && mypy && coverage run -m unittest discover -s tests -t . -v && coverage report -m"]

# The standalone study workspace uses its own native Anki dependency lock.
FROM python:3.11-slim-bookworm@${PYTHON_IMAGE_DIGEST} AS local-ui

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/var/lib/anki-builder

WORKDIR /app

COPY anki_builder_app/interfaces/local_ui/requirements.lock ./requirements-local-ui.lock
RUN python -m pip install --no-cache-dir --require-hashes --only-binary :all: -r requirements-local-ui.lock \
    && groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid 10001 --home-dir /var/lib/anki-builder app \
    && install -d -o app -g app /var/lib/anki-builder

COPY anki_builder_app ./anki_builder_app

USER 10001:10001
EXPOSE 8765
CMD ["python", "-m", "anki_builder_app.interfaces.local_ui", "--host", "0.0.0.0", "--data-dir", "/var/lib/anki-builder/collection"]

FROM runtime AS final
