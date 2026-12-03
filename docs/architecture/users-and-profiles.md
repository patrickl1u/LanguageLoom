# Users, accounts, and study profiles

A user owns an Anki account and study targets. A target selects the language, deck, and note type; workflows consume it as a `StudyProfile`. This reference explains identity, target lifecycle, and saved preferences. [Runtime ownership](runtime-isolation.md) explains how those identities authorize collection access.

## Identity and target selection

These names describe different parts of a request. The application stores the
authoritative identities and checks their relationship before collection access.

| Concept | Meaning |
| --- | --- |
| `AppUser` | The application user identified in admin controls, including the effective user selected by an operator |
| `AnkiAccount` | That user's registration and AnkiConnect account |
| `StudyTarget` | An owned choice of language, deck, and model (Anki note type) |
| `StudyProfile` | The workflow's read model of the selected target and its settings |
| Physical Anki profile | The profile loaded by Anki to access a collection; its name alone does not authorize access |

For example, one user can have Chinese and Japanese study targets in the same
account. Selecting a target chooses the workflow's destination and settings;
it does not change the identity of the operator using the browser.

Add Cards, Browse, Translate Add to Anki, and Translate Pronunciation select a
study target. They pass its profile id into the request scope, where composition
supplies the services needed for that request.

A user may own multiple targets for one language. Exactly one target per owned
language is the default; the browser's active selection is independent of that
default. The web target and registration flows support Chinese and Japanese.
Registration creates or updates the selected language's default target; queue
execution still respects `ANKI_DRY_RUN=true`. Shared content collections and
superdecks are proposed content layers, not part of the live storage model.

System default targets provide language and template behavior but do not grant
collection access. Live collection workflows require an owned target matching
the effective user, and the web operator must select an audited acting user
before operating on another user's collection.

## Profile resolution

The env vars `ANKI_CONNECT_URL`, `ANKI_CONNECT_TIMEOUT_SECONDS`,
`ANKI_DECK_NAME`, `ANKI_MODEL_NAME`, and optional `ANKI_LOOKUP_DECK_NAME` still
define the primary runtime seed and env-backed default Chinese profile.
`ANKI_DECK_NAME` is the write deck for new or moved notes.
`ANKI_LOOKUP_DECK_NAME` can broaden existing-note lookup without changing the
write target.

Profiles are stored in the runtime SQLite database and can be scoped by user,
guild, or channel. `/profile show`, `/profile list`, `/profile select`,
`/profile create`, and `/profile delete` operate through that resolver and the
shared study-target lifecycle. Auto-add can route by configured channel names
or by profile-scoped channel ids.

## Study-target lifecycle

Creating a target prepares its physical Anki resources before publishing the
selection. Deleting it removes application metadata while preserving the
collection. Both operations check the canonical owner and current state.

### Create and provision a target

Creating a target also prepares its resources in Anki.
`StudyTargetLifecycleService` performs these operations in order:

1. Require a registered account and open its existing physical Anki profile
   through the gateway.
2. Create the write deck and optional lookup deck, then create or validate the
   canonical note type.
3. Save, default, and select the target only after that preparation succeeds.

Web target saves and Discord target creation use this same service. A
successfully selected target therefore has the resources needed for card writes.
The gateway keeps exclusive access to the runtime (its **lane**) through the
final database transaction. That transaction rechecks the registered account,
runtime, physical profile, and credentials. Active sync leases, unresolved
mutations, and unfinished mutation recovery prevent publication; a maintenance
state also fails the registered-account check.

Pending account or media sync normally blocks target changes. There is one
exception: a registered user with no enabled targets may create the first one
(or enable an existing disabled target). This lets the pending work proceed.
It does not clear or complete the queued job, and active leases and mutation
recovery still block the operation. Target deletion has no such exception.

**Provisioning** means preparing those decks, note types, and fields. Only
explicit target lifecycle and migration operations may do it. Ordinary bot and
web sessions check that the resources already exist; they do not create or
change them as a side effect of a read or write. This keeps the required sync
check ahead of every ordinary Anki mutation.

Explicit migrations check compatibility before making additive changes.
Incompatible models fail without mutation. Supported additions preserve custom
front templates and existing back content.

### Delete a target

Deleting a target removes its application record, stale selection, and
target-scoped runtime cache. It selects another owned target when available.
The physical Anki deck, notes, cards, scheduling state, and media remain in the
user's collection.

Discord requires the target id twice and autocompletes only the requesting
user's targets. The trusted admin user table uses the same lifecycle for an
explicitly identified owner and target. It requires exact target-id
confirmation and records both the trusted operator-session fingerprint and the
affected user in the audit event. Selecting an acting user does not make that
user the administrator performing the deletion.

### Import settings

Settings export/import preserves every source target as a distinct target.
Foreign-user imports remap both target records and the selected-target reference
to the destination user before restoring account settings.

Settings exports include the profile preference. Explicit imported values restore
it; older exports without the field preserve an existing target's current choice
or restore a missing target as Advanced. Non-Chinese targets accept only Advanced.
Changing difficulty does not rewrite examples already displayed, but subsequent
lookups from an open preview use the latest preference.

## Trusted web administration

