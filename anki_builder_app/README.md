# Application package guide

This package exposes deck-building behavior through direct domain modules.
Reusable implementation code is split by responsibility instead of grouped under
a facade or generic libraries folder.

Use this guide to locate a subsystem and understand its dependency boundaries.
The [architecture overview](../docs/architecture/current.md) traces a request;
the [package reference](../docs/architecture/package-reference.md) lists the
current owners in detail.

## Layout

- `libs/anki_connect/`: AnkiConnect facade, fake client, repository, and Anki integration models.
- `deck_content/`: card-domain models, schema, formatting, templates, candidate, and sense-split helpers.
- `languages/chinese/`: OpenCC wrappers, pinyin, tone parsing, CJK formatting, and text normalization.
- `audio/`: audio conversion, synthesis engines, and Chinese audio orchestration.
- `content/`: dictionaries, corpora, example, image, LLM, translation, and the
  pure Auto-Split recommendation policy.
- `users/`: canonical app-user, external-identity, Anki-account, and runtime
  models, physical Anki profile-name policy, repositories, and versioned SQLite
  schema.
- `registration/`: immutable registration-instance/session configuration,
  session models, persistence port and SQLite adapter, and reset-before-release
  lifecycle orchestration.
- `user_onboarding/`: immutable onboarding process configuration, application
  orchestration, ports, and SQLite persistence for approved account setup.
- `study_targets/`: target model, persistence port and SQLite adapter, lifecycle,
  immutable language-default catalog, physical provisioning, and
  disposable-state cleanup.
- `persistence/`: shared SQLite primitives and bootstrap plus the canonical
  cross-repository unit of work.
- `observability/`: audit write contracts and an append-only SQLite sink plus
  structured provider-event contracts and JSON stdout diagnostics.
- `concurrency/`: immutable blocking-work capacity configuration and bounded
  thread-pool execution for synchronous provider work offloaded by asynchronous
  interfaces.
- `external/`: shared timeout and typed failure contracts, dependency-neutral
  HTTP request/response/byte-stream ports, and the requests-backed adapter.
- `configuration/`: centralized environment parsing, typed runtime path policy,
  and `AppConfig` assembly used by bootstrap entrypoints before Dishka
  composition. `AppConfig` carries immutable configuration values owned by
  their packages.
- `composition/`: canonical Dishka composition root and subsystem providers for
  app bootstrapping.
- `interfaces/discord/`: immutable Discord process configuration, bot
  entrypoint, command/message handlers, and Discord workflows.
- `interfaces/web/`: immutable web adapter configuration and the production
  FastAPI surface.

Web session database work uses the bounded blocking executor; public static
assets and health probes do not create sessions. Capacity/database contention
returns a retryable response without bypassing session checks. Image uploads
are size-bounded and content-addressed. Translator reloads use the active
profile's language; transcript persistence is scoped to session/user/profile
and restores CSRF fields only from the current page, never browser storage.

