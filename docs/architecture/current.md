# Current Architecture

Anki Builder builds and manages Anki cards through Discord and a web interface for trusted operators. A study target tells it which language, deck, and note type to use. Before accessing an Anki collection, the application checks who owns that target and account. A separate onboarding application prepares a user's account and initial target.

This overview explains how the parts fit together. The focused references below retain the detailed contracts. They describe the committed architecture; use the [local setup](../development/setup.md) for operational procedures and runtime evidence.

## Follow a request

```text
Discord or web input
  → resolve the study profile and applicable access policy
  → inject the profile's services
  → run the card, translation, or practice workflow
  → for Anki operations, enter an owned gateway session
  → return the result and any synchronization outcome
```

The application turns the selected target into a `StudyProfile`: the settings a workflow uses to choose services, content providers, and media paths. **Composition** means constructing and connecting those dependencies. Commands receive them rather than constructing their own providers. The target identifies the language, deck, and model; collection access also requires the matching persisted user and account.

The gateway owns profile loading, serialized Anki access, and unloading for a runtime. Previewing or translating does not itself authorize a write. A committed card change and its later synchronization result are recorded separately, so a sync failure cannot safely be treated as permission to replay the write.

### Example: add a card to one of two study targets

Suppose a registered user has a Chinese target and a Japanese target. Each selects its own deck and note type within the user's Anki collection. This example follows a reviewed Discord Add Cards request; other workflows have their own confirmation rules.

1. **Choose the destination.** The request selects the Chinese target. Its `StudyProfile` supplies Chinese templates and providers; the Japanese target remains a separate choice.
2. **Check access.** The application checks the effective user's ownership and the applicable access policy. A target name or physical Anki profile name alone grants no access.
3. **Prepare and review.** Providers supply content for the preview. The user reviews the proposed cards and confirms the save. Changing the preview does not itself write to Anki.
4. **Own the write session.** The gateway validates the complete user/account/profile/target binding and serializes access to that runtime. The workflow rechecks the current state before writing. When `ANKI_SYNC_AFTER_WRITE` is enabled, collection sync must also succeed before the mutation begins. Earlier preview reads also use authorized sessions when they need Anki data.
5. **Record the write, then its sync outcome.** The card workflow writes to the Chinese target's deck and records the committed result. With that same sync flag enabled, it then attempts collection sync. If this later sync fails, the card may already be saved locally: recovery follows the recorded outcome rather than blindly repeating the write.

The [identity reference](users-and-profiles.md#identity-and-target-selection) explains the objects in this example. [Card workflows](card-workflows.md) and [write/sync outcomes](onboarding-and-sync.md#committed-writes-and-post-write-recovery) retain the exact save and recovery rules.

## Choose the detail you need

| Question | Reference |
| --- | --- |
| Where are services constructed, and which direction may dependencies point? | [Application composition](composition.md) |
| How do users, accounts, targets, and preferences relate? | [Users and study profiles](users-and-profiles.md) |
| Who may access a collection, and how is concurrent work controlled? | [Runtime isolation and ownership](runtime-isolation.md) |
| How do registration, synchronization, and recovery progress? | [Onboarding and sync](onboarding-and-sync.md) |
| How are cards created, edited, rebuilt, browsed, and translated? | [Card workflows](card-workflows.md) |
| Who owns corpus, language, and audio work? | [Content and audio providers](content-and-audio.md) |
| How are Chinese Beginner examples selected and evaluated? | [Beginner examples](beginner-examples.md) |
| What can Auto-Split recommend, and what requires confirmation? | [Auto-Split](auto-split.md) |
| Which package or script owns an implementation? | [Package and script reference](package-reference.md) |

For a focused code change, use the LLM context map to select the relevant source files and tests.

## Profile Resolution

A `StudyProfile` is the workflow's view of a selected study target. Configured defaults seed the runtime; persisted targets can belong to a user and be selected by request context. The [profile-resolution contract](users-and-profiles.md#profile-resolution) distinguishes the write deck from the optional broader lookup deck.

## Runtime Isolation

An account refers to a stable runtime identity. The gateway checks the complete user/account/profile/target relationship and allows one operation at a time on that runtime. Read [runtime isolation](runtime-isolation.md) for sessions, profile switching, readiness, and shutdown. [Sync outcomes](onboarding-and-sync.md#durable-jobs-and-mutation-outcomes) explains the persisted records that block unsafe later writes.

## Web Users And Study Targets

The web administration surface operates on explicitly selected persisted users and their targets. Target creation provisions the required Anki deck and note type; target deletion preserves the physical collection. [Users and profiles](users-and-profiles.md) explains these concepts and the trusted operator boundary. [Onboarding](onboarding-and-sync.md#onboarding-and-registration) is the separate end-user setup flow.

## Workflow Boundaries

Interface adapters gather input and render results. Application workflows own card state, preview, confirmation, and persistence through narrow capabilities. [Card workflows](card-workflows.md) covers stable note identity, selective senses, editing, rebuilding, translation, and browsing. [Auto-Split](auto-split.md) proposes changes for explicit review before the journaled family write.

### Web translator

Translation results retain their language and profile context. Browser conversation generations prevent stale replies from restoring a cleared thread; uncertain Anki saves remain explicit. See the [web translator contract](card-workflows.md#web-translator).

## Content Providers

Injected providers supply corpus examples, dictionary evidence, translations, and audio. The corpus service owns read-only indexes; the TTS worker owns model execution. [Provider contracts](content-and-audio.md) describe scopes, release identity, caching, and fallback rules. [Profile settings](users-and-profiles.md#chinese-profile-settings) controls personal voice and display preferences.

## Operational Scripts

Maintained scripts run as modules from the repository root. The [script reference](package-reference.md#operational-scripts) explains that boundary and links to the command catalog.

## Package Map

The [package reference](package-reference.md) groups owners by composition, interfaces, lifecycles, persistence, identity, and content. Use it to locate a behavior after reading its focused contract.

## Chinese Beginner selector and offline evaluation

The Chinese Beginner manual selector ranks eligible original examples within bounded retrieval and timing budgets. Shared chooser presentation remains separate from Anki persistence. The [Beginner reference](beginner-examples.md) distinguishes implemented selection behavior, partial-result handling, and incomplete offline quality qualification.

## Visual maps

The canonical visual maps are the
[System Architecture Diagram](system-diagram.md) and
[Runtime Workflow Diagrams](workflow-diagrams.md). They show the multi-user runtime, code dependencies, and the stateful onboarding, registration, gateway, and card-write
pipelines.

Return to the [documentation index](../README.md).
