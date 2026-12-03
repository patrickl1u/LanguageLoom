# Anki Builder

Anki Builder adds, edits, reviews, and organizes language-learning cards. It
includes a standalone Anki study workspace, a Discord integration, and a web
interface for managing study profiles.

A special thank you to https://github.com/Eurypema for his domain expertise in 
language and his work on the initial proof of concept.

## Run the local study workspace

With Docker and the Compose plugin installed, run this from the repository root.

```bash
docker compose up --build --wait
```

Open <http://127.0.0.1:8765> and choose **Local sample**. The workspace starts
with synthetic cards and saves your collection in a Docker volume. It needs no
Discord or AnkiWeb credentials. See the [Compose guide](docs/development/setup.md#run-with-docker-compose)
for changing the port and managing your collection.

### Run with Python instead

Install Python 3.11 and uv, then run these commands from the repository root.

```bash
uv sync --locked --python 3.11 --only-group dev --inexact
uv pip install --python .venv/bin/python --require-hashes \
  -r anki_builder_app/interfaces/local_ui/requirements.lock
.venv/bin/python -m anki_builder_app.interfaces.local_ui
```

Open <http://127.0.0.1:8765> and choose **Local sample**. See the
[local study guide](docs/development/local-ui.md) for deck management and review
controls.

## Develop and configure

- [Local setup and runtime configuration](docs/development/setup.md)
- [Discord Activity setup](docs/development/discord-activity.md)
- [Architecture and documentation index](docs/README.md)
- [Test suites](tests/README.md)

Copy `.env.example` to `.env` for optional runtime settings. Discord routing
and credentials, external services, and optional data bundles are configured
by the operator.


