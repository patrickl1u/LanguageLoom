# Runtime Workflow Diagrams

Read the [architecture overview](current.md) for the request flow in words.
The detailed contracts live in [onboarding and sync](onboarding-and-sync.md),
[runtime isolation](runtime-isolation.md), and [card workflows](card-workflows.md).

These diagrams describe the stateful application workflows that sit inside the
[deployed system](system-diagram.md). They complement the component map by
showing ownership, transaction, and serialization boundaries. The focused
references linked above contain the detailed behavioral contracts.

## End-User Onboarding And Initial Sync

```mermaid
sequenceDiagram
    actor user as Discord user
    participant bot as Discord bot
    actor admin as Administrator
    participant web as Admin and onboarding web apps
    participant db as Runtime SQLite
    participant lifecycle as Registration lifecycle
    participant registration as Registration Anki
    participant gateway as Anki runtime gateway
    participant worker as Sync queue worker
    participant main_anki as Main Anki runtime
    participant ankiweb as AnkiWeb

    user->>bot: /setup
    bot->>db: Create or read onboarding request
    db-->>bot: requested
    bot-->>user: Await administrator approval
    admin->>web: Approve request
    web->>db: Reject existing account or active sync/mutation fence
    web->>db: requested to approved

    user->>bot: /setup
    bot->>db: Issue one-use claim capability
    bot-->>user: Private message with capability link to configured onboarding origin
    user->>web: GET confirmation page
    Note over web,db: GET does not redeem the claim
    user->>web: POST claim confirmation
    web->>db: Consume claim and create hashed browser and CSRF session
    user->>web: Choose language and deck
    web->>db: Revalidate exact request and empty account slot
    web->>db: Atomically create untouched account and disabled target

    user->>web: Start registration
    web->>lifecycle: Reconcile cleanup and reserve instance
    lifecycle->>gateway: Reset quarantined instance when required
    gateway->>registration: ankiBuilderResetRegistration
    lifecycle->>db: Mark session active and instance reserved
    web-->>user: Authenticated noVNC session
    user->>registration: Sign in to AnkiWeb
    registration->>ankiweb: Authenticate
    Note over user,registration: Credentials remain inside the private VNC session

    user->>web: Finish registration
    web->>db: Session active to finishing
    web->>gateway: Open registration operation
    gateway->>registration: Export sync state
    gateway->>registration: Reset temporary registration collection
    web->>db: Revalidate exact untouched account, target, and sync/mutation fences
    web->>db: Atomically enable target, mark syncing, and enqueue job
    web->>db: Mark session finished and instance available

    worker->>db: Claim job with expiring token-owned lease
    worker->>gateway: Open background operation with stored sync state
    gateway->>main_anki: Apply sync state and load user profile
    worker->>gateway: Start collection-only sync job
    gateway->>main_anki: Start and poll TaskManager collection job
    main_anki->>ankiweb: Reconcile collection
    opt Full sync required and local profile is empty
        worker->>gateway: Start guarded full-download job
        gateway->>main_anki: Start and poll TaskManager full download
        main_anki->>ankiweb: Download authoritative collection
    end
    worker->>gateway: Provision targets and finalize
    gateway->>main_anki: Ensure deck and note type
    worker->>gateway: Final collection-only sync and bounded media slice
    gateway->>main_anki: Poll sync job through terminal or confirmed abort
    worker->>gateway: Export refreshed state
    alt Media finished inside the slice
        worker->>db: Complete job and mark account registered
    else Media remains pending
        worker->>db: Defer leased job as media continuation
    end
    web->>db: Refresh onboarding status to completed
```

Discord sends the one-time setup link privately. The claim and browser session
authorize access to the onboarding interface at the operator's configured origin.
See the [local setup](../development/setup.md).

