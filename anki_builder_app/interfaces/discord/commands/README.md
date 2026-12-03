# Discord Command Handlers

This package uses a registry plus focused command modules. Command adapters
parse Discord input, open the injected request boundary through an existing
workflow helper, and render the result.

Follow the shared [UI guidelines](../../../../docs/development/ui-guidelines.md)
when changing command presentation or interactive flows.

## Profile preferences

Use `/profile settings` to open a private panel for the active personal Chinese
profile. Select a voice, example difficulty and Chinese display mode, optionally
use **Preview voice**, then **Save changes**. Each setting has a labeled row; changed values show saved → pending with an
unsaved marker. Save is disabled until a value changes. An open panel always saves to the profile named in the panel.
If another panel saves first, review the refreshed values and reselect your
changes. After five idle minutes, the panel disables its controls and explains
how to reopen it; unsaved choices are not committed.

Beginner prefers easier examples and hides Auto-Split while retaining manual
selection. When one exists, the Beginner picker keeps at least one choice with
an English translation visible among its twelve options. Advanced uses standard
ranking and makes Auto-Split available to every authorized personal Chinese
profile, without a rollout allowlist. Eligible new words offer **Auto-Split**
alongside **Keep as one card** and **Split by meaning**. Manual routes retain
example review and replacement before saving. Auto-Split retains its reviewed recommendation
and confirmation flow. Existing split-card families are restructured through `/edit`.
The settings panel explains these choices, shows a display sample, and describes manual audio
edits for the selected voice.

Both is the display default. Voice and display preferences affect future Discord
responses and audio operations; existing Anki content is preserved. Japanese
preferences are not currently supported. Use `/setup` when no personal profile
exists. `/profile show` reports settings; create, select, delete and diagnose
remain separate lifecycle commands. `/voice` and `/profile examples` have been
replaced by `/profile settings`.

## Translation replies and Japanese readings

`/translate` and automatic translations use embeds. A small footer shows the
study language and actual direction, for example **Chinese · English → Chinese**.
`target:both` produces independent Chinese and Japanese results. Long replies
continue across numbered embeds, with one set of action buttons per result.
Chinese keeps its existing pinyin and the initiating user's profile display mode.

Japanese replies show copyable inline readings and separate romaji, for example
`小（しょう）説（せつ）家（か）` and `Romaji: shousetsuka`. Verified grouped
readings stay grouped (`大人（おとな）`, `今日（きょう）`); missing alignment
retains the known whole-word reading. Han input is treated as the language you
selected; spelling and action values are never silently converted.

For `小说家`, the reply preserves your text and immediately previews the
verified **小説家** spelling as copyable plain text with readings below it.
The preview explains: “Choose **Use 小説家** for a private corrected translation.
This does not add a card.” **Use 小説家** produces a new private translation.
Until confirmation, **Add original to Anki** and **Pronounce original** use the
original text. The corrected result has its own Add and
Pronunciation controls. Neither preview saves a card automatically. Missing or
ambiguous spelling evidence yields no suggestion; unavailable readings do not
mean a name or rare spelling is invalid. The web translator retains its existing
whole-word reading and confirmation flow. Anki ruby, card text and audio inputs
are unaffected by the Discord layout.

Reading alignment uses the offline [JmdictFurigana/JMdict data and attribution](../../../languages/ja/resources/README.md).

## Sentence preview controls

Discard dismisses the delivered sentence-audio preview in place. Clicking an
outdated Discard does not post a channel message or affect a newer preview.
Expired controls, including ones replaced on the same message, cannot retire
newer controls. Save, discard and timeout remove the finished preview's controls;
an admitted save keeps ownership of its draft until it finishes. Ownership and
stale-state feedback are private.

## Card structure and example choices

**Keep as one card** retains a dictionary entry's definitions. Chinese Beginner
suggests the first ranked eligible sentence for each card and opens review when
all cards have a choice. **Change example** opens the chooser; missing choices
still need selection or sentence entry before review. The suggestion uses the
existing ranked results without an Auto-Split model review, and Save stays explicit.
Advanced opens the example chooser. **Split by meaning** lets you choose separate meanings and one
sentence for each card. Words with separate dictionary entries show **Keep
meanings together** and the resulting card count; meanings stay together within
each entry. Alternate-form linking retains its existing review; use `/edit` on
the canonical card to replace its sentence.

When choosing or replacing an example, both Chinese difficulty levels use
**preview → Use this example → review → Save**.
Beginner shows translated English in the embed and dropdown automatically.
Advanced starts with Chinese and offers **Show English / Hide English**. This
choice lasts for the current workflow and resets for the next one. English uses
the translator first, with corpus English as a fallback. Showing English does
not change the candidate, ranking, card fields, or audio. Japanese retains its
language-specific sentence rendering and provider behavior.

Chinese choosers also offer **Generate AI examples** when corpus results exist.
Use **Back to corpus examples** to compare the retained results and **Show AI
examples** to revisit generated choices. Generating never confirms a sentence or
saves a card. Beginner may show one hint when its corpus choices are structurally
harder; those choices remain available. Edit reuses cached AI results.

