# Content and audio providers

Content providers supply examples, dictionaries, and translations. Audio providers use the selected voice to prepare speech. Workflows receive these services through dependency injection rather than opening corpus files or loading speech models themselves. The corpus service owns its indexes; the text-to-speech (TTS) worker owns model execution. The [Beginner selector](beginner-examples.md) and [Auto-Split](auto-split.md) apply their own selection policies.

## Corpus access

Corpus adapters provide local indexed searches or call a configured corpus
service. The optional manual Chinese learning bundle is loaded from the
operator's configured directory and verified against its manifest. The manual
selector can also use its other example sources.

## Enrichment and language adapters

Sense-fallback enrichment separates models and ports, prompt construction,
response parsing, cache persistence, model adaptation, and orchestration.
Callers import each owning module directly; there is no compatibility facade at
the package root.

The complete language package is strict-mypy checked. Optional pinyin,
SudachiPy, pykakasi, and Jamdict integrations are isolated behind structural
protocols that describe only the operations consumed by the language adapters.
Pinyin tokenization and Japanese reading conversion use typed cached loaders;
callers do not inspect third-party objects or maintain parallel singleton state.
Japanese translation pronunciation keeps the original sentence and punctuation
as synthesis text while carrying its computed kana as a pronunciation hint.

## Audio

Request-scoped providers capture the selected voice and display preferences.
Shared engines execute the audio work without owning personal settings, and
cache identities retain the inputs that produced each result.

### Engine and worker ownership

`TtsConfig` owns the IndexTTS worker, checkpoint, queue, runtime, Edge fallback,
voice, timeout, and ffmpeg settings. Application composition creates the
`IndexTtsWorkerClient`, `EdgeTtsEngine`, Chinese pipeline, and Japanese adapter.
`LanguageRegistry` maps language ids directly to those adapters; there is no
additional language-support wrapper layer.

Only the dedicated `tts_runtime` process constructs `IndexTtsEngine`. A bounded
first-in, first-out lane serializes model loading and inference. Callers
atomically publish the MP3 bytes returned by that worker.

The worker accepts requests at its configured endpoint. Supply model checkpoints and a reference recording when running a local IndexTTS worker.

### Emotion, fallback, and cache identity

Cached audio must match the inputs that created it. An IndexTTS emotion setting
is part of that identity; Edge fallback cannot claim the same provenance.

Every Chinese IndexTTS role carries the exact legacy emotion vector
`[0, 0, 0, 0, 0, 1.0, 0, 1.0]` across the pipeline, worker client, HTTP
request, worker service, and local engine. Raw, word, and sentence IndexTTS
cache identities all include the vector fingerprint, so audio created under a
different emotion contract cannot be reused. Edge fallback remains a separate
backend on its existing cache lineage and is never represented as having
IndexTTS emotion provenance. Sentence Edge fallback is independently
configurable so deployments can preserve that
contract; raw and word Edge fallback behavior is unchanged.

### Profile-scoped voice selection

`AudioProvider` shares one immutable settings snapshot between the operation's
voice and Chinese display providers in request scope and
injects it into card, translation and Chinese practice audio. Fresh callbacks read
current preferences; running operations retain their initial selection. Translation
buttons resolve the clicking user's applicable profile. Shared engines contain no
personal selection. Explicit Edge selection bypasses IndexTTS and its fallback
restriction, including for sentences; IndexTTS selection keeps the fallback policy
above. Effective provider/voice/reference/emotion inputs determine cache identity;
preset IDs do not invalidate unchanged audio. Japanese audio remains unchanged.

A translated-text pronunciation with an explicitly selected
Edge voice retries one no-audio result with the same voice; IndexTTS and Japanese
requests retain their existing attempt policy.

### Manual audio editing

A preview uses the voice captured when its editor opened. Saving reuses that
preview, and discarding it removes only its temporary copy. Shared cached audio
and uncertain saves need different cleanup handling, as described below.

Chinese manual audio editors capture an immutable voice context. Edge selections
offer literal spoken-text editing, bypassing IndexTTS pinyin preparation; audio
previews preserve the card text/pinyin and sentence draft metadata. Unsupported
pinyin controls, language tags and SSML fail before synthesis. A changed voice
requires reopening the editor; saving an existing preview never resynthesizes it.
Ordinary mixed Chinese/English text and ambiguous codes such as A4 are read
literally; the UI asks users to listen before saving. Control detection is
independent of the bounded Similar Sounds parser and is not an intent guarantee.

Each manual preview owns a temporary copy with the original cache/Anki filename.
Discard and timeout never remove shared cached audio; confirmed persistence
cleans the copy, while retryable or uncertain writes retain it. Required media
must be readable and nonempty before edit synchronization starts, and upload
failure prevents the note-field write rather than saving a dangling sound field.

Edge never switches to IndexTTS for an edit or a provider failure. Normal Edge
audio uses its own reading: spoken-text edits are not exact phoneme control.
The existing IndexTTS pronunciation, reference, emotion and fallback path is unchanged.

### Prepared voice samples

The package includes three Edge voice previews. Preview reads verify the
sample manifest and never synthesize audio. The configurable IndexTTS voice
remains selectable and can use an operator-supplied recording.

## Related reading

See [profile settings](users-and-profiles.md#chinese-profile-settings) for preference storage and display rules, and the [package reference](package-reference.md) for provider owners.

Return to the [architecture overview](current.md).
