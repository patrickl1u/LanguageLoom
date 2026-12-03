# Onboarding, synchronization, and recovery

Onboarding prepares an account and study target before the user can write cards. Later, a card write and its synchronization have separate outcomes: a failed sync does not mean the card was never saved. The gateway controls Anki access, and persisted job records let recovery continue after an interruption. Operational recovery steps remain in the linked runbooks.

## Onboarding and registration

A setup request leads to operator approval, a one-use browser claim, isolated
AnkiWeb registration, and initial synchronization. The target becomes usable
only after the required initial download completes.

### Claim the setup session

Start registration through the configured onboarding service. The resulting setup session binds the browser to the Discord account and a disposable Anki registration instance.

### Browser and mobile registration controls

Admin registration and
end-user onboarding mount the same noVNC keyboard controller. It forwards
native mobile text and explicit navigation keys through noVNC's public key API,
enables input only while the remote session is connected, and clears the local
capture field immediately after each forwarded input event. On touch devices
and narrow layouts, opening the keyboard moves the existing connected VNC
screen into a focused dialog with compact controls below it. The dialog follows
the visual viewport above the native keyboard, including scroll offsets, while
preserving pinch zoom. Closing it restores the inline console and page position;
disconnect, timeout and page exit also clear input and release viewport listeners.
Each opening initializes fresh bounds even when already zoomed. Physical Tab
and Escape navigate or close the dialog; explicit Tab/Esc buttons control Anki.
Desktop input remains inline.

### Deadlines and instance cleanup

The registration session's absolute expiry also ends its remote desktop (VNC)
session. TCP connection attempts have their own bounds; at expiry, the server
cancels both directions of the relay.

Expiration and cancellation quarantine the shared registration instance,
claim a durable cleanup lease, and reset the temporary Anki collection through
the serialized gateway before making that instance available again. Failed or
interrupted cleanup remains unavailable, is retried before a future allocation,
and is visible to operators with an explicit recovery action. A save claims the
session before exporting credentials, so deadline cleanup cannot race an
in-progress finish; an abandoned finish claim is quarantined after its lease.
Newly seeded instances also require an initial reset, which protects deployments
where the registration Anki volume outlives the runtime database. The shared
browser controller reports the timeout and reloads the page so another clean
session can be acquired.

### Publish the account and initial target

Onboarding creates an account bound to `AnkiBuilderUser-<discord-user-id>` and
one disabled initial target. Successful registration enables the target and
queues a sync job in the same database transaction. A **lease** is a worker's
expiring, token-identified claim to that job. Enabling the target does not yet
permit card writes; the initial download must complete first.

Approval, language selection, and registration publication each recheck the
authoritative state inside their transaction. Approval cannot replace an
existing account. A configuring request may use only the untouched
`unregistered` account and disabled target originally created for it.

Active sync leases, unfinished sync or mutation recovery, and unresolved
mutation outcomes block every onboarding publication. This prevents settings
imports, recovery, or stale browser requests from overwriting newer credentials,
target routing, or maintenance state owned by another operation.

### Initial download and provisioning

The sync worker loads only the account's physical profile,
downloads its AnkiWeb collection, creates the selected deck if absent, and
creates the canonical Chinese or Japanese note type if absent. Compatible
existing models receive only declared additive field and back-template
migrations; incompatible models fail provisioning without mutation. The
account remains in an explicit
`syncing` registration state until leased completion atomically promotes it to
`registered`, so card and practice workflows cannot write into a profile before
its required initial download.

## Gateway-owned synchronization

The gateway starts and observes sync while it owns the runtime. It does not
release the runtime for another profile until the job has finished or a stop
has been confirmed. **Quarantine** makes a runtime unavailable when its work
cannot safely be accounted for.

