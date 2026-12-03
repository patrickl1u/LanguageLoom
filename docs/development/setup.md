# Local Setup

## Run with Docker Compose

With Docker and the Compose plugin installed, start the standalone study
workspace from the repository root.

```bash
docker compose up --build --wait
docker compose ps
```

Open <http://127.0.0.1:8765>. Compose publishes the study workspace on the
host loopback interface. If port 8765 is in use, run
`ANKI_BUILDER_PORT=8766 docker compose up --build --wait` and open
<http://127.0.0.1:8766>.

The `study-data` named volume stores the collection and media across container
recreation. `docker compose down` stops the workspace and keeps the volume.
Removing the volume erases the collection it contains.

This setup runs the local study workspace with its bundled sample cards.
For the Discord bot and other integrations, see
[Runtime settings](#runtime-settings) below.

## Run with Python

Use Python 3.11, Git, and uv. From the repository root, install the locked
dependencies.

```bash
uv sync --locked --python 3.11
.venv/bin/python -m unittest tests.unit.configuration.test_runtime -v
.venv/bin/ruff check anki_builder_app addons scripts tests
.venv/bin/mypy
```

For tests or local runs that use the native Anki study workspace, install its
[small dependency lock](local-ui.md#small-installation). The [test suite
guide](../../tests/README.md) covers browser dependencies and wider discovery.

## Runtime settings

Copy `.env.example` to `.env` and fill only the settings for the services you
intend to use. The application also accepts environment variables. Use
`ANKI_BUILDER_ENV_FILE` to choose a particular dotenv file for the bot. Keep
real credentials, Discord IDs, and local Anki collections outside version control.

The Discord bot reads `DISCORD_BOT_TOKEN`, optionally checks its account
against `DISCORD_BOT_USER_ID`, and uses `DISCORD_GUILD_ID` for guild-scoped
commands. Configure AnkiConnect and the account gateway for deck operations.
Run the configured bot with `.venv/bin/python -m anki_builder_app.interfaces.discord.bot`.
Use a disposable Discord application and Anki profile for development.
The [Anki Builder add-on](../../addons/anki-builder-sync-addon/) provides the
sync and native study actions on the AnkiConnect host. Install it alongside
a compatible AnkiConnect add-on before using those workflows.

Configure registration desktops with `ANKI_REGISTRATION_INSTANCES_JSON` or
set both `ANKI_REGISTRATION_ANKI_CONNECT_URL` and `ANKI_REGISTRATION_VNC_HOST`
for a single desktop.

For guarded profile recovery, set `ANKI_PROFILE_RECOVERY_DESTINATION_RUNTIME_ID`
to the ID of a dedicated Anki runtime in your deployment. Pass that same ID as
`--destination-runtime-id` when running the recovery command. When resuming an
existing recovery, use the destination ID recorded in its authorization.

Set `LEARNING_CORPUS_BUNDLE_DIR` to a directory containing an authorized
`sentences.sqlite3.gz` and its `sentences.manifest.json` to enable the optional
manual Chinese learning corpus. See the [corpus preparation guide](../../anki_builder_app/content/learning_corpora/resources/README.md).
Other example sources remain available without this bundle.

For local IndexTTS, configure the worker, install your model checkpoints, and
set `REFERENCE_WAV` to your own recording. See [external inference clients](external-inference.md)
for remote options. The three bundled Edge previews play without a speech server.

## Container builds

The Dockerfile includes a CPU application target named `app`, a `test`
target with Chromium, and a `final` runtime target. Supply environment files
and optional data as runtime inputs. Keep private configuration, keys, and
collections outside the application source directory. Build release images
from the clean source archive so local files cannot enter the build context.
See the [script catalog](../../scripts/README.md) for the lock regeneration
command.
