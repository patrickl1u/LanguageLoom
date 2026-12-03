# Chinese Beginner examples and offline evaluation

Beginner ranks eligible Chinese examples to help users choose simpler sentences. It preserves the original candidate records and requires explicit confirmation before saving. Harder eligible examples remain available when easier ones cannot be found. The manual selector's implemented behavior is separate from its still-incomplete offline quality qualification; Advanced, Japanese, and Auto-Split keep the boundaries described below.

## Profile difficulty and manual choices

Chinese study targets retain a per-profile example difficulty. Existing targets
remain Advanced after migration; newly created Chinese targets begin at Beginner.
`/profile settings` changes future lookup ordering only, without rewriting saved
cards or changing Japanese selection. Beginner ranking prefers shorter,
single-clause, familiar-context sentences within the already-eligible corpus
and Tatoeba candidates; it never overrides sense/POS or Auto-Split safety gates.
When no structurally beginner-fit candidate survives, harder candidates remain
available. The manual Chinese Beginner selective chooser uses its own bounded
retrieval/ranking policy, previews choices before confirmation and omits recurring
quality warnings. Other workflows retain their existing structural hints.

Short eligible sentences have no eight-character ease floor; equal-frequency
ties prefer fewer characters rather than a sixteen-character target.

### Supplement short manual lists

`ManualExampleLookup` supplements short whole-card, manual-sense, and rebuild
lists after normal lookup. For Chinese Beginner lists with fewer than twelve
options, it:

1. Prioritizes empty lists and makes one standard lookup per distinct
   term/POS/source combination. POS means part of speech. Only synchronous
   sources allowed by both automatic addition and the manual picker may run.
2. Requests at most twenty candidates. All targets share an extra budget capped
   at three seconds and the configured automatic-add timeout.
3. Checks forms, removes duplicates, and applies the unchanged Beginner ranker.
   Supplemental candidates fill remaining slots; existing choices keep both
   their IDs and positions.

Failures preserve the normal results, and navigation reuses the completed
session list. `CardExampleProvider` registers this manual lookup owner. Shared
retrieval, model review, ordinary Add/Edit, and Auto-Split providers are
unchanged.

### Prepared learning corpora

