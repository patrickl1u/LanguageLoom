# Agent Instructions

Read AGENTS.local.md if it exists. Keep it local.

## Contributions

- Associate changes with a ticket and use the ticket tag in the branch name, commit messages, and pull request title.
- Start from the current target branch and open a pull request for review. Preserve unrelated worktree changes and published commit history.
- Bump the version for each pull request and keep the project metadata, lockfile, and changelog in sync.
- Keep credentials and real Discord IDs in local configuration. Use synthetic values in tests and leave credentials and routing IDs blank in tracked examples.

## Python and tests

- Use Python 3.11 and this checkout's environment. Run `uv sync --locked --python 3.11` before testing.
- Keep unit tests under `tests/unit/` in paths that mirror the code they exercise. Follow the [testing policy](docs/development/testing-policy.md) and run the affected owner tests while iterating.
- Test observable behavior with real application code and deterministic fakes at external ports. Keep credentials and live service calls out of offline tests.

## Design and documentation

- Use the existing dependency injection graph. Read environment variables at configuration or bootstrap boundaries and pass explicit dependencies to providers.
- Preserve existing behavior outside the requested change. Keep corpus evidence, model review, card templates, and Anki persistence separate.
- Follow the [UI guidelines](docs/development/ui-guidelines.md) for user-facing changes. Update the nearest relevant documentation and verify its links.
- Preserve existing line endings and avoid unrelated formatting changes.
