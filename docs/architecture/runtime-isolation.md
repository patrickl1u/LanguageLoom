# Runtime isolation and ownership

The gateway lets one operation at a time use each physical Anki runtime. It checks the request's account and study target before allowing collection access. Its **lane** is exclusive access to that runtime; a **fenced session** is an expiring ownership claim that an old or mismatched caller cannot reuse. These rules protect collection ownership during profile switching, background work, and shutdown.

## Runtime identity and bootstrap

`AnkiRuntime` is the stable transport identity. Accounts reference a runtime id
instead of treating an AnkiConnect URL as account identity, and study targets
resolve through those account assignments. Deployment bootstrap applies the
versioned SQLite migrations once and seeds the configured primary and
registration runtimes before bot, web, or gateway startup. Bootstrap
transactionally rebinds migration-generated runtime ids to configured ids
without losing account assignments, but rejects endpoint collisions between
two already configured runtimes. Live repositories validate the migrated
schema and never run implicit constructor migrations.

## Gateway sessions and authorization

Bot, web, registration, practice, and sync workflows open an
`AnkiOperationContext` through the internal gateway. One gateway session owns
the complete profile load, related read-modify-write sequence, and unload.
Sessions are fenced and expire after bounded idle and hard timeouts. Operations
serialize per runtime with interactive priority, bounded queue waits, and
aging for durable background work; separate runtime ids can proceed in
parallel.

Every live `AnkiOperationContext` identifies the account, app user, runtime,
physical profile, and study target. The gateway checks that they still belong
together at three points:

1. Before entering the runtime lane.
2. After waiting for that lane.
3. Under the session invocation lock, immediately before each Anki action or
   synchronization start.

Each check also requires the captured registration state, authoritative
credentials, and any maintenance owner to match. A profile name alone therefore
cannot authorize collection access. One user's target cannot be used with
another user's account.

Read-only gateway sessions allow `areSuspended` so preview/card-state refreshes
can distinguish suspended and active existing cards. Both the gateway client
and server enforce the same allowlist. Suspension changes, other writes and
sync remain forbidden, including inside a `multi` request; refreshing a preview
does not retry its save.

### Discord admission and waiting

Discord first checks personal ownership, the configured user allowlist, and
completed registration. It does not reject a request solely because the account
shows `blocked`: an active, healthy write also reports that state while its
persisted write intent is `armed`.

An overlapping Add waits at the gateway for at most five minutes cumulatively
across request sessions. It resumes automatically when admitted. Before sync or
mutation, the coordinator then checks the authoritative mutation records and
the current account/target relationship. An abandoned armed intent or a blocked
committed mutation still prevents writes; waiting does not clear either guard.
Pending verification gets a distinct retry-later response and never causes an
automatic write replay.

Timeout, incomplete setup, and required recovery have user guidance without
private content and a fixed set of allowed diagnostic reasons. Add entrypoints
correlate failures using a hash of the request ID, not card contents or
credentials. Admission does not change queue-position ordering.

## Profile switching

The gateway waits for Anki's background work before loading or unloading a
profile. Its limited retries apply to repeatable profile-control operations,
not to card writes or the underlying synchronization operation.

### Wait for background work to finish

The add-on refuses profile switches and registration resets while either its
sync job or Anki's backend reports active background or media work, so it never
closes a collection still referenced by an asynchronous Anki task. It exposes
that state through `ankiBuilderProfileSwitchStatus`; while holding the runtime
lane, the gateway polls this explicit contract between Anki event-loop turns
before every profile load and unload. The wait has configured timeout and poll
bounds, so consecutive user operations absorb short Anki background work
without blind sleeps or an unbounded retry loop.

### Retry only idempotent profile control

Anki can close an HTTP connection while a profile transition completes. The
gateway therefore retries only its idempotent profile-control actions, including
readiness, profile load with missing-auth repair, and unload, for at most three
attempts inside the same profile-switch deadline. It never applies this retry
policy to note, card, deck, media, or raw sync mutations. Exhausted or rejected
profile control returns a typed runtime-unavailable response and releases the
runtime lane. Sync job-control requests may be repeated only with the same
gateway job id; the underlying sync operation is not replayed.

