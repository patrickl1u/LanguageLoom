# Package and operational-script reference

Use this map to locate the module that owns a behavior. Paths below are relative to `anki_builder_app/`, except the repository-root `scripts/` package. Start with the [architecture overview](current.md) for the request flow, or the agent context map for a task-specific selection.

## Configuration and composition

Configuration reads environment values once; composition connects the resulting
settings and services. Workflow code receives dependencies from those owners.

- `configuration/` is the sole environment reader. It assembles typed
  `AppConfig` values and owns the shared runtime filesystem policy in `paths.py`.
  Startup entrypoints load a complete configuration before constructing Dishka's
  container. `AppConfig` carries immutable values from the owning packages,
  including registration, web, onboarding, and the catalog made by the
  `study_targets/` default factory. Workflows receive those objects and projected
  runtime values through providers; they do not read the environment.

- `composition/` exposes the Dishka container factory, which requires a complete
  `AppConfig`. Its subsystem providers construct profiles, repositories,
  language packs, templates, content, audio, practice, administration, web
  services, and Discord workflows. `auto_split_provider` owns app-scoped
  recommendation adapters and request-scoped profile/context projection, using
  `CorpusServiceClient` directly. `practice_provider` owns the entire practice
  dependency graph separately from `AppProvider`.

## Interface adapters

Adapters translate Discord, web, or onboarding input into application calls and
render the result. They retain interface state; application services own the
underlying behavior.

- `interfaces/discord/`: immutable process identity/readiness configuration,
  bot entrypoint, command and message handlers, Discord payloads, interactive
  views/modals, ownership checks, and request-scope callback gateways.
  `edit_callbacks/` resolves narrow request-scoped editing
  capabilities, `edit_sessions/` owns one shared bounded store plus atomic
  transition services (including Auto-Split provenance/confirmation claims),
  and selective-add and rebuild interactions are split by workflow stage.

- `interfaces/web/`: immutable web process configuration plus the FastAPI
  production surface, registration, sync queue, audited server-side acting-user
  sessions, and study-target selectors. The root `routes` module composes
  feature routers; `registration_routes` owns the complete registration
  HTTP/WebSocket lifecycle and `admin/` separates user, target, settings,
  acting-user, onboarding, account, and sync transports.
  `add_routes` owns
  profile-scoped card creation, `translation_routes` owns translation,
  pronunciation, and generated preview responses, and `profile_routes` owns
  profile navigation, creation, and selection. `browse_routes` owns deck
  selection, filtering, sorting, pagination, statistics, and note previews;
  `note_routes` owns target-verified note editing, audio/image regeneration,
  rebuild preview/confirm operations, and Anki media delivery.
  `note_presentation` is their shared field and audio projection boundary.
  `status_routes` owns active-target status checks and effective-user sync
  enqueueing, leaving the root `routes` module as composition only.
  `media_tokens` provides bounded, expiring opaque references for generated and
  Anki-hosted media, while `rebuild_previews` owns the bounded preview lifecycle
  and media cleanup.
  `profile_resolution` enforces target ownership and uses the injected
  study-target catalog when it creates language profiles and profile-scoped
  workflow contexts. `page_context` uses that same catalog for forms and
  navigation, owns operational target options and active context, and
  `account_operations` owns
  profile-scoped account operations, and `responses` provides shared response
  policy without router-to-router imports.

- `interfaces/onboarding/`: separate capability-authenticated Tailnet setup
  application. It owns initial language selection, isolated AnkiWeb
  registration, VNC proxying, and sync retry. Its language choices come from
  the injected study-target catalog, and it intentionally exposes no operator
  or collection-browsing routes.

## Application lifecycles

- `administration/`: typed trusted-operator application services for acting-user
  state, audit recording, identity migration, onboarding decisions, settings
  transfer, sync operations, target lifecycle, and user lifecycle. Web
  administration routes perform transport validation and map these service
  results to responses. Settings import resolves omitted profile values through
  the injected study-target catalog.

- `user_onboarding/`: immutable onboarding process configuration, models,
  ports, SQLite persistence, and application orchestration. The service resolves
  an injected language default and passes that typed value to persistence;
  exact account-envelope validation, mutation and sync fences, account, target,
  onboarding state, and initial sync enqueue commit atomically.

- `user_sync/`: durable queue models and persistence, enqueue workflow,
  account-sync behavior, worker, and background runner.

## Shared services and persistence

These packages provide concurrency limits, external calls, diagnostics, and
transactions shared across features. Their interfaces keep those responsibilities
out of Discord and web handlers.

- `concurrency/`: immutable blocking-work capacity plus bounded, non-blocking
  admission to the thread pool used for synchronous provider work offloaded by
  asynchronous interfaces. Configuration bootstrap parses the environment into
  that value; bot and web own executor installation and shutdown at their
  runtime boundaries.

- `external/`: shared timeout, cancellation, and typed failure contracts plus
  dependency-neutral HTTP request, buffered-response, and context-managed byte
  stream ports. The requests-backed adapter owns response closure and transport
  exception classification; domain consumers do not import `requests` types.
  Callers import owning modules directly; the package root does not re-export
  compatibility APIs.

