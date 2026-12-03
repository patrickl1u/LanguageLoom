"""Standalone speech API contracts without model or network dependencies."""

import json
import unittest

from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind
from anki_builder_app.external.http import ExternalHttpRequest, ExternalHttpResponse
from anki_builder_app.libs.tts.service import TtsServiceClient, TtsServiceSettings


class HttpPort:
    def __init__(self, response: ExternalHttpResponse) -> None:
        self.response = response
        self.requests: list[ExternalHttpRequest] = []

    def execute(self, request: ExternalHttpRequest) -> ExternalHttpResponse:
        self.requests.append(request)
        return self.response


class TtsServiceClientTests(unittest.TestCase):
    def test_preserves_custom_voice_controls_and_response_identity(self) -> None:
        http = HttpPort(ExternalHttpResponse(200, b"mp3", None, (
            ("Content-Type", "audio/mpeg"), ("X-TTS-Engine", "indextts2"),
            ("X-TTS-Voice", "configured"), ("X-Synthesis-Identity", "a" * 64),
            ("X-TTS-Engine-Identity", "engine-v1-" + "b" * 64),
        )))
        client = TtsServiceClient(TtsServiceSettings("https://tts.example", "test-key", 30), http)
        audio = client.synthesize(
            engine="indextts2", text="prepared", voice="configured", role="raw", speed=0.9,
            pad_seconds=0.6, emotion_vector=(0, 0, 0, 0, 0, 1, 0, 1), seed=0,
            deadline_monotonic=42,
        )
        self.assertEqual(audio.audio, b"mp3")
        self.assertEqual(audio.synthesis_identity, "a" * 64)
        request = http.requests[0]
        self.assertEqual(request.url, "https://tts.example/v1/synthesize")
        self.assertEqual(request.deadline_monotonic, 42)
        self.assertEqual(request.headers["Authorization"], "Bearer test-key")
        self.assertEqual(request.json_body["emotion_vector"], (0, 0, 0, 0, 0, 1, 0, 1))
        self.assertEqual(request.json_body["pad_seconds"], 0.6)
        self.assertEqual(request.json_body["speed"], 0.9)

    def test_refuses_wrong_engine_or_missing_provenance(self) -> None:
        for headers in (
            (("Content-Type", "application/json"),),
            (("Content-Type", "audio/mpeg"), ("X-TTS-Engine", "edge")),
            (("Content-Type", "audio/mpeg"), ("X-TTS-Engine", "indextts2"), ("X-TTS-Voice", "configured")),
        ):
            with self.subTest(headers=headers):
                http = HttpPort(ExternalHttpResponse(200, b"mp3", None, headers))
                client = TtsServiceClient(TtsServiceSettings("https://tts.example", "key", 30), http)
                with self.assertRaises(ExternalCallError):
                    client.synthesize(engine="indextts2", text="text", voice="configured", role="raw")

    def test_engine_readiness_is_checked_independently(self) -> None:
        http = HttpPort(ExternalHttpResponse(200, json.dumps({"state": "ready", "engines": {
            "edge": {"state": "ready", "identity": {"engine": "edge"}, "engine_identity": "engine-v1-" + "b" * 64},
            "indextts2": {"state": "failed", "identity": {}},
        }}).encode(), None, ()))
        client = TtsServiceClient(TtsServiceSettings("https://tts.example", "key", 30), http)
        self.assertEqual(client.engine_info("edge")["state"], "ready")
        with self.assertRaises(ExternalCallError):
            client.engine_info("indextts2")

    def test_settings_do_not_expose_api_key(self) -> None:
        self.assertNotIn("private-key", repr(TtsServiceSettings("https://tts.example", "private-key", 30)))

    def test_does_not_treat_other_engine_identity_as_the_requested_engine(self) -> None:
        http = HttpPort(ExternalHttpResponse(200, json.dumps({"engines": {
            "indextts2": {"state": "ready", "identity": {"engine": "edge"}},
        }}).encode(), None, ()))
        client = TtsServiceClient(TtsServiceSettings("https://tts.example", "key", 30), http)
        with self.assertRaises(ExternalCallError) as raised:
            client.engine_info("indextts2")
        self.assertEqual(raised.exception.kind, ExternalCallFailureKind.INVALID_RESPONSE)