### Neutral idle profile

The production idle profile is the neutral `AnkiBuilderIdle` profile and has no
application owner or study target. Existing users, including the resident
collection owner, are represented by ordinary persisted identity, account,
physical profile, target, and selection rows. Bootstrap configures runtime
metadata and applies schema migrations; it does not adopt, rewrite, or protect
one user's state. Preserving the canonical runtime database and Anki data PVCs
preserves those users without onboarding or copying their collections. The
profile-control addon creates the neutral idle profile on its first unload if
it is not already present; owned profiles still use existing-only loads. An
existing account may therefore remain bound to the physical `User 1` profile.
That name grants no authority: the gateway requires the matching persisted
application user and account before it will load the profile, so another user
cannot reach it by supplying or selecting the same name.

## Runtime data and concurrency

Live Discord workflows keep mutable LLM caches and generated media under
`runtime/<env>/profiles/<profile>/<language-pack>/<card-template>/`, so each
profile has its own data.

Audit events go to the runtime SQLite database. When a unit of work is active,
the event is saved in the same transaction as the mutation it describes. The
production audit interface is write-only; it has no event reader. Provider
diagnostics go to structured JSON events on stdout. JSON caches use
interprocess file locks and atomic replacement.

Configuration bootstrap parses an immutable blocking-work capacity owned by
`concurrency/config.py`. Before serving requests, bot and web install the
bounded thread executor owned by `concurrency/blocking.py`. This limits queued
provider work submitted through `asyncio.to_thread`.

## Deployment and health boundaries

The shared runtime supports one replica. Readiness distinguishes normal busy
work from an unavailable runtime; a successful process probe alone does not
prove that Anki can serve a request.

Production also carries the expected public Discord bot user id in its
environment overlay. Discord login is accepted only when the authenticated
client user matches it. This guard runs before command synchronization,
background tasks, and readiness publication, preventing an accidentally
supplied staging or retired bot token from presenting a healthy production
process.

The deployed shared runtime is intentionally single replica with a `Recreate`
strategy. Gateway lanes are process-local and the physical Anki collection is a
single-writer resource; horizontal replicas are not supported by this topology.
Gateway `/health` is process-only and performs no Anki call or session cleanup;
abandoned-session cleanup runs in the gateway lifecycle reaper. Gateway
`/ready` enters a short, profile-free background session for the configured
primary runtime and validates both AnkiConnect and the profile-management
add-on when the lane is free. An already-owned runtime lane returns
`runtime_state=busy` with HTTP 200, because expected serialized work is ready
service rather than dependency failure. An unavailable or quarantined runtime
returns HTTP 503.

The main Anki container has a TCP startup probe only. Its raw AnkiConnect port
is not a readiness or liveness authority: valid collection, full-download, and
media work can outlive probe thresholds, and a probe-triggered restart could
interrupt the single writer. The gateway owns post-start semantic readiness,
while a real Anki process exit is still restarted by the pod restart policy.
Registration Anki retains startup and readiness probes for allocation but has
no raw TCP liveness probe, so a slow interactive sign-in is not killed.

### Controlled termination

During controlled pod termination, Kubernetes first removes the pod from normal
service admission and the application containers stop accepting work. The Anki
container's `preStop` helper then polls only the add-on's current-job and
profile-switch readiness actions. It waits at most 650 seconds inside a
720-second pod termination grace period, logs no response body or credential,
and exits unsuccessfully if the add-on never reaches a safe idle state. This
protects normal rollouts without claiming that a node failure or forced deletion
is recoverable in process.

### Disposable CI coverage

The optional live AnkiConnect tests use a disposable service. See the
[test suite guide](../../tests/README.md) for setup.

## Related reading

See the [runtime operation diagram](workflow-diagrams.md#multi-user-anki-runtime-operation). [Synchronization and recovery](onboarding-and-sync.md) owns sync jobs and mutation fences; [card workflows](card-workflows.md) owns the changes made within an admitted session.

Return to the [architecture overview](current.md).
