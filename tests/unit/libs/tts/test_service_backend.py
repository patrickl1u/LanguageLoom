"""External speech publication preserves pinned provenance and admission."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.composition.audio_provider import AudioProvider
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind
from anki_builder_app.external.http import ExternalHttpResponse
from anki_builder_app.libs.tts.priority import TtsBusyError, TtsPriority
from anki_builder_app.libs.tts.service import TtsServiceClient, TtsServiceSettings
from anki_builder_app.libs.tts.service_backend import IndexTtsServiceBackend


IDENTITY = "engine-v1-" + "a" * 64


class SpeechHttp:
    def __init__(self, *, status=200, identity=IDENTITY):
        self.status = status
        self.identity = identity
        self.requests = []

    def execute(self, request):
        self.requests.append(request)
        if self.status != 200:
            raise ExternalCallError(
                provider_id="tts_service", operation="synthesize",
                kind=ExternalCallFailureKind.REJECTED, message="Speech rejected",
                retryable=self.status == 429, status_code=self.status,
            )
        return ExternalHttpResponse(200, b"fixture-mp3", None, (
            ("Content-Type", "audio/mpeg"), ("X-TTS-Engine", "indextts2"),
            ("X-TTS-Voice", "configured"), ("X-Synthesis-Identity", "b" * 64),
            ("X-TTS-Engine-Identity", self.identity),
        ))


class ServiceBackendTests(unittest.TestCase):
    def backend(self, http):
        return IndexTtsServiceBackend(
            TtsServiceClient(TtsServiceSettings("https://speech.example", "private-key", 17), http),
            engine_identity=IDENTITY, mode="true",
        )

    def test_real_audio_composition_uses_service_without_reference_or_model_files(self):
        config = load_app_config(values={
            "INDEXTTS_BACKEND": "service", "INDEXTTS_ENABLED": "true",
            "TTS_SERVICE_BASE_URL": "https://speech.example", "TTS_SERVICE_API_KEY": "private-key",
            "TTS_SERVICE_ENGINE_IDENTITY": IDENTITY,
            "REFERENCE_WAV": "/absent/reference.wav", "INDEXTTS_EDGE_FALLBACK": "false",
        })
        provider = AudioProvider()
        http = SpeechHttp()
        backend = provider.index_tts_backend(config, http)
        registry = provider.audio_language_registry(config, provider.edge_tts_engine(config, object()), backend)
        pipeline = registry.get("zh").pipeline
        with TemporaryDirectory() as directory:
            calls = (
                lambda: pipeline.synthesize_raw("prepared text", directory, deadline_monotonic=42),
                lambda: pipeline.synthesize_audio("hello", "", directory, deadline_monotonic=42),
                lambda: pipeline.synthesize_sentence("a sentence", output_dir=directory, deadline_monotonic=42),
            )
            for call, padding in zip(calls, (0.6, 0.6, 0), strict=True):
                with self.subTest(padding=padding):
                    tag, path = call()
                    self.assertEqual(path.read_bytes(), b"fixture-mp3")
                    self.assertIn(path.name, tag)
                    request = http.requests[-1]
                    self.assertEqual(request.url, "https://speech.example/v1/synthesize")
                    self.assertEqual(request.deadline_monotonic, 42)
                    self.assertEqual(request.json_body["role"], "raw")
                    self.assertEqual(request.json_body["pad_seconds"], padding)
                    self.assertEqual(request.json_body["expected_engine_identity"], IDENTITY)
                    self.assertEqual(request.json_body["emotion_vector"], (0, 0, 0, 0, 0, 1, 0, 1))
                    count = len(http.requests)
                    self.assertEqual(call()[1], path)
                    self.assertEqual(len(http.requests), count)
        self.assertNotIn("private-key", repr(config.tts))

    def test_background_busy_is_deferred_without_publication_or_another_route(self):
        http = SpeechHttp(status=429)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "audio.mp3"
            with self.assertRaises(TtsBusyError):
                self.backend(http).synthesize_to_mp3(
                    "prepared", path, ffmpeg_path=None, log_prefix="test",
                    edge_fallback_enabled=True, priority=TtsPriority.BACKGROUND,
                )
            self.assertFalse(path.exists())
        self.assertEqual(len(http.requests), 1)
        self.assertEqual(http.requests[0].json_body["priority"], "background")

    def test_stale_or_malformed_provenance_never_replaces_an_existing_file(self):
        for http in (SpeechHttp(status=412), SpeechHttp(identity="engine-v1-" + "c" * 64), SpeechHttp(identity="")):
            with self.subTest(http=http), TemporaryDirectory() as directory:
                path = Path(directory) / "audio.mp3"
                path.write_bytes(b"existing")
                self.assertFalse(self.backend(http).synthesize_to_mp3(
                    "prepared", path, ffmpeg_path=None, log_prefix="test", edge_fallback_enabled=False,
                ))
                self.assertEqual(path.read_bytes(), b"existing")
                self.assertEqual(len(http.requests), 1)

    def test_changed_engine_creates_a_new_cache_namespace_without_network(self):
        http = SpeechHttp()
        first = self.backend(http)
        second = IndexTtsServiceBackend(first.client, engine_identity="engine-v1-" + "c" * 64, mode="true")
        self.assertNotEqual(first.cache_identity(), second.cache_identity())
        self.assertEqual(http.requests, [])

    def test_service_configuration_fails_closed_and_reads_key_file_at_bootstrap(self):
        values = {"INDEXTTS_BACKEND": "service", "TTS_SERVICE_BASE_URL": "https://speech.example",
                  "TTS_SERVICE_API_KEY": "private-key", "TTS_SERVICE_ENGINE_IDENTITY": IDENTITY}
        for key in ("TTS_SERVICE_BASE_URL", "TTS_SERVICE_ENGINE_IDENTITY"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                load_app_config(values={k: v for k, v in values.items() if k != key})
        no_key = load_app_config(values={k: v for k, v in values.items() if k != "TTS_SERVICE_API_KEY"})
        with self.assertRaises(ValueError):
            AudioProvider().index_tts_backend(no_key, SpeechHttp())
        with TemporaryDirectory() as directory:
            path = Path(directory) / "key"
            path.write_text("private-key\n")
            file_values = {k: v for k, v in values.items() if k != "TTS_SERVICE_API_KEY"}
            config = load_app_config(values=file_values | {"TTS_SERVICE_API_KEY_FILE": str(path)})
            self.assertEqual(config.tts.service.api_key, "private-key")
            with self.assertRaises(ValueError):
                load_app_config(values=values | {"TTS_SERVICE_API_KEY_FILE": str(path)})
