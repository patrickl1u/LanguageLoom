# Testing Policy

Tests should buy confidence in important behavior for the least maintenance and
runtime cost. Raw coverage, test counts, assertion counts, and mock counts are
not quality measures. Coverage is reported to help reviewers find unexamined
risk; no percentage decides whether CI passes.

A useful test has a clear regression story: a realistic defect would make it
fail, and its failure would identify the contract that was broken.

## Select the Risk Before the Test Layer

Use the lowest stable boundary that owns the behavior. Move to a broader layer
only when the behavior depends on wiring or a real protocol that a narrower
test cannot prove.

| Change or risk | Preferred evidence |
| --- | --- |
| Pure rule, validation, state transition, or formatter | Mirrored unit test against the owning public API |
| Persistence, serialization, HTTP adapter, or local process boundary | Focused unit test plus local integration only when the real boundary adds behavior |
| Dependency injection, configuration, package ownership, manifest, or workflow | Structural or integration contract test |
| Browser interaction across client and server | E2E journey for the distinct user-visible contract |
| Real AnkiConnect, runtime gateway, or deployment behavior | Isolated live contract against a disposable service |
| Discord gateway, AnkiWeb sync, external provider, or GPU audio behavior | Explicit validation in isolated staging |
| Deletion, rename, generated output, or behavior-preserving mechanical change | Existing owner tests and architecture/inventory checks; do not invent ceremonial tests |

Do not repeat the same assertion at unit, integration, E2E, and live layers.
Each broader test should prove an additional boundary or failure mode.

The live-Anki job also runs `tests/live/media_sync` with a private, version-matched
Anki sync server. A synthetic card write passes through the real gateway and
durable sync coordinator; a second Anki client downloads the note and exact audio
bytes without `/anki_sync`. The server and its credentials/data exist only in
that disposable test process. This proves the upload protocol, not external
AnkiWeb availability. Its separate fixture image and hash-locked dependencies
live in `tests/live/media_sync`; application, runtime and shared test dependency
locks remain unchanged. See that fixture’s README for regeneration.

Prioritize regressions that can cause:

- data loss, cross-user access, credential exposure, or authorization bypass;
- partial commits, non-atomic publication, broken rollback, unsafe retry, or
  restart-recovery failure;
- incorrect artifact identity, deployment readiness, or fail-open behavior;
- broken user-visible workflows or domain invariants;
- mishandled concurrency, cancellation, deadlines, malformed responses, or
  unavailable external services.

## Design High-Signal Tests

- Exercise observable output, persisted state, emitted requests, and required
  absence of side effects. Assert internal call order or call counts only when
  that interaction is itself the contract.
- Run real domain and application code. Put fakes at external ports such as
  AnkiConnect, Discord, HTTP, clocks, and model providers instead of mocking the
  unit under test. Temporary files and isolated SQLite databases are
  appropriate in a unit test when persistence is that component's direct
  contract.
- For a bug fix, make the regression test reproduce the broken condition and
  verify the corrected outcome. Where practical, confirm it would fail if the
  targeted condition were temporarily reverted.
- Cover the meaningful happy path and the dangerous failure path. Do not add a
  separate test merely to execute every defensive line.
- Keep tests deterministic and independent. Inject clocks, identifiers,
  randomness, and services; use temporary directories and isolated databases.
- Do not use external or uncontrolled network access in unit or integration
  tests. Bounded loopback servers are appropriate when a local protocol is the
  contract. Avoid real sleeps; use events, barriers, injected time, or bounded
  polling. A bounded wall-clock wait is appropriate only when timing is the
  contract. Thread, task, and process tests must also prove cleanup.
- Use `subTest` for the same contract over a small input table. Split unrelated
  behavior so one failure still explains what broke.
- Keep a unit file aligned with its mirrored production owner. When touching a
  test file that has accumulated scenarios for several owners, move new or
  changed scenarios to the owning module instead of growing the mixed file.
- Prefer small explicit fixtures. Do not reproduce the production algorithm in
  test code to calculate the expected answer.

## Work Efficiently

Run the nearest owner test while iterating. Use the complete offline suite
when crossing multiple application boundaries. See the [test suite guide](../../tests/README.md)
for setup and discovery commands. Coverage reports help identify missed
behavior and serve as a review signal.

Use disposable profiles and temporary directories for integration tests.
Keep live provider checks opt-in, and record which external contracts ran.
