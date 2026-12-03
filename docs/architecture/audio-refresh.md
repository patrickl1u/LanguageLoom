# Refresh existing deck audio

Audio refresh runs in the background for an existing personal Chinese profile. Open `/profile settings`, save the desired voice, then choose **Update
existing audio** and confirm the profile, deck and voice. Saving preferences alone
continues to affect future operations; it does not start a deck refresh.

The refresh visits notes in that profile's deck and model, including suspended
cards, and replaces recognized generated word and sentence audio. It changes only
those audio fields. Card identities, scheduling, text, pronunciation, examples and
other fields stay intact. Blank audio, recordings, known manual overrides and
unrecognized audio remain unchanged. The operation is not an audio cleanup tool.

## Progress and cancellation

Choose **View audio progress** in profile settings to reopen the current or most
recent job. Progress survives process restarts and expired Discord panels. It
reports entries processed, updated/current/preserved/failed clips, the captured
voice, waiting reasons and synchronization separately. Scanning has no percentage
until the inventory is known. No estimated completion time is promised.

Administrators can inspect **Audio refresh jobs** in the existing trusted web
administration interface. Its list, detail and polling routes read durable job
metadata only; viewing progress never acquires Anki or generates speech. Users
can inspect only their own jobs. The admin pages do not bypass the ordinary
mutation or recovery boundaries.

**Cancel refresh** stops future work; already applied changes remain. It cannot
interrupt an Anki write or inference already executing. An armed write must finish
or reach the existing recovery boundary, and completed writes still need their
normal synchronization. Saving another voice stops the old refresh before its
next write. Start a new confirmed refresh to migrate the remaining audio.

A locally applied clip may still be **syncing**. Completion is not reported until
the corresponding collection/media work settles. When complete, sync the Anki
app to download the updated media. Retry failed generation through the refresh
controls; an interrupted or uncertain write must be reconciled before retrying.
Do not add the cards again to repair an audio upload.

## Recognition and media safety

New audio provenance records bind the audio role, generation recipe, selected
voice, current field value and media bytes to a confirmed mutation. A current
manual/imported recording is preserved even if its filename resembles TTS.
Manual editor audio also creates an exact, durable protection record before its
write. If that write is interrupted, the refresh conservatively preserves any
matching field rather than treating it as legacy generated audio.

Older cards have no reliable origin flag. The refresh recomputes allowlisted
normal-generation cache keys from current card inputs and supported historical
voices. One exact sound tag must match; filename prefixes alone are insufficient.
Known cached/provenance digests are checked against stored media. Unknown recipes,
ambiguous manual input shapes, multiple tags, missing model/reference identities
and changed inputs are preserved and counted. A historical filename alone cannot
prove authorship; an imported file retaining the identical expected name is not
perfectly distinguishable without trusted byte evidence.

Compatible cached audio is reused when moving to a voice. The refresh does not
force new random synthesis under an existing filename, clear audio on failure,
or silently substitute a different backend for the selected voice. Uploaded
artifacts have immutable identities. Existing media is retained; only exact,
settled job-owned staging files are eligible for removal. Successful commits
remove their exact upload staging files. Errors retain them under
`operations/audio-refresh/<job-id>/` in the runtime root, with a content-free
`retained.json` report naming the recovery owner and a seven-day review date.
Review retained jobs against their canonical mutation outcomes before removing
those exact files; do not prune shared caches or collection media.

## Ownership and scheduling

A dedicated durable queue owns refresh requests and per-note outcomes. It does
not introduce another synchronization controller. Requests capture canonical
account, runtime, target, note-model and voice identities. Claims, cancellation
and write admission revalidate those identities. The first synthesis recipe is
bound durably to the job; changing model/reference identities stops that job
instead of mixing configurations across a restart. Duplicate starts attach to the
existing active profile job. A lease expiring is not proof that an external write
stopped: uncertain mutation identities enter recovery instead of being replayed.

The worker uses an independent executor. It reads a note in a short background
Anki session, releases that session while generating clips, then reacquires Anki
and rechecks the revision and target before changing only audio fields. Each
note completes the existing pre-write gate and intent fence, then atomically
hands its committed outcome and expected postcondition to the existing durable
sync queue before releasing Anki. The queue verifies collection state and uploads
media; another note cannot begin until the preceding collection postcondition is
verified. A media upload can continue separately. No deck-wide Anki session is
held across the refresh, and disabling sync cannot bypass this boundary.

Background IndexTTS requests yield when the model is occupied or interactive work
is pending. Only one bulk clip is outstanding. The selected runtime remains
serialized: an inference, collection sync or Anki write already started cannot
be preempted, so an interactive request can wait for that current unit. The
refresh does not reserve the bot for the duration of a deck. Queue delay and
execution time are separate diagnostics.

The web application owns the refresh runner alongside the existing sync runner;
the existing background-sync enable switch also controls whether refresh work is
drained. Shutdown drains the current unit before dependencies close. Durable
progress remains readable while runtime services are busy or unavailable.

## Schema recovery

Migration 37 adds the durable refresh tables. The retained schema-36 runtime
rejects that migration, so its restoration requires the separately authorized
narrow schema recovery, a fresh
encrypted backup and verified suspension. Re-upgrades restore eligible archived
history and provenance with unfinished jobs cancelled; users can explicitly
start a new refresh. Canonical mutation recovery remains authoritative.

## Verification and related guidance

Deterministic queue and provider tests cover cancellation, restart, voice changes,
legacy/custom recognition, fair admission, stale notes and uncertain writes.
Disposable Anki contracts verify audio-only changes, retained scheduling and
stored media bytes; the existing delivery contracts cover collection/media sync. Live external-provider and Discord interactions remain
separate staging acceptance; local fakes do not establish provider availability.

See [Chinese profile settings](users-and-profiles.md#chinese-profile-settings),
[runtime isolation](runtime-isolation.md), the [testing policy](../development/testing-policy.md)
and [UI guidance](../development/ui-guidelines.md).