- `observability/`: immutable audit and provider-event contexts plus injected
  sink contracts. `SqliteAuditEventStore` is an append-only sink with no
  production read API and participates in the canonical unit-of-work
  transaction; `JsonStdoutProviderEventSink` emits provider timing and routing
  diagnostics.
  Application services depend on sink contracts, while composition owns the
  process-wide concrete adapters.

- `persistence/`: shared SQLite migration primitives and bootstrap plus the
  canonical cross-repository unit of work. The SQLite implementation composes
  identity, runtime, account, target, sync, onboarding, mutation-outcome, and
  audit event sinks into one transaction.

## Identity and study targets

Use these owners for the persisted identities and the request's selected target.
The [identity reference](users-and-profiles.md#identity-and-target-selection)
explains how the objects relate before listing their implementation details.

- `users/`: canonical user, identity, runtime, and account models; deterministic
  physical Anki profile names; schema and validated runtime-database access;
  and narrow identity/runtime/account repositories. Application services depend
  on ports; interface adapters cannot import these concrete SQLite owners or
  migration helpers.

- `registration/`: immutable instance/session configuration,
  isolated-registration models, application repository port, SQLite
  state-machine adapter, reset-before-release lifecycle orchestration,
  session-token cookie encoding, and runtime-operation construction.
  Composition alone constructs and explicitly seeds the concrete SQLite
  adapter; Discord, onboarding HTTP, and admin HTTP adapters depend on the port
  and owning application services directly.

- `study_profiles/`: profile models, configured defaults, language policy,
  stable identifiers, canonical target-to-profile projection, the application
  repository port and canonical user/account/target adapter, and request-context
  resolution. Composition alone constructs the adapter; its mutations run
  through the canonical unit of work, while workflows and interfaces
  depend on the port and import each owning module directly.

- `study_targets/`: the canonical target model, persistence and runtime-cleanup
  ports, row projection and SQLite adapter, lifecycle orchestration, immutable
  language-default values and catalog plus its bootstrap-only default factory,
  physical Anki deck/note-type provisioning, and the filesystem adapter for
  disposable runtime state. Target deletion rechecks
  identity, ownership, current selection, and any replacement in one canonical
  unit of work. Target and user deletion commit canonical persistence before
  invoking the shared best-effort cleanup boundary. Lifecycle and administration
  depend on ports; composition shares the catalog from `AppConfig` and alone
  constructs the filesystem cleanup adapter.

## Cards, content, and practice

- `libs/anki_connect/`: AnkiConnect facade, fake client, repository, and Anki
  integration models.

- `deck_content/`: card-domain models, schema, formatting, templates, canonical
  Anki note-type definitions, candidate helpers, sense-split helpers, and
  interface-neutral add, selective add, lookup, edit, status, and rebuild
  workflows. `workflows/editing/` divides note query and mutation, definition,
  example, word-audio, sentence-audio, and rebuild capabilities.
  `workflows/auto_split_review.py` owns the proposal-to-editable-selection
  projection and has no Anki dependency.

- `languages/`: the direct audio-adapter registry plus complete Chinese and
  Japanese packs, analysis, sources, operations, audio, formatting, and
  normalization. The entire package is strict-mypy checked.

- `audio/`: audio conversion, synthesis engines, and Chinese audio
  orchestration.

- `content/`: dictionaries, corpora, examples, images, LLM, translation, and
  Auto-Split policy services. `content/auto_split/` owns confirmation-only
  recommendation contracts, pure policy, verified HanLP and pinned Ollama
  adapters, bounded outcome caching, and read-only orchestration. It has no
  interface, repository, or Anki write dependency.
  `content/llm/sense_fallback/` separates domain models and ports,
  prompts, parsing, caching, model adaptation, and orchestration.
  `content/learning_corpora/` owns pinned teaching-source readers, immutable
  manual lookup data and quality-bounded preferences. Only the manual card
  example provider injects it; it does not change Auto-Split's shared sources.

- `practice/`: framework-neutral exercise models and application ports, injected
  Anki/corpus/LLM/audio/SQLite adapters, and Discord presentation. The complete
  package is strict-mypy checked.

## Operational scripts

First-party maintenance and diagnostic commands live in the explicit `scripts`
package. They run from the repository root with
`python -m scripts.<module>`, import the shared workspace root from the package,
and never modify `sys.path`. Tracked PowerShell and deployment callers use the
same entrypoint contract, and Ruff plus the architecture boundary tests enforce
it.

- `scripts/`: module-based maintenance, audit, diagnostic, corpus, and repair
  entry points with mirrored unit tests and no import-path bootstrapping. The
  Auto-Split HanLP provisioner owns bounded archive retrieval, exact artifact
  verification, and atomic publication into operator-mounted storage.

## Related reading

The [script catalog](../../scripts/README.md) lists maintained command entrypoints and their purposes.

Return to the [architecture overview](current.md).