The registration Anki deployment never becomes the user's study runtime. It is
a disposable login surface used only to obtain sync state. The main runtime
creates or loads the user's physical profile and performs the initial download.
Card and practice access remains blocked until the account is `registered` and
the owned target is enabled. Onboarding never replaces an account created by
settings or another workflow: approval requires no account, and later browser
steps require the exact `unregistered` account envelope created for that
request. Active leases, unfinished sync or recovery, and unresolved mutations
block publication in the same canonical transaction.

A transient worker failure atomically records the error and returns the job to
`pending` with bounded backoff while attempts remain. Busy admission defers without
consuming an execution attempt. A full-sync requirement is terminal immediately
and projects a `blocked` account; media-only completion cannot clear that collection
block. Each running job has an expiring lease, and completion is accepted only
from the current lease owner. Pending work also blocks account replacement, so a
previous connection's queued job cannot run against the replacement profile.

Automatic full download is limited to initial setup of a newly isolated,
version-bound account profile, with an empty-note check as an additional safeguard.
An established or legacy profile is never automatically replaced merely because
it has zero notes: local deletions are changes too. Existing-account recovery must
preserve collection/media and reconcile local-only changes separately; there is no
automatic full upload. A blocked Discord account gets recovery guidance before
Add processing, while read access and explicit `/anki_sync` remain available.
Successful ordinary sync can clear a repaired connection's stale blocked status.

The durable write preflight checks the current account credentials, physical
profile and target snapshot before sync, and repeats the fence before mutation.
Stale preflight results must not update the replacement account. Existing card
views remain available after a failed save, except when an account/target change
requires a fresh request. Committed-but-unsynced changes retain their existing
durable recovery status rather than being reported as not added.

`last_successful_sync_at` records successful collection synchronization separately
from legacy `last_sync_at` activity, which can include failure or scheduling.
Media-only success and failed attempts do not advance collection success. The new
field starts unknown for historical accounts and resets on physical account
replacement; old activity timestamps are not backfilled as successful syncs.

## Trusted Admin Acting-User Selection

```mermaid
sequenceDiagram
    actor admin as Administrator
    participant web as Admin web app
    participant sessions as Operator session repository
    participant users as Canonical user repository
    participant audit as Audit log

    admin->>web: Open admin surface
    web->>sessions: Resolve opaque server session
    sessions-->>web: No acting user selected
    web-->>admin: Admin controls only
    admin->>web: Select persisted user
    web->>users: Validate active canonical identity
    users-->>web: Application user and Discord identity
    web->>sessions: Store selected application user and rotate CSRF token
    sessions->>audit: Append selection event
    web-->>admin: Study navigation for selected user
    admin->>web: Run privileged mutation
    web->>audit: Record trusted session fingerprint and affected user
```

The operator’s private network and access controls protect the administration interface. Browser
sessions do not create a synthetic application user, and selecting a study
user does not make that user the administrator actor. With no selection, study
routes reject the request while administration pages remain available.

## Registration Session And Instance Lifecycles

Registration sessions describe a browser user's progress. Registration
instances describe whether a shared temporary Anki process is safe to allocate.
They are intentionally separate state machines.

### Browser Session State

```mermaid
flowchart LR
    none([No session])
    active[active]
    finishing[finishing]
    finished([finished])
    canceled([canceled])
    expired([expired])

    none -->|reserve available instance| active
    active -->|begin save claim| finishing
    finishing -->|export, reset, and queue succeed| finished
    finishing -->|save fails before deadline| active
    active -->|user cancels| canceled
    active -->|absolute deadline| expired
    finishing -->|finish lease abandoned or deadline passed| expired
```

Moving to `finishing` is an atomic claim. It prevents timeout cleanup from
racing credential export and queue creation. A recoverable save failure returns
the session to `active` only while its original absolute deadline remains.

### Shared Instance State

```mermaid
flowchart LR
    seeded([Newly seeded configuration])
    cleanup_required[cleanup_required]
    cleaning[cleaning]
    available[available]
    reserved[reserved]

    seeded -->|initial quarantine| cleanup_required
    cleanup_required -->|claim cleanup lease| cleaning
    cleaning -->|gateway reset succeeds| available
    cleaning -->|reset fails or lease expires| cleanup_required
    available -->|start browser session| reserved
    reserved -->|successful finish after explicit reset| available
    reserved -->|cancel or timeout| cleanup_required
    reserved -->|orphan or abandoned finish| cleanup_required
```

