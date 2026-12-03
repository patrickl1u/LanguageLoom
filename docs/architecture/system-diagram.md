# System Architecture Diagram

Start with the [architecture overview](current.md) for a written explanation.
Use [runtime isolation](runtime-isolation.md) for the ownership and health
contracts, or [composition](composition.md) for the code dependency boundaries
shown below.

## Runtime Components

The application resolves incoming actions to study profiles and uses those
profiles to scope data and providers.

```mermaid
flowchart LR
    Discord[Discord bot] --> Profiles[Study profiles]
    Web[Web interface] --> Profiles
    Profiles --> Workflows[Card and study workflows]
    Workflows --> Gateway[Anki runtime gateway]
    Workflows --> Providers[Language, corpus, and speech providers]
    Gateway --> Collections[Anki collections]
    Study[Standalone study workspace] --> Local[Local Anki collection]
```

## Code Dependency Direction

```mermaid
flowchart LR
    bootstrap[Entrypoints and AppConfig]
    composition[composition providers and Dishka container]
    interfaces[Discord, admin web, onboarding, and HTTP gateway adapters]
    application[Application workflows and focused services]
    domain[Domain models and ports]
    infrastructure[SQLite, AnkiConnect, HTTP, corpus, LLM, and audio adapters]

    bootstrap --> composition
    composition -.->|injects| interfaces
    composition -.->|binds ports to adapters| infrastructure
    interfaces --> application
    application --> domain
    infrastructure --> domain
```

Environment variables are read at bootstrap into `AppConfig`. Workflow code
receives explicit dependencies and does not construct repositories, parse
environment variables, or call AnkiConnect directly. Infrastructure implements
domain and application ports; domain code does not import interface or
infrastructure packages.

See [Runtime Workflow Diagrams](workflow-diagrams.md) for the onboarding,
registration, multi-user gateway, and add-card pipelines,
[architecture topics](current.md#choose-the-detail-you-need) for behavioral details, and
[local setup](../development/setup.md) for operational commands.
