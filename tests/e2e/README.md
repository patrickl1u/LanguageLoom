# E2E Tests

The active E2E suite covers browser-level FastAPI administration flows under
`web/`, capability-authenticated end-user setup under `onboarding/`, and the
browser Anki client under `local_ui/`.

Install Playwright's browser binary before running locally:

```bash
.venv/bin/python -m playwright install chromium webkit
.venv/bin/python -m unittest discover -s tests/e2e -t . -v
```

The tests start temporary uvicorn servers with temp runtime state,
`ANKI_DRY_RUN=true`, sync queue disabled, and fake Anki registration behavior.
The onboarding browser flow redeems a real one-use claim, selects a language,
starts an isolated registration session, and verifies the shared mobile VNC
keyboard surface. Tests must not require live Discord, Anki Desktop, AnkiWeb,
or external services.

`web/test_vnc_keyboard.py` exercises the real keyboard controller, registration
client and stylesheet with a fake RFB connection. It independently changes the
visual viewport's dimensions and offsets to cover native-keyboard obstruction,
compact controls below VNC, focus/scroll restoration, connection reuse and input
forwarding. Its default engine is Chromium, matching browser CI. These simulated
events do not establish native iOS Safari keyboard behavior; retain a real-device
check before marking that issue device-verified. Screenshot output uses only
synthetic display content through `ANKI_BUILDER_E2E_SCREENSHOT_DIR`.

For the browser Anki client, install its pinned dependencies and run the suite:

```sh
uv pip install --python .venv/bin/python --require-hashes -r anki_builder_app/interfaces/local_ui/requirements.lock
.venv/bin/python -m unittest discover -s tests/e2e/local_ui -t . -v
```

The suite runs the browser against a local app server and temporary native Anki
collections. It covers deck and note management, review and progress, lesson
scope and card navigation, audio, settings, and desktop and mobile layouts. The
Discord fixture drives the bundled SDK through a signed proxy and an OAuth
double, including personal review in a sandboxed iframe. Speech uses a
deterministic port or browser speech double. PR CI uses a separate pinned Anki
dependency target to run the local UI unit tests and the Playwright suite with
Chromium and WebKit. The unit suite covers proxy admission, account isolation,
and native review persistence.