A terminal browser state does not by itself make an instance reusable.
Cancellation, expiry, missing session ownership, and abandoned finish claims
quarantine the instance. A token-owned cleanup lease must reset it through the
serialized gateway before it returns to `available`. Failed cleanup stays
quarantined and is exposed to the administrator recovery action.

The browser VNC relay uses the session's absolute expiry as its deadline. Its
TCP connection attempt has a separate shorter bound. At expiry, both relay
directions are canceled and lifecycle cleanup starts; a disconnected browser
does not silently extend the session.

## Multi-User Anki Runtime Operation

```mermaid
sequenceDiagram
    participant caller as Discord, web, onboarding, or worker
    participant composition as Dishka composition
    participant gateway as Anki runtime gateway
    participant db as Runtime SQLite
    participant lane as Per-runtime lane
    participant anki as Anki and AnkiConnect

    caller->>composition: Resolve injected operation dependencies
    Note over caller,composition: Request interfaces use request scope while workers use app-scoped services
    composition-->>caller: Profile or operation services and gateway client
    caller->>gateway: Open AnkiOperationContext
    gateway->>db: Resolve runtime and validate the supplied binding
    Note over gateway,db: Profile-bound work carries actor, app user, account, runtime, physical profile, and target
    Note over gateway,db: Registration and readiness operations are explicitly profile-free
    gateway->>lane: Queue by priority with background aging
    lane-->>gateway: Exclusive runtime ownership
    opt Profile-bound operation
        gateway->>anki: Wait for profile-switch readiness
        opt Stored account sync state supplied
            gateway->>anki: Apply sync state
        end
        gateway->>anki: Load existing or user profile
    end
    gateway-->>caller: Fenced session client
    loop One bounded read-modify-write operation
        caller->>gateway: Invoke action in session
        gateway->>anki: AnkiConnect action
        anki-->>gateway: Result
        gateway-->>caller: Result
    end
    caller->>gateway: Close session
    opt Normal user operation
        gateway->>anki: Unload to idle profile
    end
    gateway->>lane: Release runtime
```

The gateway process is the only direct AnkiConnect owner. It rejects mismatched
account, user, runtime, profile, and target identities before taking the lane.
Interactive work has queue priority, but waiting background work ages to prevent
starvation. Different runtime ids can proceed concurrently; operations targeting
the same physical Anki runtime cannot.

Profile-control actions have a bounded, idempotent retry policy because Anki may
close a connection during a profile transition. Note, card, deck, and media
mutations are never automatically replayed. Sync job-control requests can be
retried with the same opaque job id; they do not start a second underlying sync.
Fenced sessions also have idle and hard expiration limits.

## Gateway-Owned Sync Job

