# Auto-Split recommendations and review

Auto-Split proposes how to divide dictionary meanings among cards. The user reviews that proposal before an explicit confirmation can save it. A **family** is the related set of cards handled by the split workflow; confirmation is tied to the reviewed revision so an old preview cannot authorize a newer draft. Discord offers Auto-Split only to Advanced Chinese profiles. Deployment authority remains with the release contracts.

## Policy and provider boundaries

`content/auto_split/` owns the decision rules. Its immutable requests and
proposals carry reason codes, gate codes, and full SHA-256 versioned sense
identities. It checks local eligibility, ranks corpus candidates, and applies
deterministic language and sentence gates. It also owns metamorphic
transformations (controlled changes used to test consistency), strict reviewer
and critic schemas, and proposal validation that rejects invalid results.

The core imports only narrow corpus contracts. It performs no environment,
filesystem, network, Discord, repository, or Anki work. The read-only provider
runtime supplies the external dependencies:

- It calls `CorpusServiceClient` through the direct v2 port, never through the
  composite or OPUS provider.
- It verifies the preprovisioned HanLP artifact before loading it lazily.
- It calls Ollama through `ExternalHttpOllamaClient`, the neutral HTTP adapter.

Profile-scoped JSON outcomes are bounded and published atomically.
An app-scoped coordinator, which creates no threads, deduplicates work for one
active cache key. A request-scoped `AutoSplitService` binds the study profile
and Discord context. Cache hits still verify the exact active corpus release,
although they may bypass temporary HanLP or Ollama unavailability.

## Review and save

`deck_content.workflows.auto_split_review` turns a validated, complete
assignment of examples to senses into active and needs-review states, called
**dispositions**. Discord stores immutable dispositions and proposal provenance
without card content beside the session state. Both Add and Rebuild apply a
proposal through the revision-checked session method; there is no unguarded
replacement API.

The review flow preserves explicit choices:

1. Resolve every unmatched sense by choosing a retained example, explicitly
   suspending it, or omitting it.
2. `Review Cards & Save` shows every final active, suspended, and omitted card
   before a write. Sense selectors include state, part of speech, sense number,
   and a bounded definition. A bounded summary keeps all current selections
   visible when the menu is closed or paged.
3. From disposition review or the final preview, an active sense may open
   `Change Example`. That revision-bound picker searches only the visible sense,
   retains its current choice, and excludes sentences already used by siblings.
   It changes nothing until the user chooses an available candidate or enters a
   custom sentence.
4. Only `Confirm & Save Auto-Split` may acquire the atomic confirmation claim
   for the reviewed revision. `SenseSplitCardWorkflow` then owns the journaled
   family write and compensation.

A changed example is labeled manually selected and unconfirmed by Auto-Split.
Sibling examples, dispositions, pronunciation, definitions, and the owner of a
studied rebuild's schedule stay unchanged. Active corpus cards retain
`ExampleSource=corpus` and their specific `ExampleFlag`, such as UNPC, WMT, or
zhwiki. Recommendation and review display themselves never mutate Anki.

## Discord availability and difficulty

Discord exposes Auto-Split only for Advanced Chinese profiles. Eligible new-family
add previews show **Auto-Split** as the primary action alongside **Keep as one
card** and **Split by meaning**.
It opens recommendations for explicit review and confirmation; it does not save.

The manual routes separate card structure from sentence selection. Keeping
meanings together retains all definitions within each dictionary entry, while
separate entries retain separate card identities and chosen sentences. The
whole-entry draft is separate from sense selections and uses injected manual
lookup and reviewed-save services. Definition tools are under **More options**.
Reading or definition changes invalidate the draft; card-status refreshes retain
choices only while their card identities and definitions match. Both initial
delivery and background publication render the view's current mode.
Operational failures restore the
originating preview and report accurate, private availability feedback.

Rebuild retains its existing **Review Auto-Split** navigation. Add and
Rebuild previews capture their own profile's difficulty; Beginner previews omit
the control while retaining manual sense and example selection. A new preview
reflects a changed preference without rewriting already displayed examples.
The proposal callback rechecks the current profile, so a stale Advanced control
cannot start Auto-Split after the profile switches to Beginner.

### Internal difficulty policy

Both Auto-Split modes retain the same two-candidate semantic-review shortlist.
Only after acceptance does Beginner prefer easier assignments, preserving every
baseline-covered sense and unique sibling sentences. Advanced does not perform
readability work; its existing lookup and rank order is unchanged. The internal
Beginner reranker is retained but is not offered by these Discord controls.

## Configuration and activation

Source configuration describes intended exposure. An attestation or configured
flag does not establish live activation; the release process still requires a
one-use approval and an explicit deployment.

Configuration is disabled by default. An operator can configure the audience.
The same policy controls button visibility and service admission. Requests
still pass profile and write authorization before proposal generation.

## Related reading

See [card workflows](card-workflows.md), [sync outcomes](onboarding-and-sync.md#durable-jobs-and-mutation-outcomes), and the production release contracts for the write and release boundaries. The [Beginner manual selector](beginner-examples.md) is a separate workflow.

Return to the [architecture overview](current.md).