A pending replacement keeps the previous confirmed choice and disables review
until confirmation. **Full text** downloads a long sentence privately. Empty
results offer **Write a sentence** or explicitly generated examples. Definition
tools are under **More options**, labeled **Add definition** when required.
Owner checks and stale controls return private feedback.

Button meanings are consistent across card workflows: blue moves forward or
confirms a draft, green saves, gray navigates or edits, and red cancels, discards,
or performs a destructive action. Rebuild has one green Save and a dropdown to
choose whether to keep the current definition or use the rebuilt definition.

The Chinese Beginner chooser admits valid short corpus
sentences and considers surrounding vocabulary, structure and obvious completeness
defects. It combines up to 100 distinct corpus candidates with eligible Tatoeba
results from the first page, checking at most twenty and respecting smaller
configured limits. Up to three Tatoeba choices can appear among twelve options;
neither Tatoeba nor fiction receives an automatic ranking bonus. For multiple
Tatoeba English translations, Beginner prefers translations not marked unapproved,
then direct links; indirect-only translations remain available. Script-equivalent
duplicates retain the complete translated record when available. Weaker eligible
examples remain selectable, and one translated fallback remains visible when
available. These preferences do not validate the selected meaning, translation
accuracy or teaching value. Advanced, Japanese, ordinary Add/Edit and Auto-Split
retain their existing ranking. When a Beginner whole-card, manual-sense or rebuild
list has fewer than twelve choices, a bounded standard corpus search supplements
it. Existing choices stay first, and extra sentences still pass word-form checks;
an empty list remains possible when no eligible evidence is available. See the
gap-filling checklist and the
implementation and qualification checklist
for verification and quality limits. The chooser was included in the
2026-09-29 UTC production release.

## Card and audio sync feedback

Saving a card and uploading its audio are separate outcomes. Add, edit, rebuild,
translation-add and undo confirmations update their original message while the
bounded status watcher is active. Upload progress belongs to the durable sync
queue and can continue after that message expires or the bot restarts.

| Reported outcome | User's next step |
| --- | --- |
| Saved locally; AnkiWeb sync pending | Wait for automatic continuation; do not repeat the card change. |
| Card saved to AnkiWeb; audio uploading | Wait for the upload. Use `/anki_status` if the message stops updating. |
| Card and audio synced | Sync the Anki app to download them. |
| Audio upload failed | Run `/anki_sync` to retry; do not add the card again. |
| Sync blocked or saved state conflicts | Follow the review or administrator guidance; do not blindly repeat the write. |

`/anki_status` privately reads the invoking user's persisted account status. It
does not open an Anki runtime session, start synchronization or prove the user's
Anki app has downloaded media. `/anki_sync` explicitly requests synchronization;
it is a recovery action, not the normal second step after saving. See
[sync ownership and outcomes](../../../../docs/architecture/onboarding-and-sync.md)
for the application contract and verification limits.

## Add a Command

1. Read the closest existing command and its mirrored unit test.
2. Add `my_command.py` with a single `register_my_command` entry point.
3. Inject or resolve application services at the established request boundary;
   do not construct workflows or read environment variables in the handler.
4. Import and call the registration function in `registry.py`.
5. Add `tests/unit/interfaces/discord/commands/test_my_command.py` and update
   `tests/integration/discord/test_command_registration.py`.

Example:

```python
from .my_command import register_my_command


def register_commands(bot):
    ...
    register_my_command(bot)
```

## File Selection for an Online LLM

For a simple new command, upload:

```text
anki_builder_app/interfaces/discord/commands/README.md
anki_builder_app/interfaces/discord/commands/addcards.py
anki_builder_app/interfaces/discord/commands/registry.py
anki_builder_app/interfaces/discord/container_access.py
anki_builder_app/configuration/runtime.py
anki_builder_app/composition/card_workflow_provider.py
```

For an Anki command, also upload:

```text
anki_builder_app/libs/anki_connect/client.py
anki_builder_app/libs/anki_connect/models.py
```

For a card creation command, also upload:

```text
anki_builder_app/interfaces/discord/workflows/request_add_cards.py
anki_builder_app/deck_content/workflows/add_cards.py
anki_builder_app/composition/content_provider.py
anki_builder_app/composition/card_workflow_provider.py
anki_builder_app/deck_content/models.py
anki_builder_app/deck_content/candidate_helpers.py
anki_builder_app/deck_content/formatting.py
anki_builder_app/deck_content/templates.py
```

For edit-panel or rebuild-button behavior, also upload:

```text
anki_builder_app/interfaces/discord/workflows/edit_cards.py
anki_builder_app/interfaces/discord/edit_callbacks/
anki_builder_app/interfaces/discord/edit_sessions/
anki_builder_app/deck_content/workflows/edit_examples.py
anki_builder_app/deck_content/workflows/editing/
anki_builder_app/deck_content/workflows/note_lookup.py
anki_builder_app/deck_content/workflows/rebuild.py
```

## Test

After adding a command, run its mirrored unit test and the registration test:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.unit.interfaces.discord.commands.test_my_command tests.integration.discord.test_command_registration -v
```

Run from the repository root after [environment setup](../../../../docs/development/setup.md).
Replace `test_my_command` with the new command's actual test module. On Linux or
WSL, use `.venv/bin/python` with the same arguments. Both owners must pass before
the coherent slice's immediate-base preflight.
