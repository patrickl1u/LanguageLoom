# Card creation, editing, rebuilding, and translation

Discord and web adapters gather input and show results. Application workflows own the card draft, review, and save; the Anki repository performs authorized writes. A preview is not a saved card, and an uncertain write must not be blindly repeated. [Runtime isolation](runtime-isolation.md) and [sync outcomes](onboarding-and-sync.md) provide the shared access and persistence rules.

## Card creation and identity

Add/edit/rebuild workflows use generic card state and template/language-pack
boundaries rather than Chinese-shaped Discord state. Add-card writes can be
restricted with `ADD_CARD_REQUIRED_USER_IDS`; `/addcards`, message-based
auto-add, and translated-message Add-to-Anki all pass through
`AnkiAccessPolicy` before candidate generation or Anki writes.

### Source groups and stable note keys

A **note key** identifies a note consistently across previews, saves, and
retries. A **sense** is one dictionary meaning; sibling cards represent related
senses from the same source group. Keeping that source identity prevents a
reading change or retry from silently replacing a different card.

Chinese Kaikki cards retain their source part-of-speech (POS)/etymology group. Numbered groups
append `␟kN` to the word/simplified/POS/reading base key, before an optional
`␟sM` sense suffix. N is the source etymology number, independent of display
order. Reading changes preserve that component; unnumbered and Japanese keys
keep their existing shape.

Legacy keys are not globally equivalent to scoped
keys. A profile-bound preview may reuse a legacy family only when all supported
reading alternatives identify one eligible source group, and saving rechecks
that mapping. Ambiguity leaves preview and Similar Sounds available and directs
the user to explicit Edit/Rebuild selection. Rebuild retains its reviewed source
through reading refreshes. A single legacy split card may be assigned to an
unoccupied scoped sense while preserving its card IDs and leaving siblings
untouched; that exception does not permit replacing an existing scoped card or
bulk reassignment.

Ordinary Rebuild of a scoped split card keeps its saved
reading consistent across its key, pronunciation field and both generated audio
inputs. If that reading is no longer supported by the same dictionary group,
Rebuild requires explicit sense/pronunciation review before generating audio;
it never silently substitutes the group's default. Unsplit Rebuild and legacy
or Japanese audio-input selection retain their existing behavior.

Rollback after scoped keys are saved requires a compatible
writer; there is no automatic collection migration.

### Selective senses and dictionary evidence

Selective add separates candidate generation, review, and saving into focused
modules. `deck_content/workflows/selective_add_*` and `sense_split_cards.py`
own preview state, evidence, example selection data, candidate construction,
scheduling inspection, enrichment, and Anki writes. Dishka and edit callback
gateways resolve these interface-neutral services directly.

Discord has separate stages for confirmation, definitions, examples,
preparation, preview, pronunciation, requests, sense selection, and sessions.
Split rebuild uses the same stage ownership. An explicit navigator connects
its stages; they do not import each other. Focused presentation modules format
previews, pronunciation, evidence, and options. Their package roots do not
re-export types.

Selective-add presentation projects dictionary provenance without performing
lookups of its own. Multi-reading Chinese previews identify Putonghua, Guoyu,
Mainland variant, Taiwan variant, and generic Standard Mandarin readings from
the immutable pronunciation metadata. Dictionary-backed previews expose
validated HTTP(S) source links, while synthesized definitions link to their
exact zhwiki evidence cue. Custom definitions do not claim dictionary
provenance.

Japanese dictionary resolution distinguishes authoritative identity from
morphology-derived candidates. Exact JMdict forms and curated local redirects
remain authoritative. A morphology-normalized form is exposed only as a typed
suggestion when the caller permits suggestions, and selective add requires the
owner to confirm that identity before a card can be written. Morphology may
normalize a single inflectable lexeme, but it never promotes one token from a
multi-content phrase to the identity of the whole card. Grammatical suffixes
must follow that lexeme. Other multi-token Japanese input receives the generic
`Expression` POS rather than inheriting the first token's category.

Language packs separately own alternate-form metadata and authoritative
missing-entry redirects. Chinese script variants may be redirect targets;
generated Japanese kana is retained as note metadata and cannot turn an
unmatched expression into an alternate-form patch. Native Japanese example
selection receives the active bundle's expression, reading, POS, and
definitions. It rejects explicit reading/POS conflicts and candidates without
requested sense evidence. A rejected local lexicon entry falls through to
Kaikki before the generic corpus and Tatoeba providers run.

### Japanese card fields

Japanese cards keep the selected example translation in the
`ExampleTranslation` field and show it conditionally on the back. Automatic,
selective, rebuild, and edit-save workflows share that field contract. The
target expression remains plain on the front while surrounding Japanese may
carry ruby, so front-side furigana does not reveal the answer. JMdict sense
usage/domain/dialect notes and Sudachi token readings populate the usage and
character-breakdown sections. Pitch accent remains deferred until an
authoritative accent source is configured.

## Editing and rebuilding

