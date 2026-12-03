"""Tests for bounded IndexTTS execution."""

from __future__ import annotations

import threading
import time
import unittest
from pathlib import Path
from anki_builder_app.libs.tts.priority import TtsPriority

from anki_builder_app.tts_runtime.service import (
    IndexTtsWorkerBusyError,
    IndexTtsWorkerService,
    _BoundedExecutionLane,
)


class _RecordingEngine:
    def __init__(self, *, delay_seconds: float = 0.005) -> None:
        self.delay_seconds = delay_seconds
        self._lock = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.started = threading.Event()
        self.release = threading.Event()
        self.block = False
        self.emotion_vectors: list[tuple[float, ...] | None] = []
        self.inputs: list[str] = []

    def reference_wav_path(self) -> Path:
        return Path("reference.wav")

    def cache_identity(self) -> str:
        return "indextts-provenance"

    def load_model(self, *, edge_fallback_enabled: bool) -> object | None:
        del edge_fallback_enabled
        return self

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
        del ffmpeg_path, log_prefix, pad_seconds, edge_fallback_enabled
        self.emotion_vectors.append(emotion_vector)
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.inputs.append(tts_input)
        self.started.set()
        if self.block:
            self.release.wait(timeout=2)
        else:
            time.sleep(self.delay_seconds)
        out_mp3.write_bytes(tts_input.encode("utf-8"))
        with self._lock:
            self.active -= 1
        return True


class _FailingLoadEngine(_RecordingEngine):
    def load_model(self, *, edge_fallback_enabled: bool) -> object | None:
        del edge_fallback_enabled
        raise RuntimeError("load failed")


class _FailingReadinessEngine(_RecordingEngine):
    def __init__(self) -> None:
        super().__init__()
        self.load_calls = 0

    def load_model(self, *, edge_fallback_enabled: bool) -> object | None:
        del edge_fallback_enabled
        self.load_calls += 1
        if self.load_calls > 1:
            raise RuntimeError("readiness probe failed")
        return self


class _UnavailableAfterSynthesisEngine(_RecordingEngine):
    def __init__(self) -> None:
        super().__init__()
        self.available = True

    def load_model(self, *, edge_fallback_enabled: bool) -> object | None:
        del edge_fallback_enabled
        return self if self.available else None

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
        del (
            tts_input,
            out_mp3,
            ffmpeg_path,
            log_prefix,
            pad_seconds,
            edge_fallback_enabled,
            emotion_vector,
        )
        self.available = False
        return False