The root `__init__.py` is the only Python file directly under `anki_builder_app/`.
New production modules belong in an owning package with mirrored unit tests;
do not add root modules or compatibility re-exports. See the
[composition reference](../docs/architecture/composition.md#configuration-and-package-ownership)
for configuration, provider and package-boundary rules.

## Applied Patterns

These are applied where they reduce coupling without changing public behavior:

- Dependency Injection: `composition/container.py` requires a complete
  `AppConfig` and is the public container entrypoint. Focused provider modules
  own shared app, practice, audio, card-workflow, content, profile, registry,
  and web wiring.
- Request Scope: Discord commands and callback providers open a fresh request
  scope around a `DiscordRequestContext` and resolved `StudyProfile`.
- Facade: `audio/facade.py` hides the TTS subsystem behind `AudioSynthesisFacade`.
- Repository: `AnkiNoteRepository` is the workflow-facing Anki interface and is
  constructed per profile.
- Repositories and Unit of Work: narrow SQLite identity, runtime, and account
  adapters live under `users/`; the target adapter lives with its model and port
  under `study_targets/`. `SqliteCanonicalUnitOfWorkFactory` lives under
  `persistence/` and coordinates atomic multi-repository mutations after
  `RuntimeDatabase` applies versioned migrations. Canonical Anki accounts
  include registration payloads and sync result state; retired Discord-keyed
  tables are migration input only.
- Event Sinks and Stores: application services depend on `AuditEventSink` and
  `ProviderEventSink`. Composition owns the process-wide
  `SqliteAuditEventStore` and `JsonStdoutProviderEventSink`. The audit store is
  append-only and exposes no production read API; the canonical unit of work
  creates a transaction-scoped sink so domain mutations and their durable audit
  events commit or roll back together.
- Queue Repository: `SqliteAnkiUserSyncQueueRepository` stores canonical
  app-user ownership and relies on the versioned user-schema migrations; it
  does not create schemas or persist Discord ids at runtime.
- Registration Repository: browser registration sessions use canonical
  app-user ownership. Application and interface code depend on the
  `RegistrationRepository` port; composition explicitly seeds the
  `SqliteRegistrationRepository` with configured VNC instances in quarantine.
  The adapter persists reservation and cleanup leases and releases an instance
  only after a serialized gateway reset succeeds. It leaves all schema creation
  and legacy ownership migration to the user migration runner.
- Application Port and Adapter: callers depend on the
  `StudyProfileRepository` port; `CanonicalStudyProfileRepository` maps and
  coordinates canonical identities and accounts with study targets into
  request-scoped `StudyProfile` values. Profile mutations use the canonical
  unit of work so identity, account, target, and selection changes commit or
  roll back together. The adapter does not write the legacy profile tables.
- Application Policy and Adapter: lifecycle, administration, onboarding, and
  web workflows receive the same app-scoped `StudyTargetDefaults` through
  explicit dependencies; only configuration bootstrap calls its canonical
  factory. The filesystem adapter is constructed only by composition and is
  reused by target and user deletion after canonical persistence commits.
  Target deletion resolves identity, ownership, selection, replacement, and
  audit state inside one canonical unit of work before invoking cleanup.
- Repository and Null Object: `JsonImageMapRepository` and `NullImageMapRepository` keep empty image maps optional.
- Strategy: `TatoebaExampleProvider` implements the generic `ExampleProvider`
  boundary, while indexed corpus lookups implement `CorpusExampleLookupProvider`.
  Live add/edit source ordering is owned by the injected workflow registries.
- Policy Core: `content/auto_split/` owns immutable recommendation contracts,
  versioned sense identities, local eligibility, deterministic ranking and
  quality gates, strict reviewer schemas, and proposal validation. Its package
  root is docstring-only. The same package owns the read-only provider runtime:
  direct release-aware corpus lookup, a verified local-only HanLP adapter, the
  pinned transport-neutral Ollama review sequence, bounded profile caches, and
  thread-free same-key coordination. Dishka injects every runtime dependency;
  the policy and provider own no Discord or Anki write boundary, and disabled
  or unattested requests perform no runtime I/O.
- Confirmation Review: `deck_content/workflows/auto_split_review.py` maps every
  visible sense into an immutable active or needs-review disposition. Discord
  shows exact examples, canonical corpus provenance, and fixed unmatched
  reasons. The user must select a retained candidate, explicitly suspend, or
  omit every unresolved sense before `Review Cards & Save` opens the final card
  preview. An active sense can use `Change Example` to review ordinary example
  alternatives or enter a custom sentence without changing its siblings. The
  replacement remains explicitly manual and unconfirmed. Only `Confirm & Save
  Auto-Split` can claim that exact revision for a journaled write; manual mode
  clears the recommendation without writing. Sense menus label every option
  with state, POS, number, and definition, and retain a bounded summary of all
  selected definitions across closed and paginated menus.
- Evidence Gate: `scripts.evaluate_auto_split_policy` replays reviewed controls
  through the production policy, and
  `scripts.verify_auto_split_policy_evidence` reproduces the content-free
  report under `docs/evidence/auto_split/` without network access. Read the
  tracked evidence for the exact current
  source, run/attempt, reviewed provenance, outcomes, scope and timings. The
  original measured artifact and historical manifest remain immutable; a
  narrative summary or green UI test does not replace their verifier.


The live add/edit workflows receive request-scoped example providers through
Dishka. Indexed corpus and Tatoeba providers carry profile/template/language
log context, and Tatoeba requires an explicit profile/template/language cache
scope. Avoid adding module-level example-provider factories in workflow code.

The old `libraries/` package and monolithic builder facade were removed. Use the
named top-level packages directly.

For new Discord slash commands, follow
`interfaces/discord/commands/README.md` and the closest existing thin command
adapter with its mirrored unit test.

## Runtime Notes

Normal imports do not preload the TTS model. Resolve or construct
`AudioSynthesisFacade` and call `warm_up()` explicitly when startup should
preload IndexTTS2.
