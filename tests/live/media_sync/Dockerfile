ARG TEST_IMAGE
FROM ${TEST_IMAGE}
USER root
COPY requirements.lock /tmp/media-sync-requirements.lock
RUN uv pip install --no-config --no-build-isolation --require-hashes --only-binary :all: --python /app/.venv/bin/python -r /tmp/media-sync-requirements.lock
USER 10001:10001