```mermaid
sequenceDiagram
    participant caller as Card workflow or sync worker
    participant gateway as Anki runtime gateway
    participant lane as Per-runtime lane
    participant addon as AnkiConnect sync add-on
    participant taskman as Anki TaskManager worker
    participant backend as AnkiWeb and media backend

    caller->>gateway: Sync with explicit mode and deadline
    gateway->>lane: Retain exclusive session ownership
    gateway->>gateway: Generate opaque job id
    alt Media-only continuation
        gateway->>addon: ankiBuilderMediaSyncStart jobId
        addon-->>gateway: Nonterminal media snapshot
    else Collection or guarded full download
        alt Collection or collection-and-media
            gateway->>addon: ankiBuilderSyncStart jobId and syncMedia
        else Guarded full download
            gateway->>addon: ankiBuilderFullDownloadStart jobId
        end
        addon->>taskman: Schedule collection worker
        addon-->>gateway: Nonterminal collection snapshot
        taskman->>backend: Reconcile collection
        taskman-->>addon: Main-thread completion callback
        opt Full download is required and authorized
            addon->>taskman: Schedule full-download worker
            taskman->>backend: Download authoritative collection
            taskman-->>addon: Main-thread reopen callback
        end
    end
    opt Media mode is enabled
        addon->>taskman: Schedule worker-side media monitor
        taskman->>backend: Continue media transfer and poll state off the main thread
        taskman-->>addon: Main-thread terminal callback
    end
    loop Until terminal snapshot or caller deadline
        gateway->>addon: ankiBuilderSyncStatus jobId
        addon-->>gateway: Typed phase, result, or error
    end
    alt Job completes or fails
        gateway-->>caller: Typed terminal result
    else Deadline expires
        gateway->>addon: ankiBuilderSyncAbort jobId
        loop During bounded abort grace
            gateway->>addon: ankiBuilderSyncStatus jobId
            addon-->>gateway: Aborting or terminal snapshot
        end
        alt Terminal cancellation confirmed
            gateway-->>caller: Retryable deadline result
        else Terminal state cannot be confirmed
            gateway->>gateway: Quarantine runtime and fail closed
            gateway-->>caller: Non-retryable quarantined result
        end
    end
    gateway->>lane: Release only after terminal state or quarantine
```

The gateway rejects raw sync-control actions on its generic invoke route. The
job id makes start idempotent, while the operation and snapshot schema prevent
a retry from attaching to different work. The lane remains owned across start,
status polling, abort, and terminal confirmation, so no profile can be unloaded
or loaded while the add-on may still hold its collection.

After a gateway restart, the next profile-bound session queries the add-on's
current-job snapshot. A nonterminal orphan is aborted by its returned job id and
polled to terminal before profile load; an uninspectable or unstoppable orphan
quarantines the runtime. A start action is retried only for a retryable transport
failure and always with the same id. A definitive add-on rejection is not
replayed.

Foreground post-write work first selects collection-only mode, verifies the card,
then claims a durable media job for a ten-second upload attempt. Account queue jobs own
onboarding and operator-requested reconciliation and may perform guarded full
download and provisioning. Mutation-recovery jobs reconcile an already
committed write without full download. Media-continuation jobs select
media-only mode with a sixty-second deadline; confirmed cancellation means
media remains pending and the leased queue reschedules another slice.

## Controlled Pod Termination

```mermaid
sequenceDiagram
    participant kube as Kubernetes
    participant endpoints as Service admission
    participant app as Application containers
    participant bot as Discord bot preStop
    participant gateway as Anki runtime gateway
    participant drain as Anki preStop drain
    participant addon as AnkiConnect sync add-on
    participant anki as Headless Anki

    kube->>endpoints: Mark pod terminating and remove normal admission
    par Application shutdown
        kube->>app: Send TERM and stop accepting new work
        kube->>bot: Withdraw readiness and arm 60-second watchdog
        bot->>app: Send TERM to the bot process
        app->>app: Close Discord transport, then owned services
        alt Bot close or worker exit stalls
            bot->>app: Send KILL after 60 seconds
        end
    and Anki drain
        kube->>gateway: Run gateway drain preStop
        gateway->>gateway: Latch admission and reject new sessions/invokes/syncs
        gateway->>gateway: Wait for pre-latch operations to finish
        gateway-->>drain: Publish shared quiescent marker
        kube->>drain: Run wait-for-idle helper
        drain->>addon: Latch sync and profile-control admission
        loop At most 650 seconds
            drain->>addon: Query current sync snapshot
            drain->>addon: Query profile-switch readiness
            alt No active job and profile is ready
                addon-->>drain: Safe idle state
            else Both queries unreachable for three consecutive polls
                drain-->>kube: Fail hook early and continue termination
            else Work remains active or response is invalid
                addon-->>drain: Keep waiting without logging response
            end
        end
        alt Safe idle state observed
            drain-->>kube: Complete hook successfully
        else Drain budget expires or AnkiConnect stays unreachable
            drain-->>kube: Fail hook and continue bounded termination
        end
        opt Production safe idle state observed
            drain-->>drain: Arm 60-second hard-stop watchdog
        end
        kube->>anki: Send TERM after preStop
        alt Anki graceful close stalls
            drain->>anki: Send KILL after 60 seconds
        end
    end
```

