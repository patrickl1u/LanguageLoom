"""Tests for the internal IndexTTS HTTP surface."""

from __future__ import annotations

import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException, Response
from anki_builder_app.libs.tts.priority import TtsPriority

from anki_builder_app.tts_runtime.app import (
    LoadRequest,
    SynthesizeRequest,
    _preload_model,
    create_app,
    create_service,
    main,
)
from anki_builder_app.tts_runtime.service import (
    IndexTtsWorkerBusyError,
    IndexTtsWorkerService,
)


class _Engine:
    def reference_wav_path(self) -> Path:
        return Path("reference.wav")

    def cache_identity(self) -> str:
        return "indextts-provenance"

    def load_model(self, *, edge_fallback_enabled: bool) -> object | None:
        return self if edge_fallback_enabled else None

    def synthesize_to_mp3(
        self,
        tts_input: str,
        out_mp3: Path,
        *,
        ffmpeg_path: str | None,
        log_prefix: str,
        pad_seconds: float = 0,
        edge_fallback_enabled: bool,
        emotion_vector: tuple[float, ...] | None = None,
    ) -> bool:
        del ffmpeg_path, log_prefix, pad_seconds, emotion_vector
        if not edge_fallback_enabled:
            return False
        out_mp3.write_bytes(f"mp3:{tts_input}".encode())
        return True