An edit session owns the draft and its revisions. Preview services retain the
state needed for confirmation, while narrow application capabilities perform
the eventual operation and verify its result.

### Session ownership and callbacks

Discord edit, rebuild, and selective-add workflows identify each session with
an opaque string id. An application-scoped `EditSessionStore` keeps ownership,
guild scope, and session state together. It limits the number of sessions and
removes inactive ones.

Views, menus, and modals retain the id and call focused edit, selective-add,
example-picker, rebuild, word-audio, and sentence-audio services. Every state
transition for a session is atomic under the same store lock. Split rebuild
saves its selection on the existing edit session. There is no parallel store or
module-level session dictionary, and the interface-neutral note state carries
no Discord session identity.

Each runtime callback opens a fresh request scope and closes it before returning
a domain result. Checking rebuild eligibility uses only
`RebuildTemplateResolver`; generating the complete rebuild requires
`RebuildRuntime`. Discord therefore does not impersonate the broader
application runtime just to filter notes.

### Sentence-audio and example previews

Each preview has a revision. An old callback or timeout may retire its own
preview, but must preserve a newer draft and any save already admitted.

Unsaved sentence-audio edits use immutable `SentenceAudioPreview` snapshots
owned by the same edit session record. Each replacement receives a store
revision, so a stale modal or view timeout cannot clear a newer synthesized
preview. `SentencePreviewMessage` owns revision-checked, serialized Discord
message delivery across modal replacements. Stale callbacks retire only their
own rendered revision; state errors are private and repeated Discard is silent.
Delivered controls are retired on save, discard and timeout, without clearing an
admitted save or a newer draft. `EditSentenceAudioService` owns sentence preparation, synthesis,
persistence, and path-safe cleanup; Discord views and modals retain only the
opaque edit session id, preview revision, messages, and request-scope
presentation dependencies.

The normal edit example picker follows the same boundary. Neutral
`EditExampleCandidate` values and an immutable `EditExamplePicker` own source
selection plus cached source results under `deck_content/workflows`; metadata
normalization and candidate sentence-audio creation happen before the Discord
adapter. The current picker is attached to the existing edit session with a
monotonic revision. Source callbacks replace it atomically, stale callbacks and
timeouts cannot clear newer picker state, and the Discord views retain no raw
candidate dictionaries or parallel cache.

### Browser rebuild previews

Browser rebuilds use a preview-confirm workflow. The application-scoped
`WebRebuildPreviewRepository` owns bounded, expiring, single-use previews and
their generated media; previews are scoped to the browser session, profile,
deck, and note and are disposed on replacement, expiry, cancellation, failed
registration, confirmation, and shutdown.

### Verified suspension writes

