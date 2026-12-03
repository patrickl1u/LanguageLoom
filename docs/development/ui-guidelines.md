# UI guidelines

Use this guide when adding or changing user-facing flows, especially Discord
card controls. It defines shared conventions; it does not claim that every
older surface already follows them. Apply it to the flow being changed, and
record any necessary exception in its owning documentation. Keep implementation
and rollout checklists in `docs/plans/`.

For saved cards, distinguish collection sync from audio upload. A pending upload
should say it continues automatically. Update its original confirmation when
the persisted status changes; stop if the user replaces or deletes that message.
Include `/anki_status` as the private fallback after message expiry or restart.
Completion should tell users to sync their Anki app to download the media.
An audio upload failure must not invite users to add the card again.

## Make the next action clear

Lead with the user's word, task, or result. Show the relevant profile, deck,
language and card count when they affect the decision. Explain the consequence
of an action before the user takes it. Prefer short verbs and familiar language
to internal workflow names.

For manual example selection, use this sequence:

1. **Choose** the card structure and candidate sentence.
2. **Preview** the sentence and any available English help.
3. **Use this example** to confirm the draft choice.
4. **Review card** or **Review cards** to inspect the resulting content.
5. **Save card** or **Save N cards** to commit it.

Choosing a dropdown item, playing audio, showing English, or confirming an
example must not save a card. Existing edit flows can reuse their final preview
and save boundary; do not add a redundant confirmation screen merely to match
a screen count. Reserve success messages for completed writes.

For Chinese Beginner **Keep as one card** / **Keep meanings together**, suggest
one existing example per dictionary entry and open the final review directly.
Use the first eligible result from the bounded corpus/Tatoeba pool after existing
Beginner ranking and dictionary-form checks. Keep **Change example** available;
returning to card choices must retain explicit choices while the targets match.
Before concluding that an entry has no candidate, complete the bounded standard
corpus supplement for short Beginner lists. Existing choices retain their order;
new eligible sentences fill remaining slots up to twelve. Keep the current finding
examples state while this work runs, with no repeated warnings. If an entry still
has no candidate, open its chooser and retain the other suggestions. Navigation
reuses the completed choices rather than repeating either search.
Do not generate or semantically judge examples through Ollama for this shortcut.
Show translated English on review with the existing corpus fallback. Suggested
examples are drafts; **Save card** remains the explicit commit action. Advanced
and Japanese keep manual sentence selection.

Whole-card reviews show up to five cards per page, each with its captured save
action and a summary covering all cards. Unknown or unavailable card state stays
**Not checked** until refreshed; do not infer that a card is new. Keep suspended
and mixed-state context visible for updates. Review copy explains the save step.

For multiple cards, a dropdown selects a card on the visible page. **Change
example** and **Full text** use that selection. Return from the chooser to the
last inspected card and its review page; changing pages selects their first card.
Clip display text with an ellipsis after script formatting. **Full text** shows
the complete card privately, using an attachment when it cannot fit in embeds.
Reading full text must not interrupt English loading or perform provider work.
Use **Selected** for draft choices, including automatic suggestions; reserve
**saved** for a successful persistent write.

Keep meanings and example choice independent. **Keep as one card** preserves an
entry's definitions while allowing a sentence choice. For multiple dictionary
entries, **Keep meanings together** must explain the resulting card count:
meanings stay together within each entry. **Split by meaning** explicitly chooses
separate cards. Existing-family restructuring belongs in the supported `/edit`
flow; do not imply that adding a word bypasses schedule-preserving repair.

## Buttons and labels

Use the shared card-workflow styles in
[`card_controls.py`](../../anki_builder_app/interfaces/discord/workflows/card_controls.py).
Labels must convey the action without relying on color, position or emoji.

| Meaning | Discord style | Examples |
| --- | --- | --- |
| Advance or confirm a draft | Blue / primary | Use this example, Review cards |
| Commit a persistent change | Green / success | Save card, Save 3 cards, Save changes |
| Navigate, inspect or edit | Gray / secondary | Back to examples, Next, Show English, More options |
| Cancel, discard or destroy | Red / danger | Cancel, Discard, Delete profile |