class IndexTtsWorkerAppTests(unittest.TestCase):
    def setUp(self) -> None:
        service = IndexTtsWorkerService(
            engine=_Engine(),
            max_pending=1,
            queue_timeout_seconds=1,
            ffmpeg_path=None,
        )
        self.app = create_app(service)

    def test_health_and_load_endpoints(self) -> None:
        health = _endpoint(self.app, "/health")()
        with self.assertRaises(HTTPException) as not_ready:
            _endpoint(self.app, "/ready")()
        ready = _endpoint(self.app, "/v1/load")(LoadRequest(edge_fallback_enabled=True))
        readiness = _endpoint(self.app, "/ready")()

        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["model_state"], "not_loaded")
        self.assertEqual(not_ready.exception.status_code, 503)
        self.assertEqual(ready, {"ready": True})
        self.assertEqual(readiness["status"], "ready")

    def test_health_maps_unrecoverable_model_failure_to_http_503(self) -> None:
        service = Mock(spec=IndexTtsWorkerService)
        service.health.return_value = {
            "status": "unhealthy",
            "model_state": "failed",
            "active": False,
            "pending": 0,
        }
        app = create_app(service)

        with self.assertRaises(HTTPException) as raised:
            _endpoint(app, "/health")()

        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(raised.exception.detail["model_state"], "failed")

    def test_lifespan_preloads_model_without_blocking_app_construction(self) -> None:
        service = IndexTtsWorkerService(
            engine=_Engine(),
            max_pending=1,
            queue_timeout_seconds=1,
            ffmpeg_path=None,
        )
        app = create_app(service, preload_edge_fallback_enabled=True)

        async def run_lifespan() -> None:
            async with app.router.lifespan_context(app):
                for _attempt in range(100):
                    if service.readiness()["status"] == "ready":
                        return
                    await asyncio.sleep(0.005)
                self.fail("IndexTTS preload did not finish")

        asyncio.run(run_lifespan())

        self.assertEqual(service.readiness()["status"], "ready")

    def test_create_app_builds_default_service_and_preload_setting(self) -> None:
        config = SimpleNamespace(
            tts=SimpleNamespace(edge_fallback_enabled=False),
        )
        service = Mock(spec=IndexTtsWorkerService)

        with (
            patch(
                "anki_builder_app.tts_runtime.app.load_app_config",
                return_value=config,
            ),
            patch(
                "anki_builder_app.tts_runtime.app.create_service",
                return_value=service,
            ) as create_worker,
        ):
            app = create_app()

        create_worker.assert_called_once_with(config)
        self.assertIsNotNone(_endpoint(app, "/ready"))

    def test_preload_logs_model_failure_and_unavailable_result(self) -> None:
        worker = Mock(spec=IndexTtsWorkerService)
        worker.load_model.side_effect = RuntimeError("load failed")

        with self.assertLogs(
            "anki_builder_app.tts_runtime.app",
            level="ERROR",
        ) as failure_logs:
            _preload_model(worker, edge_fallback_enabled=True)

        self.assertIn("model preload failed", failure_logs.output[0])
        worker.load_model.side_effect = None
        worker.load_model.return_value = False
        with self.assertLogs(
            "anki_builder_app.tts_runtime.app",
            level="ERROR",
        ) as unavailable_logs:
            _preload_model(worker, edge_fallback_enabled=False)

        self.assertIn("preload was unavailable", unavailable_logs.output[0])

    def test_synthesis_returns_mp3_and_unavailable_status(self) -> None:
        response = _endpoint(self.app, "/v1/synthesize")(
            SynthesizeRequest(
                text="hello",
                log_prefix="test",
                pad_seconds=0,
                edge_fallback_enabled=True,
            )
        )

        self.assertIsInstance(response, Response)
        self.assertEqual(response.media_type, "audio/mpeg")
        self.assertEqual(response.body, b"mp3:hello")

        with self.assertRaises(HTTPException) as raised:
            _endpoint(self.app, "/v1/synthesize")(
                SynthesizeRequest(
                    text="hello",
                    log_prefix="test",
                    pad_seconds=0,
                    edge_fallback_enabled=False,
                )
            )
        self.assertEqual(raised.exception.status_code, 503)

    def test_pydantic_contract_rejects_empty_text(self) -> None:
        with self.assertRaises(ValueError):
            SynthesizeRequest(
                text="",
                log_prefix="test",
                edge_fallback_enabled=True,
            )
        with self.assertRaises(ValueError):
            SynthesizeRequest(
                text="sentence",
                log_prefix="test",
                edge_fallback_enabled=True,
                emotion_vector=(0.1,),
            )
        with self.assertRaises(ValueError):
            SynthesizeRequest(
                text="sentence",
                log_prefix="test",
                edge_fallback_enabled=True,
                emotion_vector=(0, 0, 0, 0, 0, 1.1, 0, 0),
            )

    def test_synthesis_endpoint_forwards_explicit_emotion_vector(self) -> None:
        worker = Mock(spec=IndexTtsWorkerService)
        worker.synthesize.return_value = b"audio"
        app = create_app(worker)
        vector = (0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 1.0)

        response = _endpoint(app, "/v1/synthesize")(
            SynthesizeRequest(
                text="sentence",
                log_prefix="test",
                edge_fallback_enabled=False,
                emotion_vector=vector,
            )
        )

        self.assertEqual(response.body, b"audio")
        worker.synthesize.assert_called_once_with(
            "sentence",
            log_prefix="test",
            pad_seconds=0,
            edge_fallback_enabled=False,
            emotion_vector=vector,
            priority=TtsPriority.INTERACTIVE,
        )

    def test_background_wire_priority_is_forwarded_and_unknown_priority_rejected(self) -> None:
        worker = Mock(spec=IndexTtsWorkerService)
        worker.synthesize.side_effect = IndexTtsWorkerBusyError("background not admitted")
        app = create_app(worker)
        request = SynthesizeRequest.model_validate({
            "text": "audio", "log_prefix": "background", "edge_fallback_enabled": False,
            "priority": "background",
        })
        with self.assertRaises(HTTPException) as raised:
            _endpoint(app, "/v1/synthesize")(request)
        self.assertEqual(raised.exception.status_code, 429)
        self.assertEqual(worker.synthesize.call_args.kwargs["priority"], TtsPriority.BACKGROUND)
        with self.assertRaises(ValueError):
            SynthesizeRequest.model_validate({
                "text": "audio", "log_prefix": "background", "edge_fallback_enabled": False,
                "priority": "urgent",
            })

    def test_busy_worker_maps_load_and_synthesis_to_http_429(self) -> None:
        worker = Mock(spec=IndexTtsWorkerService)
        worker.health.return_value = {"status": "ok"}
        worker.load_model.side_effect = IndexTtsWorkerBusyError("load busy")
        worker.synthesize.side_effect = IndexTtsWorkerBusyError("synthesis busy")
        app = create_app(worker)

        with self.assertRaises(HTTPException) as load_error:
            _endpoint(app, "/v1/load")(LoadRequest(edge_fallback_enabled=True))
        self.assertEqual(load_error.exception.status_code, 429)
        self.assertEqual(load_error.exception.detail, "load busy")

        with self.assertRaises(HTTPException) as synthesis_error:
            _endpoint(app, "/v1/synthesize")(
                SynthesizeRequest(
                    text="hello",
                    log_prefix="test",
                    edge_fallback_enabled=True,
                )
            )
        self.assertEqual(synthesis_error.exception.status_code, 429)
        self.assertEqual(synthesis_error.exception.detail, "synthesis busy")

    def test_create_service_uses_configured_worker_limits(self) -> None:
        tts = SimpleNamespace(
            indextts_worker_max_pending=7,
            indextts_worker_queue_timeout_seconds=2.5,
            ffmpeg_path="ffmpeg-custom",
        )
        engine = _Engine()

        with patch(
            "anki_builder_app.tts_runtime.app.create_local_index_tts_engine",
            return_value=engine,
        ) as create_engine:
            service = create_service(SimpleNamespace(tts=tts))

        create_engine.assert_called_once_with(tts)
        self.assertIs(service.engine, engine)
        self.assertEqual(service.queue_timeout_seconds, 2.5)
        self.assertEqual(service.ffmpeg_path, "ffmpeg-custom")

    def test_main_runs_uvicorn_with_worker_bind_config(self) -> None:
        tts = SimpleNamespace(
            indextts_worker_bind_host="127.0.0.7",
            indextts_worker_port=9123,
            edge_fallback_enabled=True,
        )
        config = SimpleNamespace(tts=tts)
        service = Mock(spec=IndexTtsWorkerService)
        app = object()

        with (
            patch(
                "anki_builder_app.tts_runtime.app.load_app_config",
                return_value=config,
            ),
            patch(
                "anki_builder_app.tts_runtime.app.create_service",
                return_value=service,
            ) as create_worker,
            patch(
                "anki_builder_app.tts_runtime.app.create_app",
                return_value=app,
            ) as create_worker_app,
            patch("uvicorn.run") as run,
        ):
            main()

        create_worker.assert_called_once_with(config)
        create_worker_app.assert_called_once_with(
            service,
            preload_edge_fallback_enabled=True,
        )
        run.assert_called_once_with(
            app,
            host="127.0.0.7",
            port=9123,
            access_log=False,
            log_config=None,
        )


def _endpoint(app, path: str):
    for route in app.routes:
        if getattr(route, "path", None) == path:
            return route.endpoint
    raise AssertionError(f"missing route: {path}")


if __name__ == "__main__":
    unittest.main()
