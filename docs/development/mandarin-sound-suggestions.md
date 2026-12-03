# Mandarin similar-sound suggestions

Use this reference for the implemented missing-definition suggestions and the
evidence behind their ranking. The application offers dictionary-backed
alternatives only when no usable definition exists, delivers local suggestions
before optional enrichment, and requires an explicit card preview and save.
The [dictionary search owner](../../anki_builder_app/content/dictionaries/sound_search.py)
and [Discord suggestion adapter](../../anki_builder_app/interfaces/discord/workflows/selective_add/sound_suggestions.py)
implement those boundaries; the [UI guidelines](ui-guidelines.md) govern feedback
and ownership.

The implementation and follow-up are present in protected main `42cd318596aa`
as reviewed on **15 October 2026 (UTC)**. The historical sections below retain
their original pre-merge wording, checklists and September measurements. Those
statements describe their recorded stage, not open work or current deployment
state. Unchecked acceptance remains unverified; a merged source is not runtime
or learner-quality evidence.

## Active follow-up: candidate quality and progressive delivery

**Historical implementation record, 17 September 2026.** The heading is retained
for existing links. Current source includes the follow-up; preserve the original
checklist and measured results below as evidence of that development stage.

This follow-up extends the unmerged inline feature. Suggestions still appear
**only when the input has no usable definition**. Dictionary definitions,
successful Lookup Definition and custom definitions suppress them. A reading
example such as lù → 綠 describes candidate ranking, not a new trigger for
defined words. No merge, deployment, bot stop or user-deck operation is included.

- [x] Preserve word/reading/definition combinations through ranking; deduplicate
  dictionary script forms and verified same-reading variants before choosing
  one everyday reading per displayed word. Reject ambiguous/cyclic aliases.
- [x] Prefer ordinary readings over explicitly restricted-only readings. Keep
  three exact and two near slots, transferring unused slots. Within usage tiers,
  rank near matches by distance minus twice normalized log corpus frequency;
  exact matches remain first. Missing counts use deterministic offline ranking.
- [x] Deliver local results before optional corpus/Kaikki enrichment, with at
  most one enriched refresh. Use stable session-scoped selection identities and
  serialize refresh/selection delivery; late results cannot overwrite new work.
- [x] Extend owner regressions for aliases, reading-specific definitions,
  unchanged missing-definition/phonetic gates, provider failure and concurrent
  users/selection. No suggestion-time Anki requests or implicit saves.
- [x] Extend the existing benchmark with complete missing-definition scenarios,
  a frozen inline baseline and separate positive/rejection metrics. Measure
  corpus-backed and frequency-unavailable modes without fabricated counts.
- [x] Run owner tests and immediate-target preflight, including retained
  Auto-Split verification (188 tests, Ruff and app-wide mypy passed).
- [ ] Batch this follow-up into the existing PR and inspect both required CI
  contexts. Retain a compact report and clean owned tools. This checkbox records
  source-freeze state; post-push CI/cleanup is recorded in the PR closeout without
  triggering another full CI run just to change the checklist.

Acceptance examples: preserve 稀反 → 稀飯 and 升音 → 聲音 in controlled
missing-definition fixtures; cǎo must not spend duplicate slots on 草/艸;
綠 should retain lǜ “green” instead of choosing only lù “used in names”;
verified 孢子/胞子 variants collapse for 包紙 while eligible 包子 can benefit
from frequency. Defined 揍/綠 still show nothing; yǔ/yù → zhōu stays forbidden.
These are controlled scenarios, not assertions about live Kaikki missing entries.

Frequency uses the maximum count across verified spellings, not their sum.
Usage restrictions apply only when every definition of a reading is explicitly
restricted (names, radicals, archaic usage or variants); unfamiliar characters
alone are not evidence of rarity. Literal meanings such as "old", "rare" or
"surname" are not usage labels; this distinction has its own regression.
The ranking formula is a product heuristic,
not an observed confusion probability. Preserve the existing phonetic admission
rules, citation inference, five direct Kaikki target limit, provider timeouts,
source attribution and explicit preview/Add flow. Do not broaden query polyphony.

