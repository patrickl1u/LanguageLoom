# Test Suites

Use Python 3.11 and the [local setup instructions](../docs/development/setup.md).
Run tests from the repository root. Begin with the test that owns the behavior
you changed.

```bash
.venv/bin/python -m unittest tests.unit.configuration.test_runtime -v
.venv/bin/python -m unittest discover -s tests -t . -v
.venv/bin/ruff check anki_builder_app addons scripts tests
.venv/bin/mypy
```

Install the [local study UI dependencies](../docs/development/local-ui.md#small-installation)
for native Anki tests. Install both browsers for full discovery with
`.venv/bin/python -m playwright install chromium webkit`. The offline suite
uses synthetic collections, Discord identities, and external service fakes.

Check coverage with `.venv/bin/coverage run -m unittest discover -s tests -t .`
and `.venv/bin/coverage report -m`. Use coverage to find untested behavior and
follow the [testing policy](../docs/development/testing-policy.md).

Live AnkiConnect and media-sync contracts are opt-in. Use disposable fixtures
and the [media-sync test instructions](live/media_sync/README.md).