The server-rendered operator surface groups Study, Operations, and Admin
navigation and keeps effective-user, target, language, deck, note-type, and
default context visible on every page. Operational tables use named,
keyboard-focusable horizontal scroll regions, and target selectors expose
language, deck, model, and default state.

The web deployment trusts its operators; it does not authenticate separate
application users. It neither fabricates nor configures an operator application
user. A new anonymous server-side session has no study identity. The
administrator must select an existing persisted user before opening study
routes, which reject unselected sessions.

Acting-user selection determines whose collection the browser may access.
Privileged audit events separately retain a one-way session fingerprint.
Restrict access to trusted operators at the network boundary. Server-side
sessions and cross-site request forgery (CSRF) validation protect browser
operations.

### Operator sessions and form protection

Browser identity is held in an opaque, server-generated operator session.
Unknown client-selected session ids are replaced, stale server sessions expire
with the configured cookie lifetime, and acting-user changes are audited while
rotating the synchronizer token to invalidate stale forms.
Every state-changing HTTP route requires the per-session synchronizer token
rendered into its form. `WEB_COOKIE_SECURE` controls the Secure attribute for
session, selected-target, and registration cookies and is enabled by the
production deployment overlay.

## Chinese profile settings

Existing generated word and sentence audio can be migrated explicitly with
**Update existing audio** after saving the desired voice. The background refresh
preserves custom and uncertain audio and exposes durable progress to the owner
and administrators. See [deck audio refresh](audio-refresh.md) for confirmation,
cancellation, synchronization and historical-recognition limits.


Chinese profiles use one private Discord `/profile settings` panel for voice,
example difficulty (Beginner or Advanced), and Chinese display (Both, Simplified
only, or Traditional only). The panel shows its profile and deck with compact labeled settings. Changed
rows show saved → pending; unchanged rows show one value. It explains the
difficulty choices and Auto-Split availability, provides pending-script word and
sentence samples with a fixed English gloss, and shows voice-specific manual editing
guidance. Both preserves original sentence text rather than duplicating sentences.
The panel and `/profile show` explain that Chinese display affects Discord only;
example selection and the text saved to Anki stay unchanged.

Preview voice reads the prepared sample without generating
audio or saving. Save changes commits the three preferences together.

Panels
remain bound to their owner and original profile even if the active selection
changes; a stale panel refreshes and asks the user to review and reselect changes.
After five idle minutes, controls are disabled with reopening guidance. Expiry
is coordinated with selection/save callbacks: an admitted atomic save finishes,
late callbacks cannot start another save, and pending choices are never auto-saved. `/profile show`
includes the saved settings. Japanese profiles receive Chinese-only guidance;
users without a personal profile are directed to `/setup`.

### Stored preferences and presentation

The four voices remain YunJhe (Taiwan male), Yunxi (mainland male), HsiaoChen
(Taiwan female), and the current IndexTTS reference. The immutable catalog is
`audio/voices.py`. Canonical `profile_preferences` records use the study-target
ID; difficulty stays in `study_targets.example_difficulty`. Migration 35 copies
each Chinese profile owner's saved voice and initializes display to Both without
changing difficulty. The former `user_voice_preferences` table is a read-only
initialization seed. New users retain YunJhe; new Chinese targets retain Beginner.
Discord preview action availability and ordering are projected by pure presentation
policy; workflow views retain callbacks, session revisions and write ownership.
Whole-card reviews build only their review payload. Sentence-text and pronunciation
modals share one submission feedback lifecycle while keeping input validation and
provider behavior in their own handlers.

The settings service validates ownership, availability and lifecycle restrictions
inside the existing canonical write transaction, with a revision check for stale saves.
Read-only settings scopes use a consistent deferred SQLite transaction without
reserving the writer. They cannot write or initialize the schema.

### Selection, preview, and save ordering

The private `/profile settings` panel shows saved and pending voice, example
level and Chinese display choices for its original owner and study target.
Preview plays the prepared sample without saving; Save changes commits all
preferences together. Preview and Save wait for an in-progress selection callback.
A stale panel refreshes the committed settings and requires review before saving.
Voice reads use the operation's profile and wait for its pending save; another
profile remains independent. New operations use the committed voice.

### Chinese display projection

The shared Discord Chinese display formatter projects word forms and sentences
before option truncation and message budgeting. Both preserves the existing
presentation and paired-word order. Single-script modes use dictionary forms when
available and OpenCC for sentences or missing forms. Link destinations, pinyin,
English, identifiers, editable defaults and action values retain their original
content.

Settings affect newly rendered responses and subsequent interactions;
historical messages and Anki fields, identity, rankings, pronunciation and saved
audio remain unchanged. Translation write confirmations use the clicking user’s
profile, and practice refreshes display settings for each new prompt, result and
summary after asynchronous work. A single render uses one formatter snapshot
through truncation and delivery. Markdown destinations and titles are scanned
with balanced parentheses and escaping, preserving adjacent visible link labels.

Card callbacks resolve display preferences before taking refresh/save claims;
settings-read failures do not leave a session owned by an unfinished operation. Auto-Split evidence and Beginner restrictions are unchanged.
Display modes share the same example ranking.

## Related reading

Continue with [onboarding and synchronization](onboarding-and-sync.md) for registration, or [audio providers](content-and-audio.md#audio) for voice execution and sample provenance.

Return to the [architecture overview](current.md).
