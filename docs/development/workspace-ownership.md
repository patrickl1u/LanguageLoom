# Study workspace ownership

The [local study workspace](local-ui.md) uses its own native Anki collection
when running in local mode. The workspace includes Language Lab, card audio,
Browse, and Settings.

## User concepts and their owners

| Concept | Owner | UI meaning |
| --- | --- | --- |
| Deck hierarchy | Native Anki deck IDs and `::` names | A container and its subdecks; counts include descendants. |
| Chapter and lesson | `curriculum_content.py` catalog | Ordered learning content, not a deck naming convention. |
| Lesson membership | `course_notes.py`, `lesson::` note tags | A note may generate multiple language cards; browsing a lesson does not prepare or rate it. |
| Guided practice | `course_notes.study`, native filtered deck | A temporary selection of existing cards with shared review history. |
| Card scheduling and mutations | `LocalCollection`, `browser.py`, native Anki | Browser views never calculate intervals or own card progress. |
| Account/session identity | `host.js`, `activity.py` | Local mode has no user account. Discord OAuth binds personal collection access to the verified account in personal mode. |
| Browser preferences | `preferences.js` | Audio speed and default progress period, persisted in this browser only. |
| Speech and card rendering | `card-audio.js`, `cards.js` | Trusted host playback; script-free card content. |

Older vocabulary sets and the newer lesson catalog coexist. A deck name alone
cannot establish lesson membership. Browse retains native deck hierarchy and
adds an independent lesson-tag filter using catalog titles. Unclassified cards
remain available through “All lessons and other cards.” Deck selection, lesson,
search and state filters intersect; choosing a lesson does not mean cumulative
practice. Temporary filtered-deck membership can change a card's displayed deck
without changing its lesson tags.

## Patterns used in this change

`collection-navigation.js` owns the Browse deck tree, path presentation and
lesson selector. It receives native deck data, selected deck, selection callback
and the API function explicitly. It does not rename decks, infer curriculum
membership from names or write collection state. Other views retain their
existing navigation layout.

`preferences.js` separates a small storage adapter from the Settings view.
Reads validate supported values; writes update in-memory state only after storage
succeeds. The form owns its draft, save/discard actions and leave guard. The shell
applies saved values to the audio owner and progress selector. Settings exposes
actual account availability rather than collecting credentials for an absent
service. These are browser preferences shared by users of that browser origin,
not private account data. Account-backed preferences need an authenticated user
repository and migration policy before this scope can change.

Prefer small feature functions with explicit dependencies and narrow callbacks.
Keep DOM construction with its feature and durable writes with the existing
application/native owner. Share a helper only when its semantics are shared:
deck path rendering is reusable; lesson identity and deck identity are not
interchangeable. Avoid a generic component/store framework for this PoC.

## Responsibilities still needing separation

1. **The frontend shell is also the browser controller.** `app.js` still owns
   navigation, request authentication, global busy state, native mutation
   refresh, selection, note drafts, review and deck options. The next useful
   extraction is a Browse controller owning its selection/draft lifecycle,
   exposing `load`, `canLeave` and mutation refresh to the shell. Extract the
   complete workflow, not disconnected event handlers sharing hidden globals.
2. **Global controls can override feature availability.** `controls()` toggles
   every form control before reapplying some feature restrictions. Move toward
   feature-owned availability derived from busy state and host capabilities;
   audio availability and future account restrictions must not be accidentally
   re-enabled. Keep server authorization authoritative.
3. **Local collection ownership is explicit but isolated.** The one-thread
   executor serializes native Anki access. Production `anki_runtime`/sync and
   local `LocalCollection` must not independently open the same collection.
   A full client needs one application collection owner that exposes review,
   browse, sync and invalidation; do not bolt sync onto a browser preference.
4. **Catalog projections and native persistence share an interface package.**
   `course_notes.py` and `pathways.py` now contain substantial learning workflow
   behavior. Move them to an application owner when a second interface consumes
   them, injecting the collection and catalog explicitly. Preserve native IDs,
   transaction and migration tests at that boundary.
5. **Lesson metadata loading is broader than Browse needs.** The selector
   reuses `/api/pathway`, which also calculates practice progress. A lightweight
   catalog projection is the next optimization if collection size makes this
   expensive; avoid duplicating catalog titles in JavaScript.
6. **Canonical profile settings now have a web adapter.** Discord and the PoC
   both use `study_profiles.settings.ProfileSettingsService`: voice preset,
   example difficulty and Chinese display are profile-scoped, not global user
   toggles. Voice/display/revision live in `profile_preferences`; difficulty
   lives in `study_targets`. The legacy `user_voice_preferences` is a read-only
   seed when a profile has no saved preferences. Save uses one canonical unit
   of work, revalidates the owner/account lifecycle and compares the complete
   opened settings snapshot. A stale web draft receives HTTP 409 and must be
   reviewed again. HTTP clients cannot submit an acting user identity.

   `web/profile_settings_api.py` only owns HTTP validation/projection and calls
   the service; `profile-settings.js` owns the bound draft and save/refresh UX.
   `ProfileSettingsBinding` explicitly injects the service, repository and
   host-resolved user. `composition/local_ui.py` composes an opt-in isolated local
   demo using the same canonical database schema. This is not a copy of live
   Discord settings. No application/production database is discovered implicitly.
   Connecting real accounts requires the host to supply their canonical database
   and authenticated principal. Personal Activity collections use a separate native Anki database per Discord account.

   Settings currently supports personal Chinese profiles, matching `/profile
   settings`. Beginner/Advanced controls example selection and Auto-Split
   availability, not review scheduling. Chinese display affects Discord
   presentation, not saved card fields. Voice selection affects future generated
   TTS, not the browser's SpeechSynthesis voice. Existing note/card audio is not
   regenerated by saving settings. Profile selection here chooses the edit target;
   it does not change the user's active Discord profile or language default.

## Verification boundary

`test_workspace_preferences.py` exercises hierarchy selection, lesson filtering,
save/reload, unsaved-draft navigation and default progress period on Chromium
(desktop/mobile) and mobile WebKit. Existing Study and audio tests cover native
mutations and stable playback geometry. `test_profile_settings.py` at HTTP and browser boundaries additionally checks
that a web save is read by the Discord service, a concurrent service save rejects
an old browser draft, and another owner's profile cannot be read or changed.
These tests do not establish AnkiWeb sync or physical-device voice availability.

Related: [UI conventions](ui-guidelines.md),
local implementation plan,
[Discord host boundary](discord-activity.md).

### Deployed settings boundary

The deployed web application's `/settings` uses the same HTTP adapter, shared
HTML partial and draft controller as the local demo. Its composition supplies
the canonical runtime repositories and server-selected operator identity. Writes
require the operator session's CSRF token; ownership and revision checks remain
in `ProfileSettingsService`. This is the existing trusted operator interface,
not a new public account sign-in system. Only personal Chinese profiles are
editable, matching Discord. Browser preferences and native Language Lab study
collections remain local; this integration does not add AnkiWeb sync.

`web/settings_routes.py` owns page access and CSRF, `profile-settings-page.js`
owns the deployed shell, and `web/profile_settings_api.py` owns HTTP projection.
Shared modules accept dependencies explicitly. Composition package imports do
not load the provider graph; consumers import their specific composition owner.
Audio recording values live in `audio_refresh/models.py`, allowing settings
persistence to cancel stale refresh jobs without importing speech engines.