Prefer one clear final save action. Put alternatives such as keeping the current
definition versus using the rebuilt definition in a labeled selection, with one
Save button. Distinguish abandoning a draft from deleting saved content in the
label and explanation. Destructive confirmation should identify what will be
removed. Disable unavailable actions and explain a non-obvious prerequisite.

Put less frequent tools under **More options**. Surface a required action such
as **Add definition** directly. Avoid ambiguous labels such as “OK” or “Apply”
when the user cannot tell whether they will save, preview or continue.

## Beginner and Advanced

Keep the interaction model, save boundary and button meanings consistent. Vary
assistance and eligible capabilities rather than teaching two interfaces.

| Chinese profile | Example chooser assistance |
| --- | --- |
| Beginner | Show the Chinese sentence and English automatically in the embed and dropdown. Suggest an example when keeping meanings together; retain Change example and manual split-by-meaning. |
| Advanced | Start with Chinese; offer Show English / Hide English. Keep the choice for the current workflow. Offer Auto-Split where the profile and card family are eligible. |

Beginner does not expose Auto-Split. Advanced Auto-Split remains a reviewed
recommendation with confirmation; it does not remove manual choices. Do not add
repeated quality warnings to every sentence. Explain actionable limitations
where they matter, such as no examples or an unavailable translation.

English help uses the translator first, with corpus English as a fallback and
a concise unavailable state when neither exists. Do not present a fallback or
generated example as independently verified. Empty results should offer the
supported custom-sentence or explicit generation action, without silently
generating or saving. Display assistance must not change ranking, selected
meaning, source content, card fields or audio inputs.

For Chinese Beginner and Advanced, **Generate AI examples** remains available
alongside corpus results in manual add, whole-card, edit and rebuild choosers.
Keep corpus results accessible through **Back to corpus examples** and the most
recent AI batch through **Show AI examples**. Generation must retain the confirmed
choice until **Use this example**; it never adds or saves a card. Edit reuses its
cached AI source when available. Other manual choosers can request a replacement
batch while preserving the corpus pool and the confirmed choice.

When every corpus choice fails the existing Beginner structural-fit signal,
show one chooser-level note: **These examples may be harder. Try Generate AI
examples.** Keep those choices available. This is a structural hint, not a
certified HSK level or a repeated warning on each sentence. Omit it in Advanced
and while viewing generated choices.

## Saved state, ownership and recovery

### Acknowledge slow actions visibly

Before waiting for a provider, Anki, or file operation, show a named working
state such as **Generating examples…**, **Saving…**, or **Preparing exercise…**.
A silent Discord component defer acknowledges delivery but supplies no visible
loading state. Prefer updating the existing owned panel, keeping its word and
target context visible and replacing conflicting controls while work runs.
Claim the operation before yielding: disabling buttons alone cannot reject
clicks already delivered by Discord.

Distinguish pending, empty, failed, completed and expired states. A repeated
click during work should privately explain that the action is already underway,
not incorrectly say the panel is stale. Late results must not replace a newer
panel. Restore retry controls only after recoverable failure and only while the
operation owns the panel. A UI timeout does not cancel a running write.

For shared translation messages, keep progress and duplicate-click notices
private to the initiating user and keep other users' controls available. Retain
the normal visibility of successful results. Update one progress message rather
than posting recurring reminders. Show queue details only when the executor
actually supplies them; do not invent percentages or estimated completion times.

English assistance should say **Translating English…** while work is pending,
retain available corpus fallback text, and settle to translated or unavailable
when the provider completes. Choosing or translating an example does not save it.
Background text updates must preserve the current controls and their callback
revision. Updating English must not invalidate a displayed pagination button or
dropdown, change the current page, or replace a pending or confirmed choice.
Advance the choice revision when navigation or selection changes the chooser state.

Make pending choices distinguishable from saved or confirmed values. A pending
sentence replacement retains the last confirmed sentence and prevents review or
save until resolved. Profile settings show saved and pending values and keep the
opened profile and deck visible; changing the active profile elsewhere must not
redirect an old panel's save.

Bind mutable panels to their owner and captured target. Recheck the current
profile/account and revision at the existing operation boundary. Another user's
public action resolves that user's applicable profile without granting access
to someone else's private draft. Refresh stale settings for review before saving;
do not silently overwrite a newer panel's changes.

