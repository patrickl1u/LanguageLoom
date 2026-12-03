# External Inference Clients

Text and speech providers are configured at the application boundary. Local
development and offline tests can inject deterministic providers without
running model servers.

## Text inference

Ollama defaults to loopback on port 11434. Pass your own configured model and
service URL to the relevant feature. Practice supports llama.cpp through
`LLAMA_CPP_BASE_URL`, which defaults to `http://127.0.0.1:8080/v1`. Set
`LLAMA_CPP_API_KEY` locally when required by the server.

## Speech

Use `INDEXTTS_BACKEND=worker` with a configured local reference WAV and
checkpoint directory to enable local IndexTTS. Use `INDEXTTS_BACKEND=service`
for a remote service. Supply its base URL, API key file, and reported
engine identity through the corresponding `TTS_SERVICE_*` settings.
Audio caching uses the configured provider and engine identity. See
[content and audio](../architecture/content-and-audio.md) for request behavior.