Card suspension writes verify exact per-card state rather than trusting the
acknowledgement alone: pinned AnkiConnect returns null for successful unsuspend.
Already-correct cards require no write, and mixed requests mutate only cards
needing a change. Boolean acknowledgements (and unsuspend's known null) require
exact state readback before success; malformed or partial results fail closed.
An uncertain suspension write is never automatically replayed. The repository
retains its final state proof before auditing Auto-Split save or recovery.

### Queue positioning

Queue positioning keeps the existing due-slot assignment and undo receipts.
The operation proceeds through the following checks:

1. The client sends at most 500 due-only assignments in each
   `ankiBuilderSetNewCardDueValues` call.
2. The add-on validates the whole batch and confirms that the cards are
   unstudied new cards. It saves with Anki's native `update_cards` transaction,
   never by writing collection SQL directly.
3. The existing session owns every batch, verification, and collection-sync
   step. Another user cannot switch profiles between batches.

A failed or ambiguous call stops the operation without automatic replay or a
per-card fallback. Earlier completed batches are not rolled back as a whole.
Failed positioning cannot produce a successful undo receipt. Queue loading
reuses card fields and fetches only missing note fields.

This behavior requires the matching add-on revision. Generated ConfigMap
ordering and the disposable live contract must pass before release. The change
adds no background queue or delay to the existing collection-sync flow.

## Translation

The selected language determines translation direction and presentation.
Translation itself does not open Anki; adding its result to a deck enters the
separate profile and write-authorization path.

In an automatic translation channel, each message gets its own reply and
supported translations offer an explicit **Add to Anki** action. Send separate
messages to get independent previews, or use `/addcards` with one term or phrase
per line to submit a batch.

By default, a user's provider requests can run two at a time with up to five
waiting. Confirmed Add requests run one at a time for that user, with up to five
waiting. These lanes also have shared capacity limits. When a request cannot
queue, the reply identifies which action to retry.

### Direction and language selection

Discord automatic translation, `/translate`, and the web translator share
`translate_message`. They choose the study language in this order:

1. Use an explicit language override when supplied.
2. Otherwise resolve the request's selected, scoped, or default study profile.

English translates to that language. Han characters and kana translate from
that language to English, with an explicit provider source. Kana does not
silently change a Chinese-profile request to Japanese. This flow needs neither
a language-choice prompt nor a whole-sentence dictionary match.

`/translate word:<text> [target:zh|ja|both]` defaults to the invoking user's
profile. Its override and the web language selector affect only that request;
they do not save a new profile selection. `both` accepts only English and keeps
results and errors independent. `%` retains the English-input override.
Unsupported input and provider failures produce visible feedback. The existing
command sync publishes the optional slash parameter on a later authorized bot
deployment.

Translation languages are injected through `TranslationLanguageRegistry`. Each
registered definition owns its name, canonical and provider codes, aliases,
script rules, reading strategy, and card/pronunciation capabilities. Immutable
results carry source, target and study-language metadata. Command choices and
direction labels use that metadata; `both` visits registered study languages in
order. Production registers Chinese and Japanese in that order. Bootstrap can
inject additional definitions explicitly through `extra_translation_languages`;
the offline Spanish fixture proves the extension without enabling a production
language. Languages without card/audio implementations expose translation only.
Supporting a new deck still requires its language pack, template, pronunciation
backend and study-target defaults. Web translation requires an accessible target.

Translation does not open Anki. Discord translation does not require a
matching-language deck; web translation retains its accessible-target requirement.
The shared Discord Add-to-Anki controls resolve the clicking user's personal, accessible profile
matching the result language, without inheriting another author's profile or
silently falling back to a shared Chinese default. If none exists, the response
directs the user to `/profile list`, `/profile select`, or `/setup`; translation
does not create or modify profiles. The write access policy remains mandatory.

### Reading and spelling evidence

Reading annotations and spelling suggestions preserve the original input.
A suggestion requires dictionary evidence and explicit confirmation; accepting
it creates a new translation result, not an automatic Anki write.

The low-level translation detector receives Japanese text evidence through
composition rather than constructing a dictionary client. Its script/dictionary
detection remains available when validating English-only multi-target input;
profile-directed Han/kana translation bypasses that heuristic and pins the
selected source language. Users translating text in a different language must
choose the explicit override themselves. Translation presentation consumes neutral reading annotations, romanization,
notices and spelling suggestions. Chinese and Japanese adapters retain their
existing reading services; the shared presenter does not import Japanese reading
or furigana types. The web reading display remains available alongside structured
evidence.

Japanese translation results carry neutral annotation groups alongside that display.
The injected reading service uses Sudachi kana and complete kana-to-romaji conversion:
`小説家` displays as `小説家（しょうせつか · shousetsuka）`. When a Han span
has no reading, the whole original text remains intact with brief missing-reading
guidance, rather than a misleading partial word annotation. Tokenizer failures keep
the text intact; romaji failures retain known kana. Anki ruby rendering is separate.

For Japanese-source input only, one unresolved contiguous Han run of at most
32 characters can produce a spelling suggestion. OpenCC's pinned Japanese variant
table, optionally preceded by simplified-to-traditional conversion, only generates
candidates. Exact JMdict written-form evidence must yield one candidate with one
current kana reading; explicitly obsolete kana readings are excluded, while
ambiguous current readings suppress the suggestion. Unknown names, multiple
unresolved runs and unavailable evidence remain without a correction button.

Both Discord and web offer **Use 小説家** for `小说家`; confirmation revalidates
the suggestion and translates the chosen spelling afresh. The original retains
**Add original to Anki** and **Pronounce original** controls. A correction produces
a separate result and never writes a card automatically. Discord replies privately
to the clicking user, suppresses that user's simultaneous correction clicks and
resolves subsequent card actions against their own available profile. Web appends
a turn, checks CSRF and profile access, and blocks duplicate pending submissions;
restored transcript controls remain usable. Provider errors do not expose private
diagnostics. Original card and audio input values change only in the new confirmed
result. Chinese translation and card rendering retain their existing behavior.

### Web translator

The translator labels replies with their conversation generation. Clear removes
the thread; replies from an older generation cannot restore it. A completed translation
clears only the unchanged submitted draft. Pending Anki writes keep Clear
disabled with visible saving feedback until settlement; duplicate submissions
remain blocked, and transport failures ask the user to check their deck before
retrying an uncertain save. Browser transcript snapshots strip CSRF values and
busy state and remain bound to the current profile context.

## Browsing and note ownership

Browser browsing uses the interface-neutral `BrowseNotesWorkflow` for validated
filtering, deterministic sorting, bounded pagination, batched projection, and
exact deck/model/note ownership checks. Every browser note mutation passes that
ownership boundary before entering the appropriate narrow editing service.

Browse keeps fresh Anki reads and plain-text matching. ID-only pagination loads
only the requested page. Filtered or label-sorted browsing projects batches of
250 rows and drops nonmatches immediately, retaining matching notes for the
existing deterministic sort and pagination. It does not cache collection results
or add Anki requests.

## Related reading

See the [add-card diagram](workflow-diagrams.md#add-card-pipeline), [Auto-Split review and save](auto-split.md#review-and-save), and [example choice presentation](beginner-examples.md#example-choice-presentation) for related flows.

Return to the [architecture overview](current.md).