The profile-management add-on disables Anki's autonomous startup, shutdown,
and periodic media synchronization for every physical profile. Every owned
operation carries the account's persisted AnkiWeb state to the gateway. The
profile-load action validates that state before switching profiles, then applies
it only when the loaded physical profile has no sync authentication. Existing
physical authentication, including its host number and current credentials, is
preserved. This atomic load contract has no process-global pending state that
could leak into a later session.

Collection and media sync are explicit gateway
operations performed while the runtime lane is owned. A gateway sync request
generates one opaque job id and calls the add-on's collection, media-only or
full-download start action. Media-only continuation uses `ankiBuilderMediaSyncStart`
without first reconciling the collection. The add-on schedules collection and full-download work through
Anki's `TaskManager` rather than blocking the Qt or AnkiConnect thread. The
gateway polls typed status snapshots while retaining both the fenced session
and its runtime lane. If the caller deadline expires, it requests abort and
continues polling until the job is terminal. A runtime is quarantined when an
abort cannot be confirmed, preventing a later profile load from racing unknown
collection work.

The add-on also exposes the current job snapshot without changing it. If the
gateway process restarts while Anki still owns a job, the next profile-bound
session inspects that exact job id, requests its abort, and waits for a terminal
snapshot before loading any profile. It quarantines the runtime when the orphan
cannot be inspected or stopped. It never guesses a replacement job id or
blindly releases the lane.

### Collection and media completion

Collection synchronization and media completion are tracked separately. When
`ANKI_SYNC_AFTER_WRITE` is enabled, ordinary card, edit, Auto-Split, and undo
operations follow this sequence:

1. Run collection-only sync in the final fenced repository session, before any
   Anki mutation. A retryable failure, full-sync-required response, or other
   non-retryable response stops the operation without saving. Full download is
   never an automatic fallback.
2. Carry the successful preflight receipt with the mutation result.
3. After the local commit, run foreground collection-only sync and track its
   persisted recovery state. The same flag controls this post-write stage.
4. After card verification, persist and claim the exact media job, then try a
   ten-second media-only upload in the same owned session. If unfinished, its
   durable queue lease yields to later sixty-second media-only attempts.

Anki may start media work during a collection-and-media job. The add-on observes
that work from a worker task; it never sleeps on the main thread. Durable sync
workers use media-only slices, so collection latency cannot consume their
upload budget. Confirmed cancellation requeues continuation without using a
failure attempt; real errors retain bounded retry and backoff. Unconfirmed
abort keeps the runtime fenced. Full download is an explicit mode, allowed only through
the guarded empty-local-collection or server-authoritative recovery paths.

Discord confirmations report pending audio and update the same message when
upload finishes. Observers read the owner-bound durable mutation receipt every
five seconds, follow queue coalescing, and stop after ten minutes or when their
message is replaced/deleted. They do not own the upload. `/anki_status` privately
reads persisted account status, including after bot restart, without starting
another sync. Successful upload tells the user to sync their Anki app to download
the card and audio. Failed audio upload never means the card should be added again.

## Durable jobs and mutation outcomes

Queue leases identify the current worker. Mutation records distinguish an
intended write, a committed write, and its synchronization outcome. A later
worker must respect those records before continuing work.

### Queue ownership

Persisted AnkiWeb sync jobs use token-owned expiring leases. Claims, retries,
and expired-lease recovery are atomic SQLite transactions. Workers renew their
leases before long Anki operations. Completion requires the current token, so
an expired worker cannot acknowledge a job reclaimed by another process.

| Work kind | Responsibility |
| --- | --- |
| Account | Onboarding and operator-requested reconciliation, including guarded full download, target provisioning, and sync-state export |
| Mutation recovery | Collection reconciliation for an already committed card write; full download is forbidden |
| Media | One bounded continuation slice, rescheduled while media remains pending |

### Pre-write validation and mutation intent

The persisted sync state is established before the workflow receives an Anki
client, so a missing or malformed stored credential fails before any note or
card mutation. When `ANKI_SYNC_AFTER_WRITE` is enabled, the explicit pre-write
collection sync then establishes whether the local mutation may begin.