The benchmark must record dictionary/frequency provenance and visible results,
readings, ranks, duplicates and cold/warm latency. Keep expected rejections out
of positive recall denominators; corpus-backed held-out Recall@5 and MRR must
not regress against the frozen inline baseline. If public corpus counts are
unavailable, report that measurement incomplete rather than inventing evidence.

### Follow-up validation and remaining limits

The frozen comparison is the delivered inline source
`7a253880b27d8fbebe8c05f5740369fb81683388`, using the public CC-CEDICT
snapshot identified below. A read-only copy of the published shared-corpus
`word_frequency.sqlite3` was obtained on 2026-09-17; its SHA-256 is
`c1eeb4bda3dab76c47a82911fc271ef2ff706d3b55a9aafe9e0e3b8fd2038296`.
No Anki profile, deck, private card content or runtime transition was involved.
Both modes use ten warm samples per engine query; Kaikki HTTP is disabled in
the benchmark and source-union behavior is exercised by deterministic port tests.

| Measurement | Frozen inline | Follow-up |
| --- | --- | --- |
| Corpus-backed visible Recall@5 (31 positive probes) | 25.81% | 32.26% |
| Corpus-backed held-out Recall@5 (12 probes) | 33.33% | 33.33% |
| Corpus-backed held-out visible MRR | 0.14167 | 0.14167 |
| Unavailable-frequency visible Recall@5 | 6.45% | 6.45% |
| Unavailable-frequency held-out Recall@5 | 8.33% | 8.33% |
| Hard negatives excluded, each mode | 6/6 | 6/6 |

The old 32-case positive denominator incorrectly included the forbidden
two-onset-change example. It now belongs only to hard negatives. These are
constructed probes, not empirical learner correction accuracy. Compact reports
are retained as ignored `ci-artifacts/mandarin-ranking-corpus.json` and
`ci-artifacts/mandarin-ranking-offline.json`; they are not release approvals.

Corpus-backed missing-input probes retain 稀反 → 稀飯 at position 1 and
升音 → 聲音 at position 1. 包紙 → 包子 now appears at position 5 rather than
outside the shortlist; 孢子/胞子 consume one slot. The offline 包紙 shortlist
still misses 包子. The engine probe zòu still does not show 粥 in its top five;
綠's everyday lǜ reading survives ranking but is not guaranteed a visible slot.
No word-specific boost or broadened eligibility was introduced.

Local cold index/search took roughly 3.4s versus 2.8–2.9s before alias indexing;
warm search medians remain around 1–2ms. These are local measurements, not
network or Discord latency guarantees. The original preview is delivered first,
then local alternatives without waiting for remote enrichment. In-flight provider
requests retain their configured timeout; cancellation prevents later requests
and UI publication, but cannot forcibly terminate a running HTTP thread.

Whole-word matching supports one to four syllables of equal length. Controlled
three/four-character regressions cover 記算機 → 計算機 and 公共氣車 → 公共汽車.
The one-segment/one-tone budget applies across the entire word, not independently
to each character. Missing syllables, two consonant changes and five-character
inferred inputs remain unsupported. Whole candidates must be dictionary-attested;
the matcher never constructs combinations of independent character suggestions.

## Delivered baseline: missing-definition, language-neutral suggestions

The follow-up above supersedes this baseline's ranking and delivery mechanics.
This baseline replaced the earlier browser and broad feature-distance contracts.

- [x] Replace broad feature-distance eligibility with the documented contrast
  families; enforce one segmental contrast and one tone mismatch across equal
  one-to-four-syllable words. Reject unknown tones and unrelated yu/zhou matches.
