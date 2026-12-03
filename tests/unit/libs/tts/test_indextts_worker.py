"""Tests for the remote IndexTTS worker client."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from anki_builder_app.external.calls import (
    ExternalCallError,
    ExternalCallFailureKind,
)
from anki_builder_app.external.http import ExternalHttpResponse
from anki_builder_app.libs.tts.indextts_worker import (
    IndexTtsWorkerClient,
    IndexTtsWorkerSettings,
)
from anki_builder_app.libs.tts.priority import TtsBusyError, TtsPriority


MODEL_REVISION = "1" * 40
SOURCE_REVISION = "2" * 40


def _response(
    *,
    content: bytes = b"",
    payload: object | None = None,
    content_type: str = "audio/mpeg",
) -> ExternalHttpResponse:
    body = json.dumps(payload).encode("utf-8") if payload is not None else content
    return ExternalHttpResponse(
        status_code=200,
        body=body,
        encoding="utf-8",
        headers=(("Content-Type", content_type),) if content_type else (),
    )


class _HttpClient:
    def __init__(self, response: ExternalHttpResponse | BaseException) -> None:
        self.response = response
        self.requests: list[object] = []

    def execute(self, request):
        self.requests.append(request)
        if isinstance(self.response, BaseException):
            raise self.response
        return self.response


class IndexTtsWorkerClientTests(unittest.TestCase):
    def test_background_priority_is_sent_and_busy_is_retriable_without_fallback(self) -> None:
        failure = ExternalCallError(
            provider_id="indextts_worker", operation="synthesize",
            kind=ExternalCallFailureKind.REJECTED, message="queue full",
            retryable=True, status_code=429,
        )
        http_client = _HttpClient(failure)
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "audio.mp3"
            with self.assertRaises(TtsBusyError):
                _client(http_client).synthesize_to_mp3(
                    "private card text", path, ffmpeg_path=None, log_prefix="refresh",
                    edge_fallback_enabled=False, priority=TtsPriority.BACKGROUND,
                )
            self.assertFalse(path.exists())
        self.assertEqual(len(http_client.requests), 1)
        self.assertEqual(http_client.requests[0].json_body["priority"], "background")

    def test_admitted_background_request_publishes_nonempty_audio(self) -> None:
        http_client = _HttpClient(_response(content=b"background-mp3"))
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "audio.mp3"
            self.assertTrue(_client(http_client).synthesize_to_mp3(
                "audio", path, ffmpeg_path=None, log_prefix="refresh",
                edge_fallback_enabled=False, priority=TtsPriority.BACKGROUND,
                deadline_monotonic=123.0,
            ))
            self.assertEqual(path.read_bytes(), b"background-mp3")
        self.assertEqual(http_client.requests[0].deadline_monotonic, 123.0)
        self.assertNotIn("deadline_monotonic", http_client.requests[0].json_body)

    def test_settings_reject_mutable_revision_labels(self) -> None:
        for field_name in ("model_revision", "source_revision"):
            for invalid_revision in (
                "main",
                f" {MODEL_REVISION}",
                f"{MODEL_REVISION} ",
                None,
            ):
                values = {
                    "model_revision": MODEL_REVISION,
                    "source_revision": SOURCE_REVISION,
                }
                values[field_name] = invalid_revision
                with self.subTest(
                    field_name=field_name,
                    invalid_revision=invalid_revision,
                ), self.assertRaisesRegex(ValueError, field_name):
                    IndexTtsWorkerSettings(
                        mode="true",
                        worker_url="http://worker:8791",
                        timeout_seconds=10,
                        reference_wav=Path("reference.wav"),
                        model_repo="owner/model",
                        **values,  # type: ignore[arg-type]
                    )

    def test_synthesis_publishes_worker_audio_atomically(self) -> None:
        with TemporaryDirectory() as temp_dir:
            http_client = _HttpClient(_response(content=b"mp3-audio"))
            client = _client(http_client)
            output = Path(temp_dir) / "nested" / "audio.mp3"

            succeeded = client.synthesize_to_mp3(
                "hello",
                output,
                ffmpeg_path="/ignored/ffmpeg",
                log_prefix="test_tts",
                pad_seconds=0.5,
                edge_fallback_enabled=True,
            )

            self.assertTrue(succeeded)
            self.assertEqual(output.read_bytes(), b"mp3-audio")
            request = http_client.requests[0]
            self.assertEqual(request.url, "http://speech-worker.example:8791/v1/synthesize")
            self.assertEqual(
                request.json_body,
                {
                    "text": "hello",
                    "log_prefix": "test_tts",
                    "pad_seconds": 0.5,
                    "edge_fallback_enabled": True,
                },
            )

    def test_disabled_mode_never_contacts_worker(self) -> None:
        http_client = _HttpClient(_response(content=b"unused"))
        client = _client(http_client, mode="false")

        self.assertIsNone(client.load_model(edge_fallback_enabled=True))
        self.assertFalse(
            client.synthesize_to_mp3(
                "hello",
                Path("unused.mp3"),
                ffmpeg_path=None,
                log_prefix="test",
                edge_fallback_enabled=True,
            )
        )
        self.assertEqual(http_client.requests, [])

    def test_explicit_emotion_vector_is_sent_only_when_requested(self) -> None:
        with TemporaryDirectory() as temp_dir:
            http_client = _HttpClient(_response(content=b"mp3-audio"))
            client = _client(http_client)
            vector = (0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 1.0)

            self.assertTrue(
                client.synthesize_to_mp3(
                    "sentence",
                    Path(temp_dir) / "sentence.mp3",
                    ffmpeg_path=None,
                    log_prefix="test_tts",
                    edge_fallback_enabled=True,
                    emotion_vector=vector,
                )
            )

        self.assertEqual(http_client.requests[0].json_body["emotion_vector"], list(vector))

    def test_busy_or_unavailable_worker_allows_configured_fallback(self) -> None:
        failure = ExternalCallError(
            provider_id="indextts_worker",
            operation="synthesize",
            kind=ExternalCallFailureKind.REJECTED,
            message="queue full",
            retryable=True,
            status_code=429,
        )
        http_client = _HttpClient(failure)
        client = _client(http_client)

        self.assertFalse(
            client.synthesize_to_mp3(
                "hello",
                Path("unused.mp3"),
                ffmpeg_path=None,
                log_prefix="test",
                edge_fallback_enabled=True,
            )
        )

    def test_empty_audio_does_not_replace_existing_output(self) -> None:
        with TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "audio.mp3"
            output.write_bytes(b"existing")
            client = _client(_HttpClient(_response(content=b"")))

            self.assertFalse(
                client.synthesize_to_mp3(
                    "hello",
                    output,
                    ffmpeg_path=None,
                    log_prefix="test",
                    edge_fallback_enabled=True,
                )
            )
            self.assertEqual(output.read_bytes(), b"existing")

    def test_unexpected_or_missing_content_type_does_not_publish_audio(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            for content_type in ("application/octet-stream", ""):
                with self.subTest(content_type=content_type):
                    output = root / f"audio-{len(content_type)}.mp3"
                    output.write_bytes(b"existing")
                    client = _client(
                        _HttpClient(
                            _response(
                                content=b"mp3-audio",
                                content_type=content_type,
                            )
                        )
                    )

                    self.assertFalse(
                        client.synthesize_to_mp3(
                            "hello",
                            output,
                            ffmpeg_path=None,
                            log_prefix="test",
                            edge_fallback_enabled=False,
                        )
                    )
                    self.assertEqual(output.read_bytes(), b"existing")

    def test_audio_mpeg_content_type_accepts_parameters_and_mixed_case(self) -> None:
        with TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "audio.mp3"
            client = _client(
                _HttpClient(
                    _response(
                        content=b"mp3-audio",
                        content_type="Audio/MPEG; charset=binary",
                    )
                )
            )

            self.assertTrue(
                client.synthesize_to_mp3(
                    "hello",
                    output,
                    ffmpeg_path=None,
                    log_prefix="test",
                    edge_fallback_enabled=False,
                )
            )

    def test_load_requires_explicit_ready_response(self) -> None:
        ready = _client(_HttpClient(_response(payload={"ready": True})))
        unavailable = _client(_HttpClient(_response(payload={"ready": False})))
        malformed = _client(_HttpClient(_response(payload=[])))

        self.assertIs(
            ready.load_model(edge_fallback_enabled=False),
            ready,
        )
        self.assertIsNone(unavailable.load_model(edge_fallback_enabled=False))
        self.assertIsNone(malformed.load_model(edge_fallback_enabled=False))

    def test_cache_identity_is_bound_to_remote_model_and_reference_bytes(self) -> None:
        with TemporaryDirectory() as temp_dir:
            reference = Path(temp_dir) / "reference.wav"
            reference.write_bytes(b"reference-audio")
            http_client = _HttpClient(_response())
            client = _client(
                http_client,
                reference_wav=reference,
            )

            identity = client.cache_identity()
            reference.write_bytes(b"changed-after-client-construction")

            self.assertTrue(identity.startswith("indextts-provenance-v1-"))
            self.assertNotEqual(client.cache_identity(), identity)
            self.assertEqual(http_client.requests, [])


def _client(
    http_client: _HttpClient,
    *,
    mode: str = "true",
    reference_wav: Path = Path("/data/reference.wav"),
) -> IndexTtsWorkerClient:
    return IndexTtsWorkerClient(
        IndexTtsWorkerSettings(
            mode=mode,
            worker_url="http://speech-worker.example:8791",
            timeout_seconds=10,
            reference_wav=reference_wav,
            model_repo="owner/model",
            model_revision=MODEL_REVISION,
            source_revision=SOURCE_REVISION,
        ),
        http_client,
    )


if __name__ == "__main__":
    unittest.main()