Immediately before the first possible Anki write,
the application persists one globally exclusive `armed` mutation intent for the
user. That atomic arm compares the captured account id, runtime, physical
profile, registration credentials, and complete study-target snapshot. Schema
migration 22 enforces the intent's exclusivity in SQLite. A failed compound
write finalizes that intent as blocked without collection sync or queue upload;
verified compensation finalizes it as no changes.

### Committed writes and post-write recovery

Once Anki commits a complete write, the application records that commit
separately from the sync outcome. With `ANKI_SYNC_AFTER_WRITE` enabled, it
persists a recovery job and a pending mutation outcome before starting
foreground collection-only sync.

| Post-write sync result | Recorded next step |
| --- | --- |
| Success | Convert mutation-recovery work to a bounded media continuation |
| Retryable collection failure | Make the work immediately eligible for mutation recovery |
| Full sync required or another non-retryable outcome | Mark the outcome blocked; retain the fact that the local write committed |

With the flag disabled, successful finalization records the local commit with
sync `not_requested` and creates no post-write recovery job. The account and
mutation-ownership checks still apply; a tracking failure remains an explicit
failure outcome rather than evidence that synchronization occurred.

Add retries find committed results through the template's stable `NoteKey`,
scoped by deck and model and checked for an exact match. Request operation ids
remain audit metadata; they are not stored as user-visible tags.

### Sync queue schema

Canonical user migration 36 adds sync-queue indexes for owner/kind/status and
recent creation order without rewriting jobs. Clone publication and cleanup
reconciliation query the destination owner's media state within their existing
transaction; unrelated recent jobs cannot hide an earlier publication. The read
recognizes pending, running, succeeded and failed media jobs without recovering
leases or changing job state. Retain a pre-migration database backup before a
later deployment: older binaries reject schema 36, so an image-only rollback
is unsupported. See the measured cleanup plan.

## Server-authoritative recovery

Server-authoritative recovery replaces the local collection with a full
download from the server. It is a guarded maintenance operation, not a write
retry. Before that destructive download, the operational gate requires a
completed encrypted backup and the exact owner, account, profile, selected
target, deck, model, and local count. It also requires an asserted minimum
authoritative card count; the downloaded collection must meet that floor before
publication.

On successful publication, one authoritative database transaction:

- Marks that user's blocked or armed local mutation outcomes
  `discarded_by_server_recovery`, retaining their mutation ids, operation names,
  commit state, and recorded failure evidence.
- Finalizes any unfinished Auto-Split family journal with a server-recovery
  receipt containing no card content.
- Enqueues the bounded media continuation.

### Maintenance ownership

Recovery records its ownership of maintenance before acquiring the shared
gateway lane. The account sync status names the exact owner as
`maintenance:profile_recovery:<operation>`; cloning uses its own
request-fingerprint owner. Gateway contexts and every authoritative database
publication must match that owner. A stale clone, recovery, queue projection,
or deletion cannot borrow or erase another operation's maintenance guard.
Updating the queue projection leaves both that owner and its maintenance
registration status untouched.

Ordering determines what an overlapping write may do:

- If maintenance starts first, a later attempt to arm a mutation is rejected.
- If the mutation is armed first, its ordinary request retains the lane until
  it exits. After the account's maintenance guard changes, that request cannot
  finalize or upload. The subsequent authoritative download replaces its local
  collection state.

Recovery rechecks the captured credentials and exact selected-target snapshot
both when entering maintenance and when publishing. It retains the verified
download session's gateway lane through the final database transaction.

## Related reading

Use the [onboarding](workflow-diagrams.md#end-user-onboarding-and-initial-sync), [registration lifecycle](workflow-diagrams.md#registration-session-and-instance-lifecycles), and [sync job](workflow-diagrams.md#gateway-owned-sync-job) diagrams to trace these transitions. Consult the recovery contracts before an operational recovery.

Return to the [architecture overview](current.md).
