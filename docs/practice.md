# Practice Exercises

The `/practice` command is the only public exercise surface. It provides the
recommended study flow, daily plan and statistics, due/recent-miss/weak-card
cloze practice, reading and listening comprehension, sentence writing, and
dictation.

## Enable The Command

Practice is disabled by default and is registered only when this setting is
enabled:

```text
EXERCISES_ENABLED=true
```

Set `EXERCISES_ALLOWED_USER_IDS` and `EXERCISES_ALLOWED_CHANNEL_IDS` to
comma-separated IDs to restrict access. Keep actual identifiers in the intended
environment's routing configuration. Apply settings through the
[local setup](development/setup.md),
not by launching a checkout-local bot.

## Runtime Configuration

The environment example files are partial configuration examples. The
[`_load_practice_config` configuration owner](../anki_builder_app/configuration/runtime.py)
defines the complete supported `EXERCISES_*` settings and defaults; the
[practice config types](../anki_builder_app/practice/bootstrap/config.py) describe their
application boundary. Common settings are:

| Setting | Default and meaning |
| --- | --- |
| `EXERCISES_ENABLED` | `false`; registers the practice command when enabled |
| `EXERCISES_ALLOWED_USER_IDS`, `EXERCISES_ALLOWED_CHANNEL_IDS` | Empty sets; optional access restrictions |
| `EXERCISES_DEFAULT_TIMEZONE` | `UTC`; default study timezone |
| `EXERCISES_DEFAULT_DRILL_COUNT` | `5`; bounded to 1–10 |
| `EXERCISES_LLM_PROVIDER` | `disabled`; also accepts `ollama` or `llama_cpp` |
| `EXERCISES_LLM_TIMEOUT_SECONDS` | `120`; at least one second |
| `EXERCISES_DB_PATH`, `EXERCISES_AUDIO_DIR` | `practice/practice.sqlite3` and `practice/audio` under the selected runtime root |

Verify command registration with the intended configuration. Enabling a provider
does not establish that its service is reachable; generation and audio need
their own authorized runtime validation.

Practice reads Anki progress through the injected profile/client boundaries and
uses the injected Chinese audio service through a required audio facade for
TTS. Its activity log, prepared-passage cache, LLM provider, reading context,
and audio services are all constructed by the dedicated practice Dishka
provider. It does not write generated exercise content back to Anki.

Idle prefetch shutdown stops admitting batches and checks for cancellation
between passages and question generation. It waits for the actual worker thread
before its dependencies close; cancelling the async wait does not imply the
thread has stopped. The existing bot shutdown budget still applies and reports
unfinished work rather than treating it as successfully drained.