- [x] Combine validated Standard Mandarin Kaikki homophone relationships and
  local attested-word candidates. Merge source evidence and script duplicates;
  show three exact homophones and two near matches, transferring unused slots.
- [x] Resolve one authoritative citation reading, otherwise a clearly labeled
  inferred reading with sandhi disabled. Never silently broaden polyphony.
- [x] Replace the always-visible button and browser with asynchronous inline
  suggestions only when no usable definition remains. Candidate selection opens
  the normal preview; saving stays explicit. Keep definition actions available.
- [x] Verify source failure, missing/failed/custom definition transitions,
  stale/concurrent sessions, profile ownership, zero suggestion-time Anki work,
  and matched-reading/definition consistency through regression tests.
- [x] Extend the existing public-data benchmark with held-out ranking cases and
  hard negatives; record top-five results, ranks, candidate counts and timing.
- [x] Run focused Python 3.11 owners and immediate-target preflight, including
  retained Auto-Split evidence verification (171 preflight tests passed).
- [x] Publish one coherent PR and inspect both required CI contexts. Clean owned
  temporary tools; retain only the compact local benchmark report.

### Matching contract

Initial contrast families are aspiration (b/p, d/t, g/k, j/q, zh/ch, z/c),
dental/retroflex (z/zh, c/ch, s/sh), nasals/liquids (m/n, n/l, l/r), stop place
(b/d, d/g, p/t, t/k), same-place affricate/fricative (z/s, c/s, zh/sh, ch/sh,
j/x, q/x), and labial stop/fricative (b/f). Final contrasts allow n/ng with
the same underlying remainder, i/ü or u/ü in one high-vowel position, or one
medial glide added/omitted with the remaining final unchanged. Do not chain
rules. The conditioned apical shift in zi/zhi, ci/chi and si/shi belongs to the
initial contrast, not a second change. Other combined initial/final changes,
onset insertion/deletion, syllable edits and two changed tones are excluded.

Each permitted contrast or citation-tone mismatch costs one; corpus frequency
retains its bounded 0.5-point tie-breaker and deterministic offline ordering.
Exact homophones require known identical segments and tones, including neutral
tone. These are conservative product limits, not fitted perceptual probabilities.
Language-neutral means no listener-L1 prior: it does not relax sound eligibility.
The chart applies across words rather than hardcoding illustrative word pairs.

Kaikki contributes only explicit Mandarin homophone relationships scoped to
the resolved pronunciation, verified against each target's attested reading.
Use existing providers/caches and timeouts, at most five deduplicated direct
target lookups, and no recursive traversal. Local matching always runs; missing
Kaikki entries or links do not disable it. Keep match kind separate from source
provenance, merge duplicates, retain the best matched reading per displayed word,
and never fill slots with weak candidates.

The missing-definition trigger includes unsuccessful explicit lookups, but
excludes previews with dictionary, successful generated, or custom definitions.
No Heard Pinyin prompt, tone toggle, broad reading selector or separate browser
remains. Query inference is labeled and uses citation rather than TTS sandhi.
Public content work must not acquire an Anki request/session. Async delivery and
replacement retain session/user/profile/revision guards and explicit save.

### Research basis and limitations

