"""Tests for the configured Edge TTS provider boundary."""

from __future__ import annotations

import asyncio
import math
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

import aiohttp
from edge_tts import exceptions as edge_exceptions

from anki_builder_app.external.calls import (
    ExternalCallError,
    ExternalCallFailureKind,
)
from anki_builder_app.libs.tts.edge_tts import (
    EdgeTtsEngine,
    EdgeTtsError,
    EdgeTtsLibraryClient,
    EdgeTtsSettings,
    classify_edge_tts_exception,
)


class RecordingClient:
    def __init__(self, *, payload: bytes = b"edge-audio") -> None:
        self.payload = payload
        self.calls: list[tuple[str, Path, str, float]] = []

    async def save(
        self,
        text: str,
        path: Path,
        *,
        voice: str,
        transport_timeout_seconds: float,
    ) -> None:
        self.calls.append((text, path, voice, transport_timeout_seconds))
        path.write_bytes(self.payload)


class SlowClient:
    async def save(
        self,
        text: str,
        path: Path,
        *,
        voice: str,
        transport_timeout_seconds: float,
    ) -> None:
        await asyncio.sleep(1)


class EmptyClient:
    async def save(
        self,
        text: str,
        path: Path,
        *,
        voice: str,
        transport_timeout_seconds: float,
    ) -> None:
        return None