class IndexTtsWorkerServiceTests(unittest.TestCase):
    def test_background_is_opportunistic_and_pending_interactive_requests_keep_fifo(self) -> None:
        engine = _RecordingEngine(delay_seconds=0)
        engine.block = True
        service = _service(engine, max_pending=2)
        results: list[bytes | None] = []
        failures: list[BaseException] = []

        def synthesize(text: str, priority: TtsPriority) -> None:
            try:
                results.append(service.synthesize(
                    text, log_prefix="test", pad_seconds=0,
                    edge_fallback_enabled=False, priority=priority,
                ))
            except BaseException as exc:
                failures.append(exc)

        background = threading.Thread(target=synthesize, args=("background-first", TtsPriority.BACKGROUND))
        first = threading.Thread(target=synthesize, args=("interactive-first", TtsPriority.INTERACTIVE))
        second = threading.Thread(target=synthesize, args=("interactive-second", TtsPriority.INTERACTIVE))
        threads = [background, first, second]
        background.start()
        try:
            self.assertTrue(engine.started.wait(timeout=1))
            first.start()
            self._wait_for_pending(service, 1)
            second.start()
            self._wait_for_pending(service, 2)
            with self.assertRaisesRegex(IndexTtsWorkerBusyError, "background synthesis was not admitted"):
                service.synthesize(
                    "background-rejected", log_prefix="test", pad_seconds=0,
                    edge_fallback_enabled=False, priority=TtsPriority.BACKGROUND,
                )
            self.assertEqual(service.health()["pending"], 2)
            self.assertEqual(engine.inputs, ["background-first"])
        finally:
            engine.release.set()
            for thread in threads:
                if thread.ident is not None:
                    thread.join(timeout=2)
        self.assertEqual(failures, [])
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertCountEqual(results, [b"background-first", b"interactive-first", b"interactive-second"])
        self.assertEqual(engine.inputs, ["background-first", "interactive-first", "interactive-second"])
        self.assertEqual(engine.max_active, 1)
        self.assertEqual(service.health()["pending"], 0)
        self.assertEqual(service.synthesize(
            "background-next", log_prefix="test", pad_seconds=0,
            edge_fallback_enabled=False, priority=TtsPriority.BACKGROUND,
        ), b"background-next")

    def test_background_does_not_wait_behind_active_interactive_work(self) -> None:
        engine = _RecordingEngine(delay_seconds=0)
        engine.block = True
        service = _service(engine, max_pending=3)
        foreground = threading.Thread(target=lambda: service.synthesize(
            "foreground", log_prefix="test", pad_seconds=0, edge_fallback_enabled=False,
        ))
        foreground.start()
        try:
            self.assertTrue(engine.started.wait(timeout=1))
            with self.assertRaises(IndexTtsWorkerBusyError):
                service.synthesize("background", log_prefix="test", pad_seconds=0,
                                   edge_fallback_enabled=False, priority=TtsPriority.BACKGROUND)
            self.assertEqual(service.health()["pending"], 0)
            self.assertEqual(engine.inputs, ["foreground"])
        finally:
            engine.release.set()
            foreground.join(timeout=2)
        self.assertFalse(foreground.is_alive())

    def test_serializes_1_5_and_20_simultaneous_requests(self) -> None:
        for request_count in (1, 5, 20):
            with self.subTest(request_count=request_count):
                engine = _RecordingEngine()
                service = _service(engine, max_pending=request_count)
                barrier = threading.Barrier(request_count)
                outputs: list[bytes | None] = []
                failures: list[BaseException] = []

                def synthesize(
                    index: int,
                    barrier: threading.Barrier = barrier,
                    outputs: list[bytes | None] = outputs,
                    service: IndexTtsWorkerService = service,
                    failures: list[BaseException] = failures,
                ) -> None:
                    try:
                        barrier.wait(timeout=2)
                        outputs.append(
                            service.synthesize(
                                f"text-{index}",
                                log_prefix="load_test",
                                pad_seconds=0,
                                edge_fallback_enabled=True,
                            )
                        )
                    except BaseException as exc:
                        failures.append(exc)

                threads = [
                    threading.Thread(target=synthesize, args=(index,))
                    for index in range(request_count)
                ]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=5)

                self.assertEqual(failures, [])
                self.assertEqual(len(outputs), request_count)
                self.assertTrue(all(outputs))
                self.assertEqual(engine.max_active, 1)
                self.assertTrue(all(not thread.is_alive() for thread in threads))

    def test_rejects_work_beyond_bounded_pending_capacity(self) -> None:
        engine = _RecordingEngine()
        engine.block = True
        service = _service(engine, max_pending=1)
        failures: list[BaseException] = []

        first = threading.Thread(
            target=lambda: service.synthesize(
                "first",
                log_prefix="test",
                pad_seconds=0,
                edge_fallback_enabled=True,
            )
        )
        first.start()
        self.assertTrue(engine.started.wait(timeout=1))

        def wait_second() -> None:
            try:
                service.synthesize(
                    "second",
                    log_prefix="test",
                    pad_seconds=0,
                    edge_fallback_enabled=True,
                )
            except BaseException as exc:
                failures.append(exc)

        second = threading.Thread(target=wait_second)
        second.start()
        self._wait_for_pending(service, 1)

        with self.assertRaisesRegex(IndexTtsWorkerBusyError, "queue is full"):
            service.synthesize(
                "third",
                log_prefix="test",
                pad_seconds=0,
                edge_fallback_enabled=True,
            )

        engine.release.set()
        first.join(timeout=2)
        second.join(timeout=2)
        self.assertEqual(failures, [])

    def test_load_and_synthesis_share_the_same_lane(self) -> None:
        engine = _RecordingEngine()
        service = _service(engine, max_pending=1)

        self.assertEqual(service.readiness()["model_state"], "not_loaded")
        self.assertTrue(service.load_model(edge_fallback_enabled=True))
        self.assertTrue(service.load_model(edge_fallback_enabled=True))
        self.assertEqual(service.readiness()["status"], "ready")
        self.assertEqual(
            service.synthesize(
                "audio",
                log_prefix="test",
                pad_seconds=0,
                edge_fallback_enabled=True,
            ),
            b"audio",
        )

    def test_synthesis_forwards_explicit_emotion_vector(self) -> None:
        engine = _RecordingEngine()
        service = _service(engine, max_pending=0)
        vector = (0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 1.0)

        self.assertEqual(
            service.synthesize(
                "sentence",
                log_prefix="test",
                pad_seconds=0,
                edge_fallback_enabled=True,
                emotion_vector=vector,
            ),
            b"sentence",
        )
        self.assertEqual(engine.emotion_vectors, [vector])

    def test_failed_model_load_updates_readiness(self) -> None:
        service = _service(_FailingLoadEngine(), max_pending=0)

        with self.assertRaisesRegex(RuntimeError, "load failed"):
            service.load_model(edge_fallback_enabled=True)

        self.assertEqual(service.readiness()["model_state"], "failed")
        self.assertEqual(service.health()["status"], "unhealthy")

    def test_unrecoverable_synthesis_failure_revokes_health_and_readiness(self) -> None:
        service = _service(_UnavailableAfterSynthesisEngine(), max_pending=0)
        self.assertTrue(service.load_model(edge_fallback_enabled=True))

        audio = service.synthesize(
            "fatal",
            log_prefix="test",
            pad_seconds=0,
            edge_fallback_enabled=True,
        )

        self.assertIsNone(audio)
        self.assertEqual(service.readiness()["model_state"], "failed")
        self.assertEqual(service.readiness()["status"], "not_ready")
        self.assertEqual(service.health()["status"], "unhealthy")

    def test_readiness_revalidates_an_already_loaded_engine(self) -> None:
        engine = _UnavailableAfterSynthesisEngine()
        service = _service(engine, max_pending=0)
        self.assertTrue(service.load_model(edge_fallback_enabled=True))
        engine.available = False

        readiness = service.readiness()

        self.assertEqual(readiness["status"], "not_ready")
        self.assertEqual(readiness["model_state"], "failed")
        self.assertEqual(service.health()["status"], "unhealthy")

    def test_readiness_probe_failure_revokes_health_without_escaping(self) -> None:
        service = _service(_FailingReadinessEngine(), max_pending=0)
        self.assertTrue(service.load_model(edge_fallback_enabled=True))

        readiness = service.readiness()

        self.assertEqual(readiness["status"], "not_ready")
        self.assertEqual(readiness["model_state"], "failed")
        self.assertEqual(service.health()["status"], "unhealthy")

    def test_rejects_invalid_lane_and_service_limits(self) -> None:
        with self.assertRaisesRegex(ValueError, "max_pending"):
            _BoundedExecutionLane(max_pending=-1)

        lane = _BoundedExecutionLane(max_pending=0)
        with self.assertRaisesRegex(ValueError, "timeout_seconds"):
            with lane.acquire(0):
                self.fail("invalid timeout must not acquire the lane")

        with self.assertRaisesRegex(ValueError, "queue_timeout_seconds"):
            IndexTtsWorkerService(
                engine=_RecordingEngine(),
                max_pending=0,
                queue_timeout_seconds=0,
                ffmpeg_path=None,
            )

    def test_waiting_request_times_out_and_leaves_queue_clean(self) -> None:
        engine = _RecordingEngine()
        engine.block = True
        service = IndexTtsWorkerService(
            engine=engine,
            max_pending=1,
            queue_timeout_seconds=0.01,
            ffmpeg_path=None,
        )
        first = threading.Thread(
            target=lambda: service.synthesize(
                "first",
                log_prefix="test",
                pad_seconds=0,
                edge_fallback_enabled=True,
            )
        )
        first.start()
        self.assertTrue(engine.started.wait(timeout=1))

        with self.assertRaisesRegex(IndexTtsWorkerBusyError, "wait timed out"):
            service.synthesize(
                "second",
                log_prefix="test",
                pad_seconds=0,
                edge_fallback_enabled=True,
            )
        self.assertEqual(service.health()["pending"], 0)

        engine.release.set()
        first.join(timeout=2)
        self.assertFalse(first.is_alive())

    def test_empty_synthesis_output_is_unavailable(self) -> None:
        service = _service(_RecordingEngine(), max_pending=0)

        self.assertIsNone(
            service.synthesize(
                "",
                log_prefix="test",
                pad_seconds=0,
                edge_fallback_enabled=True,
            )
        )

    @staticmethod
    def _wait_for_pending(
        service: IndexTtsWorkerService,
        expected: int,
    ) -> None:
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            if service.health()["pending"] == expected:
                return
            time.sleep(0.005)
        raise AssertionError("worker did not reach expected pending count")


def _service(
    engine: _RecordingEngine,
    *,
    max_pending: int,
) -> IndexTtsWorkerService:
    return IndexTtsWorkerService(
        engine=engine,
        max_pending=max_pending,
        queue_timeout_seconds=1,
        ffmpeg_path="ffmpeg",
    )


if __name__ == "__main__":
    unittest.main()