The gateway `preStop` hook atomically rejects new sessions, invokes, and syncs,
then waits until work admitted before the latch has completed. It publishes a
shared quiescent marker only after the aggregate in-flight count reaches zero;
gateway startup removes a stale marker before accepting traffic. The Anki hook
requires that proof, then latches the add-on against new sync and profile-control
work before it samples idle state. Status and abort calls for an existing sync
remain available so admitted work can finish safely.

The helper then calls AnkiConnect directly. It depends only on Bash and core
utilities, never prints add-on responses, and treats malformed JSON, add-on
errors, an active job, or profile-switch unavailability as not idle for the full
drain budget. A whole poll counts as unreachable only when both AnkiConnect
requests fail at the transport boundary. Three consecutive unreachable polls
fail the hook early; any successful request resets that streak. Each complete
request, including socket connection, request write, and response read, has a
five-second deadline, so a wedged loopback service normally reaches this early
exit within about 30 seconds. The normal 650-second budget leaves 70 seconds inside
`terminationGracePeriodSeconds: 720` for Anki shutdown. After a confirmed safe
idle drain in production, the helper arms a detached 60-second watchdog before
returning so Anki's normal SIGTERM collection-close path gets most of that
allowance, but a stalled Qt shutdown cannot consume the full pod grace period.
Registration Anki does not arm this watchdog because a VNC user can initiate
desktop work outside the gateway fence; it relies on graceful TERM and the
original 720-second Kubernetes deadline. Failed drains do not arm the additional
watchdog; Kubernetes' original deadline still runs from deletion and is not
reset by the hook. This covers controlled rollouts and ordinary pod deletion,
not force deletion, node loss, or a host crash.

The Discord process handles both TERM and INT on its asyncio loop. The first
signal withdraws readiness and schedules one idempotent close: it closes the
Discord transport before stopping background services, bounds cooperative
cleanup to 30 seconds, and never waits synchronously for executor workers. The
application-owned runner waits for that full close task after the Discord
transport exits, so the library context cannot cancel remaining cleanup.
Its `preStop` hook sends TERM and independently arms a detached 60-second KILL
fallback, so an uncooperative coroutine or Python worker cannot consume the
720-second pod grace period.

## Guarded Resident-Owner Recovery

```mermaid
sequenceDiagram
    actor operator as Operator
    participant cli as Recovery CLI
    participant service as ProfileRecoveryService
    participant db as Canonical runtime database
    participant destination as Dedicated Anki runtime
    participant ankiweb as AnkiWeb

    operator->>cli: Inspect the source snapshot and confirm the exact destination
    cli->>service: Authorize the recovery
    service->>db: Reserve the destination and record the maintenance fence and job
    service-->>cli: Return the authorized recovery job ID
    cli->>service: Recover the exact authorized job
    service->>db: Revalidate the authorization, fence, and reservation
    service->>destination: Prepare the dedicated destination
    destination->>ankiweb: Download the authoritative collection
    service->>destination: Verify the deck, model, and card count
    service->>db: Record collection checkpoint
    destination->>ankiweb: Download media
    service->>destination: Verify referenced media and export sync state
    alt Recovery completes
        service->>db: Complete the receipt and switch the account to the destination
        service-->>cli: Return the completed recovery receipt
    else Recovery pauses or fails
        service->>db: Retain the checkpoint and maintenance fence for resume
    end
```

## Add-Card Pipeline

