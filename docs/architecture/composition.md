# Application composition and dependency boundaries

Commands and web routes receive the services they need from a shared construction layer. That layer resolves the request's study profile and uses Dishka, the dependency-injection library, to create services and manage their lifetimes. Read this page when changing application startup or how services connect; use the [package reference](package-reference.md) to locate an implementation.

## Request composition

For each Discord command or message, the application resolves a `StudyProfile`.
Dishka uses that profile to supply the active AnkiConnect repository,
`LanguagePack`, `CardTemplate`, content providers, audio facade, media paths,
and caches. A **request scope** keeps dependencies together for that request's
lifetime; commands do not build a competing set of services.

## Configuration and package ownership

Application startup belongs to `anki_builder_app/composition/`. Startup
entrypoints load one complete `AppConfig` and pass it to
`create_app_container(app_config)`. The container neither reads environment
variables nor accepts partial configuration. The old `anki_builder_app/di`
package no longer exists; do not recreate it as a compatibility wrapper.

Strict mypy checks cover centralized configuration and the language defaults
owned by study targets. Frozen configuration models implement the read-only
audio, example-source, and language-support protocols directly, without mutable
adapters or casts.

Architecture boundary tests enforce the exact list of Python files directly
under `anki_builder_app/`; that list may shrink but cannot grow. Only the package
marker remains there. Put new modules in the package that owns their behavior.

Registration, study profiles, study targets, observability, concurrency, shared
external-call contracts, neutral HTTP ports, and centralized configuration each
have a dedicated package. `users/profile_names.py` owns physical Anki account
profile naming. The requests-backed adapter stays inside `external/`, exposing
only immutable responses or context-managed byte streams to providers.
When moving ownership, update direct imports and tests instead of adding
compatibility re-exports.

## Type checking and adapter boundaries

Mypy checks the complete application with normal first-party import traversal
and no application exclusions. Ruff checks first-party application, test, and
maintained script code with Pyflakes, selected pycodestyle rules, and Bugbear.
The Discord edit adapter opens fresh request scopes through narrow query,
mutation, definition, example, word-audio, sentence-audio, and rebuild gateways;
it does not own or dispatch through a broad edit runtime.

## Web request scopes

FastAPI HTTP and WebSocket scopes are created by Dishka middleware. A typed
`WebRequestDependencies` boundary resolves configuration, canonical users,
profiles, registration, operator sessions, sync services, and the parent
workflow container. Web routes do not retrieve services from `app.state`;
application state retains only Dishka's container for request-scope middleware
and lifecycle ownership. The complete first-party Python web surface and
registration package, including the application factory, session middleware,
registration persistence, and feature routers, are covered by the strict mypy
gate.

## Practice composition

Practice composition is isolated in `PracticeProvider`; `AppProvider` does not
own practice wiring.

Practice follows the same explicit boundary direction. Its framework-neutral
domain and application ports are implemented by injected Anki, SQLite, corpus,
LLM, and audio adapters. `PracticeService`, reading generation, and practice TTS
require their activity-log, passage-cache, and audio-facade dependencies at
construction. Discord resolves `PracticeDiscordRuntime` from the bot-owned
container and does not silently construct services or substitute text packs
when that boundary is missing.
Practice reads that need current progress first acquire exclusive access to the
user's Anki runtime. Before synchronizing, they recheck active leases, unresolved
mutation intents, and unfinished mutation recovery together in one authoritative
database transaction. Stale-progress mode may tolerate a transport failure; it
still respects these persisted ownership and recovery checks.

## Related reading

See the [dependency diagram](system-diagram.md#code-dependency-direction) and [runtime ownership](runtime-isolation.md) for the boundaries that composition connects.

Return to the [architecture overview](current.md).