Disable or remove completed and expired controls where possible. Respond to
ownership, stale-state and repeated outdated Discard interactions privately;
do not post repeated channel errors or dismiss a newer preview. Admit only one
save and preserve its draft ownership while it completes. Rapid selection,
preview and save interactions must use the intended current selection.

Slow spelling choices use **Looking up word…**; sound alternatives use
**Preparing word preview…**; rebuilding uses **Preparing card preview…**.
Continue into examples must acquire its session claim before acknowledging.
Separate views and forms for one session share generation admission: the first
accepted request runs, later requests receive private busy feedback. Keep the
previous audio draft and media until a replacement is ready; failed synthesis
restores usable controls. Cancellation must not release ownership while provider
work is still running.

Bind expiry to the actual delivered preview message, including fallback delivery.
Remove its controls and say **This preview has expired. Create a new preview.**
Do not expire an active save or let an old revision retire a newer preview.
Profile settings uses the same green Save style as card saves.

Error copy should state what happened, whether anything was saved, and one useful
next step. Say “Nothing was saved” only when the operation establishes that fact.
If an outcome is uncertain, say so and use the supported refresh/recovery path.
Avoid exposing internal exceptions or asking users to repeat a possibly completed
write blindly.

## Language and translation presentation

Translation embeds include a compact language and actual direction note, such
as **Chinese · English → Chinese**. Keep one action group per result, including
when a long result spans numbered embeds. Correction suggestions preserve the
original input and clearly label which spelling each action uses. Explain that
confirming a spelling produces a corrected translation and does not add a card.

Use the shared Chinese display formatter for the applicable profile's **Both**,
**Simplified only** or **Traditional only** choice. Both preserves paired forms
and their established order, while sentence text retains its original script. Prefer dictionary word forms and use the existing
conversion for sentences and missing forms. Format before truncation or message
budgeting. Preserve pinyin, English, formatting, link destinations and original
editable/action values. New renders use current preferences; historical messages
are not rewritten.

Chinese display must not change example retrieval, ranking, automatic defaults or
saved sentences. Keep an open chooser's order, page, selected candidate and valid
controls stable when display settings or translated English change. Profile settings
show pending word and sentence samples through the same formatter, with a fixed
English gloss. Explain Both as “Both word forms; sentences keep their original
script.” Keep the Discord-only explanation in settings, without recurring chooser
warnings.

Keep language-specific reading behavior. Japanese uses verified inline furigana
and separate romaji; legitimate grouped readings stay grouped. When alignment is
unavailable, preserve a known whole-word reading rather than inventing individual
character readings. Chinese script preferences do not apply to Japanese.

## Mobile readability and long content

Use short paragraphs and vertically stacked sentence/English pairs. Put the
information needed to choose in both the embed and dropdown; do not require
hovering, color perception or desktop width. Keep stable numbering between a
page's candidates and options. Preserve unambiguous option values when labels
are shortened.

Paginate examples and large card reviews in bounded groups (currently five per
page). Show the current page or item range, retain draft selections across
navigation, and make the final save count describe the entire draft. Provide
**Full text** for long example content privately. Use the presentation layer's
Discord budgets for fields, labels and total messages; do not cut raw content
before language formatting or mutate the underlying sentence to fit the UI.

For web setup and VNC, preserve visibility of the remote typing area when an
input receives focus or the viewport changes. Check narrow touch layouts and
iOS Safari with a hardware keyboard when those surfaces change. Automated layout
checks do not replace that device check.

## UI review checklist

- [ ] The user can identify the target word, profile/deck and resulting card count.
- [ ] Labels and colors distinguish draft confirmation, navigation, save and discard.
- [ ] Choosing an example works independently of choosing to split meanings.
- [ ] Beginner assistance and Advanced controls preserve the same save semantics.
- [ ] Pending, empty, loading, unavailable, success and error states explain the next step.
- [ ] Long content, pagination, script modes and translation fallbacks remain readable.
- [ ] Owner, stale, expired and rapid interactions cannot save the wrong draft or spam a channel.
- [ ] Display changes preserve original action values, language behavior and Anki data.
- [ ] Relevant owner tests cover changed behavior; required device checks are recorded honestly.

See the [testing policy](testing-policy.md),
[Discord command guide](../../anki_builder_app/interfaces/discord/commands/README.md)
and [card workflows](../architecture/card-workflows.md) for implementation owners
and verification boundaries.