```mermaid
flowchart TB
    inputs[Discord addcards, auto-add, translated Add to Anki, or web Add Cards]
    scope[Request scope resolves owned StudyProfile]
    policy[Anki access and write policy]
    parse[Line-delimited term parsing and batch limits]
    identity[Language-pack dictionary identity resolution]
    content[Injected examples, corpus evidence, definitions, images, and audio]
    candidates[Generated note candidates or canonical-form patches]
    prepare[Resolve redirects and missing canonical candidates]
    short_read[Short gateway read session when canonical lookup is required]
    final_session[Final gateway repository session]
    preflight[Collection-only preflight for an enabled mutation-sync cycle]
    blocked[Stop before mutation: nothing saved]
    partial[Block uncertain intent; no collection sync or queue upload]
    validate[Validate the preprovisioned deck and note type without mutation]
    conflicts[Check exact note identity and split-card conflicts]
    armed[CAS exact account credentials and target snapshot; persist one exclusive ARMED intent]
    media[Store media and upsert notes]
    position[Position newly added or re-added cards]
    committed[Record committed mutation independently from sync]
    recovery[Persist durable post-write recovery for the committed mutation]
    post_sync[Foreground post-write collection-only sync]
    media_queue[Schedule bounded media continuation]
    mutation_queue[Make durable mutation recovery immediately eligible]
    result[Present result and optionally attach a scoped Discord undo action]
    confirm[Exact selective or Auto-Split family preview and confirmation]

    inputs --> scope --> policy --> parse --> identity
    identity -->|authoritative batch result| content
    identity -->|ambiguous morphology or selected senses| confirm
    confirm --> content
    content --> candidates --> prepare
    prepare -.->|only when an existing canonical note must be checked| short_read
    short_read -.-> prepare
    prepare --> final_session --> preflight
    preflight -->|retryable failure or full sync required| blocked
    preflight -->|passed or cycle disabled| validate --> conflicts --> armed --> media --> position --> committed
    media -.->|partial or uncertain write| partial
    committed -->|mutation sync disabled| result
    committed -->|mutation sync enabled| recovery --> post_sync --> result
    post_sync -.->|collection synchronized| media_queue
    post_sync -.->|retryable failure| mutation_queue
```

Parsing, dictionary lookup, corpus and LLM work, image selection, and audio
synthesis happen before the final Anki repository session. Redirect preparation
may open a short read session, but it releases that session before generating a
missing canonical candidate. Only the final preflight, validation, mutation,
and completion sequence holds the serialized runtime lane. Ordinary repository
sessions do not provision or migrate targets implicitly; explicit target
lifecycle operations own those changes.

The language pack owns dictionary identity and alternate-form rules; the card
template owns fields and note-key behavior. Existing sense-split siblings block
an unsplit add. Media and notes are written through the same profile-scoped
repository, and `ANKI_SYNC_AFTER_WRITE` controls whether the final repository
performs the whole mutation-sync cycle: a collection-only preflight before any
Anki mutation, followed by durable recovery tracking and a foreground
collection-only completion sync after a successful local commit. A failed,
full-sync-required, or non-retryable preflight stops before media, note, card,
tag, scheduling, or undo changes and reports that nothing was saved. The same
gate applies to edit, Auto-Split family, and undo workflows. Post-write state
records synchronized, media-pending, retry-pending, or blocked without turning
a known local commit into an add failure. Successful post-write collection sync
converts the recovery work into bounded media continuation; retryable failure
makes the same mutation-recovery job immediately eligible. Every possible first
write is preceded by a durable per-user `armed` intent. A later partial failure
is blocked with no collection sync and no recovery upload; only a complete
commit enters foreground post-write sync. The arm transaction also proves that
the account credentials and full target snapshot still equal those captured by
the request, so a metadata change that wins after preflight stops the write.

## Related References

- [System Architecture Diagram](system-diagram.md)
- [Current Architecture](current.md)
- [Onboarding and synchronization contracts](onboarding-and-sync.md)
- [Runtime ownership contracts](runtime-isolation.md)
- [Card workflow contracts](card-workflows.md)
- [local setup](../development/setup.md)
- [Application Package Guide](../../anki_builder_app/README.md)