The sources below remain relevant, but equal feature counts are not observed
confusion probabilities. Yu and Do's directional counts come from restricted
vowel contexts and quiet/noisy synthetic stimuli. Sharma et al. show that
component confusions do not fully predict whole-syllable confusion. Cao et al.
show vowel/coda interaction. None supplies a universal learner error model.
[Zhu, Lee and Zhang (2023)](https://link.springer.com/article/10.1186/s40862-023-00204-6)
find listener-L1-dependent vowel weighting; do not give English-specific u/ü
preferences to every user. Preserve Standard Mandarin distinctions rather than
universally collapsing regional mergers. Suggestions are possible alternatives,
not guaranteed corrections, and lack sentence/audio context.

### Implementation validation (2026-09-17)

The existing benchmark now compares deployed main
`da21cd1b47e8305708ba7b27f04e041cb05f8994` with this implementation. Public
CC-CEDICT snapshot SHA-256:
`0d8031a4fa0386f1ad10bf7123187dcc536a061fcb9d22cca3cada7517edc1c2`.
All 32 target readings were attested; 12 cases use different words from the rule
fixtures. Ten warm samples per query were run without network or corpus ranking.
The compact per-case report is retained locally at
`ci-artifacts/mandarin-inline-benchmark.json` (ignored, not a release gate).

- All six hard negatives are excluded, including both yu/zhou probes. The
  baseline excluded three; no eligibility rule was changed to improve ranks.
- Overall visible top-five target recall remains 6.25%, and held-out recall
  remains 8.33%. These deliberately constructed target pairs are not an empirical
  listening corpus. This demonstrates tighter eligibility, **not** improved
  correction accuracy or a guarantee that the intended word will be visible.
- For zou4, candidates fall from 2,596 to 82 and 粥 moves from rank 149 to 72;
  it is still outside the offline top five. No special-case boost is applied.
- Cold index/search time is 2.81s versus 2.84s; median of warm case medians is
  1.67ms versus 4.55ms, with observed maxima 36.43ms versus 237.66ms. These are
  local measurements, not production latency or Kaikki-network guarantees.

Regression owners cover both sources, malformed/false homophone links,
matched-reading definitions, missing assets, frequency failure, citation
inference, successful/failed/custom definitions, explicit candidate selection,
Discord delivery failures and independently progressing user/profile sessions.
The app-wide type check and offline retained Auto-Split evidence check pass;
no new Auto-Split collection is needed. The remaining checklist item tracks
preflight, remote review checks and cleanup; it is not a deployment instruction.

PR #373's baseline passed both contexts in UI #1706 (internal 1952); the
follow-up's own publication and CI remain tracked above. Its first CI run
(#1705, internal 1951) exposed a composition defect:
Kaikki was requested as a standalone factory although the existing app-scoped
Chinese language pack owns it. The correction injects that registered language
pack into the sound-search provider and passes its public source directly. This
shares the existing cache without changing language-pack or Auto-Split behavior.
A real production-container regression now lives in the content-provider owner
tests, so the immediate-target preflight catches this wiring failure locally.

## Superseded feature-distance improvement (historical)

Everything below is historical context, not the current runtime contract. The
feature-distance follow-up used `feat/mandarin-sound-features`; the active
missing-definition redesign uses `feat/mandarin-inline-suggestions`.

- [x] Replace pair allowlists with documented, equally weighted consonant
  features and medial/nucleus/ending comparisons. Keep citation-tone handling,
  the two-component/four-point segmental budget and supported legacy matches.
- [x] Rank words directly, with at most 0.5 points of log-scaled corpus-frequency
  benefit. Preserve complete pagination and deterministic offline results.
- [x] Use heard pinyin, otherwise current preview selections. Offer explicit
  reading selection and all-dictionary mode without implicit broadening.
- [x] Show five words with definitions, pronunciation and sound explanations;
  retain optional reading groups and explicit fresh-preview confirmation.
- [x] Verify linguistic families, query provenance, session/multiuser safety,
  pagination and failure behavior with Python 3.11 owner tests.
- [x] Compare old/new ranking on a fixed public dictionary: target rank,
  Recall@5/10, MRR, counts and cold/warm timing. Constructed examples are not
  empirical learner confusion probabilities.
- [x] Complete immediate-target repository preflight (including retained
  Auto-Split evidence verification) and the focused replacement-preview tests.
- [ ] Complete one PR with both required checks;
  remove exact owned temporary tools/data and document remaining limitations.

## Original delivery checklist (historical)

Add an optional Similar sounds panel to Chinese add-card previews, including
successful dictionary lookups. Support both Putonghua and Guoyu without inventing
regional labels. Search dictionary words by whole-word pronunciation, explain
initial/final/tone differences, allow heard pinyin and uncertain tones, and return
to an ordinary preview only after the user chooses a word. No automatic save,
Japanese feature, speech recognition, LLM ranking, or deployment is included.

- [x] Cached dictionary index, normalized syllables and typed ranked groups.
- [x] Session-safe Discord panel, pronunciation pagination and fresh preview.
- [x] Owner tests, provider wiring, full component layouts and failure cases.
- [x] Actual-dictionary cold/warm benchmark and ranking observations.
- [x] Repository preflight against immediate target `origin/main`.
- [x] Feature PR #363 passed both required checks; temporary resources cleaned up.

## Evidence and illustrative contrasts

The ordinary readings of 粥 (zhōu) and 揍 (zòu) differ in both initial and tone.
The feature must work even when the guessed word is itself a valid entry.
These pairs illustrate sound contrasts; they are not asserted to be universally
common word-level listening errors. Directional experimental confusion rates
are not probabilities for an individual app user.

| Family | Supported contrasts | Example |
| --- | --- | --- |
| Retroflex/dental | zh/z, ch/c, sh/s | 粥/揍, 吵/草, 山/三 |
| Aspiration | b/p, d/t, g/k, j/q, zh/ch, z/c | 肚/兔 |
| Nasal/lateral | n/l | 腦/老 |
| Nasal place | m/n | 馬/哪 |
| Stop place | b/d | 包/刀 |
| Place and airflow | b/f | 八/發 |
| Affricate/fricative | j/x | 雞/西 |
| Medial glide | ian/an, iang/ang | 梁/狼 |
| Nasal endings | an/ang, en/eng, in/ing (including medial glides) | 金/京 |
| Rounded vowels | u/ü | 路/綠 |
| Tone | Every distinct tone, including neutral | 買/埋 |

Sources:

- [Lee and Zee, Standard Chinese (Beijing)](https://www.cambridge.org/core/journals/journal-of-the-international-phonetic-association/article/standard-chinese-beijing/050A393AF2D3C325E3C6796FE8CA99A3):
  consonant/vowel inventory and context-dependent realizations.
- [Yu and Do, Mandarin consonant similarity dataset](https://hub.hku.hk/bitstream/10722/339188/1/content.pdf):
  23 consonants, quiet/noisy conditions, directional confusions and feature chart.
- [Sharma, Liu and Yao, syllable perception](https://www.internationalphoneticassociation.org/icphs-proceedings/ICPhS2015/Papers/ICPHS0890.pdf):
  initial/final/tone confusions do not completely predict whole-syllable perception.
- [DIMSIM](https://aclanthology.org/K18-1043/): separate initial/final/tone
  comparison motivates the algorithm; no new model dependency is introduced.
- [Lin and Wu, Taiwan sibilants](https://aclanthology.org/2023.paclic-1.45/):
  speaker variation does not justify universally merging retroflex/dental sounds.
- [Cao et al., nasal finals](https://www.isca-archive.org/interspeech_2018/cao18_interspeech.html):
  surrounding vowels affect nasal-coda perception.

## Implementation contract

Use a process-owned index from the configured CC-CEDICT snapshot, retaining every
attested word reading rather than character-reading cross products. Display
source-owned regional provenance when present; otherwise identify CC-CEDICT as
the source. Compare one-to-four syllables of equal length and rank words by
feature distance with a bounded frequency benefit. Paginate all
eligible results. Missing frequency data preserves deterministic sound ordering.

The initial comparison counts differences in place, sonority, nasality,
continuancy, delayed release and aspiration with equal weights. The local table
adapts Yu and Do's feature convention (including delayed release for fricatives
and spread glottis for h), distinguishing labiodental f from bilabial b/p/m.
These choices are explicit approximations, not fitted learner probabilities.
Pinyin b/p is an aspiration contrast, not English-style voiced/voiceless b/p.

Finals are normalized to medial, nucleus/trajectory and nasal ending. Broad
vowel height and backness each use three ordered levels; rounding is binary.
Their absolute differences add equally. A missing medial/offglide or changed
nasal ending costs one. An absent onset or ordinary/apical/rhotic nucleus
contrast costs three. Context-conditioned vowel quality is not counted again
for nasal contrasts such as ian/iang. Ordinary i, dental apical i and retroflex
apical i remain distinct; the predictable zi/zhi apical shift is explained but
not charged or counted as another segmental component.

`D = sum(D_initial + D_final + D_tone)`. Eligibility requires at most two
changed initial/final components and total segmental cost at most four. All
known tone mismatches cost one, regardless of the numeric distance between tone
labels; unknown or uncertain tones cost zero. This is a bounded neighbourhood,
not a hidden result-count cutoff. It generalizes beyond the former pair list.
Tests retain all 324 combinations of two representative legacy contrasts.

`rank_cost = D - 0.5 * log(1 + frequency) / max_eligible(log(1 + frequency))`.
Frequency is the maximum count for the traditional/simplified forms. A zero
denominator or unavailable counts gives zero benefit; a failed frequency batch
discards partial counts. Calls retain the 10,000-term batch limit. Current
distances are integers, so this bounded benefit orders equal-distance words
without promoting a word across a full phonetic-distance point. Pinyin and
script break remaining ties. Optional groups retain their sound-first order.

Explicit heard pinyin takes precedence. Otherwise, use the current selected
bundle/sense readings, preserving their provenance. The reading selector offers
individual preview readings and an explicit all-dictionary-readings mode, with
pagination beyond Discord's 25-option limit. Choosing a scope clears the heard
override; blank heard input returns to that scope. A direct service caller with
no selected readings uses the first dictionary reading, not every historical
variant. Unsupported selected readings ask for heard pinyin instead of silently
substituting other readings.

Explicit whole-word `Taiwan pr. [...]` glosses are indexed with the narrower
CC-CEDICT Taiwan label; other bracketed cross-references are not readings.
Kaikki Putonghua/Guoyu provenance on preview readings is retained when comparing
queries. CC-CEDICT entries lacking regional metadata are not relabelled as
Putonghua or Guoyu. This version excludes mixed-script abbreviations, standalone
erhua `r`, unsupported syllables, and words longer than four syllables; it does
not generate pronunciation cross-products or sandhi guesses to fill gaps.

Treat omitted tone in user input as unknown, distinct from explicit neutral
tone 5. Preserve ü and normalize pinyin spelling contractions and boundaries.
Use dictionary citation tones, not generated tone-sandhi TTS readings, for the
index. Tone mismatch is a penalty, not an exclusion; uncertain tone removes it.

Browsing uses public dictionary/frequency data without an Anki session. The
panel is bound to the original session owner, profile and revisions. Selecting
a candidate claims a refresh and prepares a new ordinary preview, retaining a
matching supported reading; failure restores the original selection. Stale or
cross-user callbacks cannot replace the preview or save. Back retains the source
selection. Reserve a Discord action row and paginate pronunciation selectors
when necessary. Results show five word-readings per page, including definitions,
sound differences and the compared pronunciation; polyphonic words can have
separate candidates. Selection reveals details and enables Use this word.
Optional reading groups and all their words remain accessible. No word becomes
a card merely by being selected in a menu.

## Feature-model verification and comparison

The Python 3.11 owner tests cover scoring, search, Discord journeys and the real
replacement-preview request boundary. In addition to the legacy contrasts they
cover nasal/stop place, labiodental airflow, affricate/fricative differences,
glides, rounding, selected reading authority, explicit broadening, frequency
bounds/failure, complete word/group/reading pagination and owner/revision safety.
No new runtime dependency, model service, Anki profile migration or production
operation is introduced.

Local verification passed: 32 focused owner tests, Ruff, mypy (511 application
sources), repository layout, production-boundary and evidence-verifier checks.
PR CI remains the owner of the complete quality/browser and disposable-Anki
suites. Final check identities and temporary-resource closeout belong in the
PR handoff; updating a status checkbox must not trigger another full CI run.

Reproduce the offline comparison with a local CC-CEDICT file and full Git history:

```bash
.venv/bin/python -m scripts.evaluation.benchmark_mandarin_sounds /path/to/cedict.txt \
  --samples 10 --output ci-artifacts/mandarin-sound-features-benchmark.json
```

The baseline loads the original phonetics/search owners at
`1ddfae8eaf74e02ca1a075212e5ee13187c245fb`, without changing a checkout or
shipping a legacy application path. Both versions use explicit heard pinyin,
no original term exclusion, and unavailable frequency. Baseline rank is flattened
group traversal order; new rank is word-list order. These are not measured click
counts or learner listening accuracy.

The 20 fixed constructed targets were all attested in the public MDBG snapshot
dated `2026-09-15T23:45:38Z` (125,071 rows, CC BY-SA 4.0), decompressed SHA-256
`9b5bdf6665f2dbe6ba7d938f6003f1ad939bfb6fbf3ec2e69c4e7f691d5e9753`.
Ten warm samples per query on this checkout's Python 3.11 produced:

| Metric | Original pairs/groups | Features/words |
| --- | ---: | ---: |
| Eligible target coverage | 14/20 | 20/20 |
| Recall@5 | 5% | 5% |
| Recall@10 | 5% | 10% |
| MRR | 0.03423 | 0.02898 |
| Cold index + first search | 2.843 s | 2.893 s |
| Largest warm sample | 23.21 ms | 222.78 ms |

| Heard → target | Old rank | New rank | Old/new word-readings |
| --- | ---: | ---: | ---: |
| zou4 → 粥 | 55 | 149 | 67 / 2596 |
| cao3 → 吵 | 19 | 5 | 68 / 2442 |
| san1 → 山 | 22 | 25 | 103 / 3677 |
| bao1 → 拋 | 42 | 108 | 64 / 2531 |
| du4 → 兔 | 43 | 81 | 77 / 2930 |
| ge1 → 科 | 71 | 89 | 112 / 3678 |
| ji1 → 七 | 189 | 258 | 327 / 3197 |
| nao3 → 老 | 32 | 63 | 54 / 1303 |
| jin1 → 京 | 56 | 98 | 191 / 2657 |
| ban1 → 幫 | 33 | 55 | 110 / 4007 |
| lu4 → 綠 | 85 | 146 | 125 / 1949 |
| mai3 → 埋 | 14 | 14 | 16 / 1017 |
| ma3 → 哪 | absent | 52 | 31 / 1946 |
| bao1 → 刀 | absent | 85 | 64 / 2531 |
| ba1 → 發 | absent | 695 | 64 / 4163 |
| ji1 → 西 | absent | 368 | 327 / 3197 |
| li4 → 綠 | absent | 157 | 181 / 2337 |
| liang2 → 狼 | absent | 61 | 105 / 1502 |
| zhi4 → 字 | 166 | 220 | 280 / 1812 |
| niu2 nang4 → 流浪 | 3 | 9 | 6 / 28 |

The wider neighbourhood improves eligibility, **not uniformly ranking**: MRR
falls and some useful words need more paging without frequency. Most feature
queries had warm maxima below 9 ms, but three samples exceeded 200 ms; the
two-syllable case peaked at 37.10 ms. No timing excludes normal interpreter
overhead, and none includes corpus HTTP, Discord or Anki preview latency.
Do not treat these results as a live SLO or tune weights to these 20 examples.
Live corpus-ranked usefulness and listener-labelled evaluation remain separate
validation opportunities before claiming better correction accuracy.

## Original feature measurements (historical)

Owner tests cover each chart family, combined initial/tone changes, spelling and
tone normalization, polyphony, explicit Taiwan readings, script deduplication,
frequency failure, owner/revision checks, in-flight search invalidation, modal
staleness, failure restoration, and four-bundle layouts. Request-owner tests use
the real preview workflow and Anki repository with deterministic external fakes
to verify supported Guoyu target selection without adding/updating cards. The
application container resolves one shared search service without a request scope.

On 2026-09-15, a public [MDBG CC-CEDICT snapshot](https://www.mdbg.net/chinese/dictionary?page=cc-cedict)
dated `2026-09-15T08:05:39Z` contained 125,067 source rows. Its decompressed SHA-256
was `e32137ecc789174e1e21e75c99f8996d4edf8cceae6411a5c09c066993cc8689`.
The index retained 117,757 word-readings in 98,491 reading groups. The source is
CC BY-SA 4.0; this change uses the existing configured dictionary asset rather
than adding another bundled word list.

Measured with this checkout's Python 3.11 on the Linux development host, one cold
load/index/search took 2.9164 s. Ten warm samples per query produced these maxima:

| Query | Warm maximum | Groups | Word-readings |
| --- | ---: | ---: | ---: |
| 揍 | 0.6 ms | 8 | 66 |
| 粥 | 1.3 ms | 19 | 376 |
| 包容 | 21.1 ms | 0 | 0 |
| 運行 | 19.2 ms | 1 | 1 |
| 鄉村 | 19.4 ms | 4 | 5 |
| 酣暢 | 19.0 ms | 4 | 5 |
| 垃圾 | 38.3 ms | 5 | 5 |
| 喜怒哀樂 | 8.5 ms | 0 | 0 |

These timings use an explicit unavailable-frequency fake: they measure local
search, not corpus HTTP latency, Discord latency, or replacement-preview sync.
揍 reaches the zhōu group containing 粥 at group 7 (page 2), containing 17 words.
Rare/historical readings can broaden results (including 粥's other dictionary
reading); absent corpus counts, uncommon words can sort first. Users can narrow
the reading with heard pinyin. Zero results mean no eligible alternative in this
dictionary/neighbourhood, not that the original word is invalid. None of these
measurements establishes human listening accuracy or a staging runtime SLO.

At first publication, local owner tests, benchmark and repository preflight are
complete (95 selected owner tests, layout/production-boundary checks, workflow
contract, Ruff, mypy and offline evidence replay passed). Both required PR
contexts passed for feature commit `ea85f25b` (quality/browser 9m30s, live Anki
57s). The evidence-scope follow-up needs its own checks. No merge or runtime operation is part
of this feature delivery. Temporary dictionary/tool downloads are owned by this
task and must be removed after verification; the measurements above are retained.

The initial broad evidence rule treated these new modules and provider wiring as
Auto-Split changes and led to an unapproved v12 candidate. The follow-up replaces
that application-wide rule with Auto-Split owners and their transitive application
imports. The existing v11 policy, fixtures, report, measurements and approval are
retained unchanged. Similar sounds has no dependency from those measured owners,
so it does not require another warm collection. Shared container assembly is
qualified by current-source CI and final-candidate qualification. Actual changes
to Auto-Split, its imported dependencies, configuration, corpus/Anki runtime or
package/build inputs still reject reuse. Release qualification and deployment
remain separate from this feature delivery.

PR review caught a preview/panel import cycle in the complete architecture suite.
The panel now receives its preview-view factory explicitly; no cycle allowlist
was changed. The same correction uses the production `chinese` pack ID for entry
visibility, with tests driven by the real Chinese/Japanese pack defaults instead
of the helper's synthetic `zh` ID. The complete architecture owner is included in
the local correction checks before republishing this batch.
Fresh sound-word previews always start on the first pronunciation page, including
when Similar sounds was opened from page two of a four-bundle source. The layout
journey tests this transition so a shorter replacement cannot hide its selector.