After normal lookup and Beginner supplementation, reviewed Chinese whole-card,
sense and rebuild choices also consult an application-owned immutable learning
index. It supplies four explicit sources: HSK teaching texts, HSK Annotated
levels 1–3, Children's Fairy Tale passages and C3 dialogue/mixed training passages.
These sources do not join the shared corpus-service registry or Auto-Split
release. This includes new-card previews from `/addcards` and the flashcard-adder
channel, **Keep as one card** (including Beginner's suggested sentence),
**Change example** and manual **Split by meaning**. These entry points share the
same lookup owner. The Chinese existing-card editor also uses this index through
its own source picker, as described [below](#all-source-edit-choices). Translation's
direct **Add to Anki**, other direct addition providers and Japanese retain their
existing providers.

The [bundle manifest and source notices](../../anki_builder_app/content/learning_corpora/resources/README.md)
retain input hashes, source revisions, counts, original text, passage locations,
upstream level labels and preparation. The bot verifies its bundled checksum and
loads one read-only in-memory SQLite index; lookup performs no dataset downloads
or writes. Startup resolves that same index before Discord connects, verifies all
four SQL inventories and checks four source-backed sentences with the selector's
token/POS rules. It reuses the configured HanLP source. Missing data or failed
controls stop startup; no source is admitted merely because it has an HSK label.
Dataset use follows the published licenses plus the project owner's
confirmed additional public-bot permission for HSK Annotated and C3. This is
not a claim that those two have a general redistribution license.

All targets share an extra budget capped at two seconds and the configured
lookup timeout. Retrieval takes at most twelve candidates per source, giving
low HSK labels room in Beginner's pool; validation interleaves sources and
attempts at most twenty candidates per target within that shared deadline.
Duplicates matching existing choices are removed before allocating the twenty
analysis attempts; each new normalized sentence is analyzed at most once.
Exact token/POS evidence must be available from the already-configured HanLP
source; missing analysis cannot admit a literal substring. Explicit conflicting
dictionary spellings are rejected. These checks do not prove a sentence's
contextual sense; user preview and confirmation remain necessary.

Beginner ranks the merged eligible choices with the existing readability
ranker. Within form-evidence/defect tiers, a learning sentence receives at most
0.025 additional score for an upstream level of 1–3, 0.01 when none of its
matched sources has a level, and zero when only higher labels are known.
Specific child levels take precedence over broader directory ranges; the
combined HSK 7–9 range remains explicit and receives zero. A sentence receives
the largest applicable preference once, regardless of duplicate source count.
Thus source preference cannot bridge a quality-score
gap greater than 0.025. These provisional coefficients are deliberately small;
they are not the ineffective ten-percent pilot coefficients and do not establish
measured learner benefit. Advanced appends eligible learning sentences to free
slots while preserving its existing order. Lists still stop at twelve, and
harder eligible fallback sentences remain available.

Existing choices win text/script duplicates and retain their action IDs,
original English and persisted source fields. The manual selector keeps the
matching source records together and augments only the display source label,
for example `Tatoeba · HSK annotated L2`. An annotation-only choice also names
its upstream Tatoeba, Wiktionary or Leipzig origin. Levels stay attached to
their individual sources rather than becoming a certified sentence grade.
Entirely new groups prefer stronger dictionary-form evidence, then an intact
translated record, with stable input-order ties. Metadata-only matches can
rerank Beginner choices even without adding a new option; Advanced keeps its
existing order. A request-scoped frequency memo shares evidence from the initial
manual lookup. Metadata-only reranking reads that memo without another frequency
request, falling back to structural scoring when evidence is missing. New
sentences fetch only previously unseen terms within the existing ranking budget;
failed terms are not retried during the request. The shared ranker and Auto-Split
providers are unchanged. Every source record remains in the immutable index.
New choices have stable source/reference-derived IDs; their original text and
corpus English remain intact. The existing translation sidecar supplies preferred
display English. Saved source flags carry compact attribution, an excerpt notice
and a dataset link; full passage provenance remains in the immutable index.
Failures preserve the existing list, navigation reuses the session cache, and
no new Ollama calls are introduced. Per-profile source toggles are deferred.
One content-free `learning_corpora.lookup` event per learning lookup records retrieved, eligible and
returned counts by source, duplicate/enrichment counts, distinct analysis
attempts, elapsed time and reasons such as empty results,
unavailable analysis or deadline exhaustion. It contains no target or sentence
text. The injected JSON stdout sink emits it independently of logger levels,
without user or target identifiers. Source availability does not guarantee a match for every word or a slot
for every source in a ranked list.
See the [optional learning corpus](../../anki_builder_app/content/learning_corpora/resources/README.md).

### All-source edit choices

The Chinese Discord existing-card editor offers **HSK teaching**, **HSK annotated**,
**Children's stories** and **C3 exam passages** alongside the existing sources.
Selecting one queries only that learning source before POS validation. Switching
from **All sources** performs a complete source-specific lookup instead of
filtering its capped list; revisiting an exact source reuses that source's cache.
The shared corpus-service registry and Auto-Split policy remain unchanged.

All-source lookup checks the learning index first within two seconds of the
existing overall edit-lookup deadline, with up to twelve rows per source and
twenty token/POS analyses. The remaining time is available to the existing corpus
lookup. Learning choices retain their source text, optional translation, level
and attribution; the saved note's primary and secondary forms supply spelling
evidence. These checks do not establish contextual sense.

Beginner combines the bounded corpus pool, up to two unique Tatoeba options and
eligible learning choices, then applies the editor's existing readability order
and takes seven. Advanced interleaves the old and learning pools, preserving each
pool's relative order, and also takes seven. Missing optional results preserve
usable choices. A source need not appear in a capped All list; its explicit
filter remains available. Empty results for a word do not establish a missing
source. Choosing or previewing an example does not save the card; the editor's
existing save confirmation remains required.

## Example choice presentation

Chinese add, edit and manual rebuild example choosers show five numbered choices
per page, with matching dropdown labels. When English is visible, each choice
includes its translation in the embed and dropdown. Selecting previews a sentence;
**Use this example** confirms it, and
**Back to examples** returns to the same page. Edit then opens the existing
audio/save preview. **Full text** supplies a private attachment for long examples.
Confirmed add/rebuild choices stay marked in the embed and dropdown when revisiting
a page; browsing a replacement does not alter the confirmed choice. Page and
preview instructions live in the embed footer so lookup-failure and Anki-state
review notices remain visible in the message body, including after translation
refreshes. Source changes replace the previous embeds, clearing old sentences
during loading and when a source has no results.

Beginner shows English automatically. Advanced starts with Chinese and offers
**Show English / Hide English**, remembered for the current workflow only.
Final reviews show the confirmed choices and use one green Save; larger card
sets have paginated review. Blue confirms a draft or moves forward, gray
navigates or edits, and red cancels or discards.

The Beginner chooser preview keeps a view-local
draft and revision-safe explicit confirmation. Routine quality warnings are omitted;
all original candidate/action data stays intact. Semantic review remains offline.

### Explicit AI choices and corpus research

All Chinese difficulty levels offer **Generate AI examples** alongside corpus
results in add, whole-card, edit and rebuild choosers. Manual add/rebuild sessions
retain the original corpus pool, the latest generated batch and any confirmed
choice; switching pools does not invoke a provider. A replacement batch cannot
silently change the confirmed sentence. Edit uses its existing source cache.
Generation shows a working state and requires a current owner-bound claim;
obsolete results cannot publish after that claim has been replaced. Candidate
preview, **Use this example** and final Save remain distinct operations.

Beginner corpus lists with no structurally fitting sentence show one quiet hint
to try AI generation, while retaining every existing choice. The shared
`chinese_beginner_fit` signal is unchanged and is not an HSK proficiency label.
Advanced and AI-result views omit that hint. Japanese and automatic additions,
including translation additions, retain their existing provider behavior.

The [offline corpus pilot](../../scripts/evaluation/beginner_corpus_pilot.py)
records a bounded comparison of HSK teaching texts, HSK-annotated
sentences, fairy tales and C3. Its pilot coefficients were not validated as an
improvement. The separate prepared-source integration above adds supply and a
bounded manual-only preference; Auto-Split keeps its pinned corpus identity.

### English translation sidecar

`ExampleTranslations` generates English for the current choice set with
DeepL list translation in the explicit ZH → en-US direction. A bounded
**sidecar** is session data kept separately from the original candidates and
Anki persistence. Generated English takes priority, followed by corpus English
and then an unavailable placeholder.

The initial message remains usable while translation runs. Publication waits
at most ten seconds and stops if the view is replaced or interacted with.
Unfinished provider work remains counted by the executor; later interactions
reuse its result. Returning to a source or changing pages does not translate
again.

Candidate order, text, identity, source metadata, ranking, and audio inputs stay
unchanged. See the bilingual chooser checklist.

## Beginner retrieval and ranking

The manual selector first gathers eligible candidates, then ranks them for
readability. Ranking cannot make a candidate eligible when it fails the
existing meaning or part-of-speech checks.

The Beginner selector checklist describes
the locally integrated behavior and outstanding qualification. Only the Chinese Beginner
manual selective workflow sends `selection_policy=chinese_beginner_v1` to the v2
corpus API. Other queries retain the standard policy and wire format. The service
keeps standard POS validation, shares the index scan budget among subcorpora and
forms, and returns at most 100 ranked distinct candidates. Valid short sentences
are admitted without the standard literary bonus. An injected Beginner ranker
orders up to twelve choices using surrounding vocabulary, structure and standalone
signals, with a corpus contribution capped at ten percent. Initial corpus priors
are neutral and uncalibrated. Lower-ranked eligible examples remain available.
When all twelve highest-ranked choices lack English, the best translated
fallback, if available, takes the twelfth slot; its original text and metadata
are unchanged.

### Deduplication and dictionary forms

Beginner corpus retrieval deduplicates script-equivalent Chinese
before its 100-candidate cap, preferring the entire original translated record
and ranking the retained records. This prevents an untranslated duplicate from
erasing its translated counterpart before the chooser sees it.
When corpus and Tatoeba return script-equivalent Chinese text, Beginner
deduplication keeps the original translated candidate instead of combining
fields from different sources. Advanced and Japanese keep their prior
deduplication order.

Beginner retrieval shares raw pools by forms and POS, then applies dictionary-form
evidence separately for each selected definition or whole-card definition set.
Uncertain same-spelling meanings can still receive identical choices; this is
not contextual meaning recognition. Dictionary-declared alternatives are kept,
and definitions without an exact entry association retain uncertain fallbacks.
Ambiguous form families request `preserve_script_distinctions=true` on the v2
corpus API and in the separate Beginner Tatoeba cache namespace. Those pools
retain original spellings before target filtering and final deduplication;
standard requests omit the new optional field. The corpus server must support
that field before the bot sends it. Unsupported requests are not retried under
a different policy. The source, chooser caps, and original candidate records
remain intact. See the implementation checklist.

### Tatoeba candidates and caches

The local integration injects a separate Mandarin Tatoeba candidate port;
the generic single-result provider is unchanged. It checks up to twenty items
from the first API page, ranks that pool together with corpus results,
and retains at most three Tatoeba choices before applying the twelve-choice cap.

Beginner matching and POS token comparison use temporary Simplified forms. Short
sentences need three Han characters and additional Han content beyond the target;
all displayed and saved records retain the original text and translation. Sentence
and shortlist caches use the `chinese_beginner_forms_v4` namespace, including
scope, query, limits and (for the shortlist) POS, in the existing list-cache store.
They do not reuse standard sentence or scalar-result cache misses.

When a Beginner sentence has multiple English translations, selection prefers
translations not marked unapproved, then direct links, with stable response-order
ties. Missing metadata is not approval; indirect-only and flagged-only translations
remain fallbacks. The standard provider retains first-English selection. This
translation-selection correction
adds no request or semantic quality claim.

### Bounded occurrence analysis

The `chinese-beginner-v3-occurrence-prototype` ranker removes the failed generic
context penalty. Shared occurrence analysis recognizes only the bounded separated
forms of 刷牙 and 搬家 with 了/过 and/or one through ninety-nine 次. The Beginner
Tatoeba adapter requires aligned verb and noun POS tokens for these forms;
missing POS evidence does not admit them. Target masking preserves the inserted
aspect and quantity words. Corpus retrieval/POS rules are unchanged by this fix.
The final bounded model trial passed local
warm timing but failed independent quality review and was stopped. Semantic
review remains an offline script, with no provider wiring or runtime model.
Teaching-context quality remains unresolved. No automatic generation, source
bonus or warning UI was added.

## Deadlines and partial results

The selector keeps usable partial results when a source runs out of time. It
does not turn a timeout into a cached miss or extend later stages to compensate.

Beginner corpus HTTP lookups reserve ten percent of the available transport
budget, capped at one second, for response delivery. The available budget is the
smaller of the configured HTTP timeout and the caller's remaining deadline;
without a caller deadline it is the configured timeout. The server work budget
is capped at sixty seconds. A ten-second corpus wait therefore sends a
nine-second work budget without extending the caller deadline or HTTP timeout.
Expired requests are skipped, and successful partial responses remain usable
even when their source reports indicate exhausted search budgets. Beginner
request failures retain measured request elapsed time and identify the v2
operation; these synthetic reports have `skipped=true` and must not be read as
independent source query timings. There are no added retries or Tatoeba calls.

### Stage budgets

Both manual Beginner choosers preserve that configured corpus window (default
ten seconds), then allow at most two seconds for Tatoeba and one second for
frequency ranking per shared word/POS pool. Absolute deadlines include request
and model-lock waits, configured rate spacing, HTTP, variant attempts, and
checks between POS validations. Unused time does not enlarge the later stage
caps. The checks cannot interrupt a local model call already in progress;
English display translation remains separate.

For one-character scans, a Beginner subquery that reaches its time slice keeps
rows already read and scores them within the parent index deadline. Standard
queries retain their original all-or-nothing SQLite fetch behavior.

### Cache completion and failures

The Beginner candidate port distinguishes complete, partial, and unavailable
results. Validated partial candidates remain usable; only complete POS lists
are persisted. A completed raw HTTP pool may be cached independently. Timeouts
and failures never become cached misses and do not trigger another form attempt;
a completed miss can try the existing alternate form within the same deadline.
Standard Tatoeba behavior and rate spacing are unchanged. See the
matching and budget checklist and
timeout correction checklist for local
regression evidence and the historical source changes.

### Frequency ranking

Readability performs at most one deduplicated frequency request per ranking
batch, capped at one second and the caller's remaining absolute lookup deadline.
Empty or expired work makes no request; unavailable frequencies fall back to
structural ranking without retries. The optional `/v1/frequencies` relative
`timeout_seconds` becomes a server-local deadline that bounds queue admission
and SQLite work. Expired waiters release capacity; SQLite checks between batches
and its progress handler cooperate with cancellation and always close the read
connection. These are cooperative bounds, not instantaneous cancellation of OS
I/O. Calls without a deadline retain the original wire shape and queue behavior.
At release, update the shared corpus server before the bot through the existing
release process. An older strict server may reject the new field; the client
degrades to structural ranking and never retries an unbounded request.

## Offline evaluation and release evidence

The local evaluation has not established the required independent quality
qualification. Passing implementation tests does not establish model quality,
release readiness, or permission to deploy.

Advanced, Japanese and ordinary Add/Edit keep their existing ranking. Auto-Split
remains available only to Advanced Chinese profiles and never uses this Beginner
manual selector. The current offline verifier determines compatibility
with the tracked Advanced Auto-Split attestation. A protected source change
requires fresh collection through the existing process; old plan blockers do
not describe current release readiness. Local tests imply no release or model
measurements.

The earlier offline pilot retains
a frozen pre-selector Beginner reference. Its Advanced reference still invokes
the live workflow. `scripts.beginner_example_selector` captures immutable local
indexes, replays actual SQL/POS/scoring, exports blinded review sheets, and
calibrates only on development cases.

Evidence must match the behavior being evaluated:

- Frequency evidence must include any pre-recorded Tatoeba candidate. The old
  one-result capture schema cannot qualify the new candidate-window provider;
  adding a result later makes frequency verification reject the evidence.
- New captures bind the selector's behavior-source hashes. A source change
  rejects stale review and calibration, leaving evaluation evidence incomplete.
- Missing data and synthetic controls cannot qualify the held-out quality gate.

Existing Windows indexes supplied a local 65,089-row snapshot including BWB
and MAC. A later 49,982-row local capture separates held-out terms and normalized
sentences cleanly, but its blinded AI review still fails meaning and alignment
nonregression. Release identity, book provenance, POS/adapter-verified Tatoeba
recordings, and independent review remain missing. Qualification is therefore
incomplete; the checklist retains the local artifacts and findings.

## Related reading

For the separate recommendation policy, read [Auto-Split](auto-split.md). The [provider reference](content-and-audio.md#corpus-access) describes the shared corpus service and versioned lookup contracts.

Return to the [architecture overview](current.md).