class EdgeTtsEngineTests(unittest.IsolatedAsyncioTestCase):
    def test_settings_require_positive_finite_timeout(self) -> None:
        for timeout in (0, -1, math.inf, -math.inf, math.nan):
            with self.subTest(timeout=timeout):
                with self.assertRaisesRegex(ValueError, "positive and finite"):
                    EdgeTtsSettings(timeout_seconds=timeout)

    def test_engine_requires_explicit_settings_and_client(self) -> None:
        with self.assertRaises(TypeError):
            EdgeTtsEngine()
        with self.assertRaises(TypeError):
            EdgeTtsEngine(EdgeTtsSettings(timeout_seconds=1))

    async def test_engine_synthesizes_with_explicit_voice_and_timeout(self) -> None:
        client = RecordingClient()
        engine = EdgeTtsEngine(EdgeTtsSettings(timeout_seconds=7.5), client)
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "audio.mp3"

            await engine.synthesize_async(" text ", output, voice=" voice ")

            self.assertEqual(output.read_bytes(), b"edge-audio")
        self.assertEqual(client.calls[0][0], "text")
        self.assertEqual(client.calls[0][2], "voice")
        self.assertEqual(client.calls[0][3], 7.5)

    async def test_engine_rejects_blank_text_and_voice(self) -> None:
        engine = EdgeTtsEngine(EdgeTtsSettings(timeout_seconds=1), RecordingClient())
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "audio.mp3"
            with self.assertRaisesRegex(ValueError, "text"):
                await engine.synthesize_async(" ", output, voice="voice")
            with self.assertRaisesRegex(ValueError, "voice"):
                await engine.synthesize_async("text", output, voice=" ")

    async def test_configured_timeout_is_typed_and_retryable(self) -> None:
        engine = EdgeTtsEngine(EdgeTtsSettings(timeout_seconds=0.01), SlowClient())

        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaises(EdgeTtsError) as captured:
                await engine.synthesize_async(
                    "text",
                    Path(temp_dir) / "audio.mp3",
                    voice="voice",
                )

        self.assertEqual(captured.exception.kind, ExternalCallFailureKind.TIMEOUT)
        self.assertTrue(captured.exception.retryable)

    async def test_caller_deadline_caps_timeout_and_classifies_cancellation(self) -> None:
        engine = EdgeTtsEngine(EdgeTtsSettings(timeout_seconds=10), SlowClient())

        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaises(EdgeTtsError) as captured:
                await engine.synthesize_async(
                    "text",
                    Path(temp_dir) / "audio.mp3",
                    voice="voice",
                    deadline_monotonic=time.monotonic() + 0.01,
                )

        self.assertEqual(captured.exception.kind, ExternalCallFailureKind.CANCELLED)
        self.assertFalse(captured.exception.retryable)

    async def test_expired_deadline_does_not_start_client(self) -> None:
        client = RecordingClient()
        engine = EdgeTtsEngine(EdgeTtsSettings(timeout_seconds=1), client)

        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaises(EdgeTtsError) as captured:
                await engine.synthesize_async(
                    "text",
                    Path(temp_dir) / "audio.mp3",
                    voice="voice",
                    deadline_monotonic=time.monotonic() - 1,
                )

        self.assertEqual(captured.exception.kind, ExternalCallFailureKind.CANCELLED)
        self.assertEqual(client.calls, [])

    async def test_task_cancellation_propagates(self) -> None:
        engine = EdgeTtsEngine(EdgeTtsSettings(timeout_seconds=10), SlowClient())
        with tempfile.TemporaryDirectory() as temp_dir:
            task = asyncio.create_task(
                engine.synthesize_async(
                    "text",
                    Path(temp_dir) / "audio.mp3",
                    voice="voice",
                )
            )
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

    async def test_empty_provider_output_is_invalid_response(self) -> None:
        engine = EdgeTtsEngine(EdgeTtsSettings(timeout_seconds=1), EmptyClient())

        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaises(EdgeTtsError) as captured:
                await engine.synthesize_async(
                    "text",
                    Path(temp_dir) / "audio.mp3",
                    voice="voice",
                )

        self.assertEqual(
            captured.exception.kind,
            ExternalCallFailureKind.INVALID_RESPONSE,
        )

    async def test_late_completion_is_converted_to_edge_error(self) -> None:
        engine = EdgeTtsEngine(EdgeTtsSettings(timeout_seconds=1), RecordingClient())
        late = ExternalCallError(
            provider_id="edge_tts",
            operation="synthesize",
            kind=ExternalCallFailureKind.CANCELLED,
            message="late",
            retryable=False,
        )
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch(
                "anki_builder_app.libs.tts.edge_tts.resolve_external_call_timeout",
                side_effect=[1.0, late],
            ),
        ):
            with self.assertRaises(EdgeTtsError) as captured:
                await engine.synthesize_async(
                    "text",
                    Path(temp_dir) / "audio.mp3",
                    voice="voice",
                    deadline_monotonic=123.0,
                )

        self.assertEqual(captured.exception.kind, ExternalCallFailureKind.CANCELLED)

    def test_mp3_publication_is_atomic_and_falls_back_to_source_copy(self) -> None:
        engine = EdgeTtsEngine(
            EdgeTtsSettings(timeout_seconds=1),
            RecordingClient(),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "audio.mp3"
            output.write_bytes(b"old")
            with patch(
                "anki_builder_app.libs.tts.edge_tts.transcode_to_mp3",
                return_value=False,
            ):
                result = engine.synthesize_to_mp3(
                    "text",
                    output,
                    ffmpeg_path=None,
                    voice="voice",
                )

            self.assertIsNone(result)
            self.assertEqual(output.read_bytes(), b"edge-audio")
            self.assertEqual(list(Path(temp_dir).glob(".audio.mp3.*")), [])

    def test_transcoded_mp3_is_published(self) -> None:
        engine = EdgeTtsEngine(
            EdgeTtsSettings(timeout_seconds=1),
            RecordingClient(),
        )

        def transcode(_source: Path, target: Path, **_kwargs: object) -> bool:
            target.write_bytes(b"transcoded")
            return True

        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "audio.mp3"
            with patch(
                "anki_builder_app.libs.tts.edge_tts.transcode_to_mp3",
                side_effect=transcode,
            ):
                engine.synthesize_to_mp3(
                    "text",
                    output,
                    ffmpeg_path="ffmpeg",
                    voice="voice",
                )

            self.assertEqual(output.read_bytes(), b"transcoded")

    def test_empty_transcoded_mp3_is_rejected_without_replacing_existing_file(self) -> None:
        engine = EdgeTtsEngine(
            EdgeTtsSettings(timeout_seconds=1),
            RecordingClient(),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "audio.mp3"
            output.write_bytes(b"old")
            with (
                patch(
                    "anki_builder_app.libs.tts.edge_tts.transcode_to_mp3",
                    return_value=True,
                ),
                self.assertRaises(EdgeTtsError) as captured,
            ):
                engine.synthesize_to_mp3(
                    "text",
                    output,
                    ffmpeg_path="ffmpeg",
                    voice="voice",
                )

            self.assertEqual(
                captured.exception.kind,
                ExternalCallFailureKind.INVALID_RESPONSE,
            )
            self.assertEqual(output.read_bytes(), b"old")

    def test_temporary_file_creation_failure_cleans_partial_source(self) -> None:
        engine = EdgeTtsEngine(
            EdgeTtsSettings(timeout_seconds=1),
            RecordingClient(),
        )
        created_source: Path | None = None
        real_mkstemp = tempfile.mkstemp

        def fail_after_source(*args: object, **kwargs: object) -> tuple[int, str]:
            nonlocal created_source
            if created_source is None:
                descriptor, name = real_mkstemp(*args, **kwargs)
                created_source = Path(name)
                return descriptor, name
            raise OSError("stage creation failed")

        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch(
                "anki_builder_app.libs.tts.edge_tts.tempfile.mkstemp",
                side_effect=fail_after_source,
            ),
            self.assertRaisesRegex(OSError, "stage creation failed"),
        ):
            engine.synthesize_to_mp3(
                "text",
                Path(temp_dir) / "audio.mp3",
                ffmpeg_path=None,
                voice="voice",
            )

        self.assertIsNotNone(created_source)
        assert created_source is not None
        self.assertFalse(created_source.exists())

    def test_initial_temporary_file_creation_failure_propagates(self) -> None:
        engine = EdgeTtsEngine(
            EdgeTtsSettings(timeout_seconds=1),
            RecordingClient(),
        )
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch(
                "anki_builder_app.libs.tts.edge_tts.tempfile.mkstemp",
                side_effect=OSError("source creation failed"),
            ),
            self.assertRaisesRegex(OSError, "source creation failed"),
        ):
            engine.synthesize_to_mp3(
                "text",
                Path(temp_dir) / "audio.mp3",
                ffmpeg_path=None,
                voice="voice",
            )

    def test_publication_failure_preserves_existing_file_and_cleans_stage(self) -> None:
        engine = EdgeTtsEngine(
            EdgeTtsSettings(timeout_seconds=1),
            RecordingClient(),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "audio.mp3"
            output.write_bytes(b"old")
            with (
                patch(
                    "anki_builder_app.libs.tts.edge_tts.transcode_to_mp3",
                    side_effect=OSError("transcode failed"),
                ),
                self.assertRaisesRegex(OSError, "transcode failed"),
            ):
                engine.synthesize_to_mp3(
                    "text",
                    output,
                    ffmpeg_path="ffmpeg",
                    voice="voice",
                )

            self.assertEqual(output.read_bytes(), b"old")
            self.assertEqual(list(Path(temp_dir).glob(".audio.mp3.*")), [])


class EdgeTtsLibraryClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_library_client_sends_selected_voices_to_supported_endpoint(self) -> None:
        headers = b"X-RequestId:test\r\nContent-Type:audio/mpeg\r\nPath:audio\r\n"
        audio = b"provider audio bytes"
        message = len(headers).to_bytes(2, "big") + headers + audio
        for voice, text in (
            ("zh-TW-YunJheNeural", "你好。"),
            ("zh-CN-YunxiNeural", "你好。"),
            ("ja-JP-NanamiNeural", "こんにちは。"),
        ):
            with self.subTest(voice=voice), tempfile.TemporaryDirectory() as folder:
                websocket = AsyncMock()
                websocket.__aiter__.return_value = [
                    aiohttp.WSMessage(aiohttp.WSMsgType.BINARY, message, ""),
                    aiohttp.WSMessage(
                        aiohttp.WSMsgType.TEXT, "Path:turn.end\r\n\r\n", ""
                    ),
                ]
                connection = AsyncMock()
                connection.__aenter__.return_value = websocket
                session = AsyncMock()
                session.__aenter__.return_value = session
                session.ws_connect = Mock(return_value=connection)
                output = Path(folder) / "audio.mp3"
                with patch("aiohttp.ClientSession", return_value=session):
                    await EdgeTtsLibraryClient().save(
                        text, output, voice=voice, transport_timeout_seconds=3
                    )

                endpoint = urlsplit(session.ws_connect.call_args.args[0])
                self.assertEqual(endpoint.scheme, "wss")
                self.assertEqual(endpoint.hostname, "api.msedgeservices.com")
                self.assertEqual(endpoint.path, "/tts/cognitiveservices/websocket/v1")
                query = parse_qs(endpoint.query)
                self.assertIn("Ocp-Apim-Subscription-Key", query)
                self.assertNotIn("TrustedClientToken", query)
                for key in ("Sec-MS-GEC", "Sec-MS-GEC-Version", "ConnectionId"):
                    self.assertTrue(query[key][0])
                sent_messages = [call.args[0] for call in websocket.send_str.call_args_list]
                ssml = next(value for value in sent_messages if "Path:ssml" in value)
                self.assertIn(text, ssml)
                self.assertIn(voice.rsplit("-", 1)[1], ssml)
                self.assertTrue(
                    any("audio-24khz-48kbitrate-mono-mp3" in value for value in sent_messages)
                )
                self.assertEqual(output.read_bytes(), audio)

    async def test_library_client_configures_both_socket_timeouts(self) -> None:
        communicator = Mock()
        communicator.save = AsyncMock()
        with patch(
            "anki_builder_app.libs.tts.edge_tts.edge_tts.Communicate",
            return_value=communicator,
        ) as communicate:
            await EdgeTtsLibraryClient().save(
                "text",
                Path("audio.mp3"),
                voice="voice",
                transport_timeout_seconds=2.1,
            )

        communicate.assert_called_once_with(
            text="text",
            voice="voice",
            connect_timeout=3,
            receive_timeout=3,
        )
        communicator.save.assert_awaited_once_with("audio.mp3")

    async def test_library_client_raises_classified_failure(self) -> None:
        communicator = Mock()
        communicator.save = AsyncMock(
            side_effect=edge_exceptions.NoAudioReceived("none")
        )
        with patch(
            "anki_builder_app.libs.tts.edge_tts.edge_tts.Communicate",
            return_value=communicator,
        ):
            with self.assertRaises(EdgeTtsError) as captured:
                await EdgeTtsLibraryClient().save(
                    "text",
                    Path("audio.mp3"),
                    voice="voice",
                    transport_timeout_seconds=1,
                )

        self.assertEqual(
            captured.exception.kind,
            ExternalCallFailureKind.INVALID_RESPONSE,
        )

    async def test_library_client_propagates_unknown_failures(self) -> None:
        communicator = Mock()
        communicator.save = AsyncMock(side_effect=RuntimeError("programming error"))
        with patch(
            "anki_builder_app.libs.tts.edge_tts.edge_tts.Communicate",
            return_value=communicator,
        ):
            with self.assertRaisesRegex(RuntimeError, "programming error"):
                await EdgeTtsLibraryClient().save(
                    "text",
                    Path("audio.mp3"),
                    voice="voice",
                    transport_timeout_seconds=1,
                )

    async def test_library_client_propagates_task_cancellation(self) -> None:
        communicator = Mock()
        communicator.save = AsyncMock(side_effect=asyncio.CancelledError())
        with patch(
            "anki_builder_app.libs.tts.edge_tts.edge_tts.Communicate",
            return_value=communicator,
        ):
            with self.assertRaises(asyncio.CancelledError):
                await EdgeTtsLibraryClient().save(
                    "text",
                    Path("audio.mp3"),
                    voice="voice",
                    transport_timeout_seconds=1,
                )

    def test_exception_classification_preserves_stable_metadata(self) -> None:
        response_error = aiohttp.ClientResponseError(
            request_info=Mock(),
            history=(),
            status=503,
            message="unavailable",
        )
        rejected_handshake = aiohttp.WSServerHandshakeError(
            request_info=Mock(), history=(), status=403, message="Forbidden"
        )
        cases = (
            (
                aiohttp.ServerTimeoutError("timeout"),
                ExternalCallFailureKind.TIMEOUT,
                True,
            ),
            (response_error, ExternalCallFailureKind.REJECTED, True),
            (rejected_handshake, ExternalCallFailureKind.REJECTED, False),
            (
                aiohttp.ClientConnectionError("connection"),
                ExternalCallFailureKind.UNAVAILABLE,
                True,
            ),
            (
                edge_exceptions.UnknownResponse("bad"),
                ExternalCallFailureKind.INVALID_RESPONSE,
                False,
            ),
            (
                edge_exceptions.WebSocketError("socket"),
                ExternalCallFailureKind.TRANSPORT,
                True,
            ),
            (ValueError("voice"), ExternalCallFailureKind.REJECTED, False),
        )
        for source, kind, retryable in cases:
            with self.subTest(source=source):
                classified = classify_edge_tts_exception(source)
                self.assertIsNotNone(classified)
                assert classified is not None
                self.assertEqual(classified.kind, kind)
                self.assertEqual(classified.retryable, retryable)
        self.assertEqual(
            classify_edge_tts_exception(response_error).status_code,
            503,
        )
        self.assertEqual(
            str(classify_edge_tts_exception(rejected_handshake)),
            "Edge TTS returned HTTP 403",
        )
        self.assertIsNone(classify_edge_tts_exception(RuntimeError("unknown")))


if __name__ == "__main__":
    unittest.main()
