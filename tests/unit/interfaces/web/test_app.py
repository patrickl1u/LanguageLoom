"""Unit tests for FastAPI application composition and lifecycle ownership."""

from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from anki_builder_app.audio_refresh.worker import AudioRefreshWorker
from anki_builder_app.user_sync.worker import AnkiUserSyncWorkerService
from anki_builder_app.concurrency.config import BlockingWorkConfig
from anki_builder_app.interfaces.web import app as web_app
from anki_builder_app.interfaces.web.config import WebConfig
from anki_builder_app.administration.operator_sessions import OperatorSessionRepository


class WebAppFactoryTests(unittest.IsolatedAsyncioTestCase):
    """Keep application assembly checks below the HTTP integration boundary."""

    async def test_factory_wires_routes_static_assets_and_owned_lifespan(self) -> None:
        app_config = object()
        web_config = WebConfig(
            host="127.0.0.1",
            port=8000,
            session_cookie_name="session",
            profile_cookie_name="profile",
            cookie_secure=False,
            session_cookie_max_age_seconds=3_600,
            default_profile_language_pack_id="chinese",
            sync_queue_enabled=True,
            sync_queue_poll_interval_seconds=7,
            sync_queue_max_concurrent_runtimes=2,
        )
        worker = Mock(spec=AnkiUserSyncWorkerService)
        audio_worker = Mock(spec=AudioRefreshWorker)
        sessions = Mock(spec=OperatorSessionRepository)
        container = _Container(
            {
                WebConfig: web_config,
                BlockingWorkConfig: BlockingWorkConfig(
                    max_workers=2,
                    max_pending=4,
                ),
                AnkiUserSyncWorkerService: worker,
                AudioRefreshWorker: audio_worker,
                OperatorSessionRepository: sessions,
            }
        )
        runner = Mock()
        runner.stop = unittest.mock.AsyncMock()
        audio_runner = Mock()
        audio_runner.stop = unittest.mock.AsyncMock()
        stopped: list[str] = []

        async def stop_audio() -> None:
            self.assertFalse(container.closed)
            stopped.append("audio")

        audio_runner.stop.side_effect = stop_audio

        async def stop_runner() -> None:
            self.assertFalse(container.closed)
            self.assertEqual(stopped, ["audio"])
            stopped.append("sync")

        runner.stop.side_effect = stop_runner

        with (
            patch.object(web_app, "load_app_config", return_value=app_config),
            patch.object(web_app, "create_app_container", return_value=container) as create_container,
            patch.object(web_app, "setup_fastapi_container") as setup_container,
            patch.object(
                web_app,
                "AnkiUserSyncQueueBackgroundRunner",
                return_value=runner,
            ) as runner_type,
            patch.object(web_app, "AudioRefreshBackgroundRunner", return_value=audio_runner) as audio_runner_type,
        ):
            app = web_app.create_app()

            create_container.assert_called_once_with(app_config)
            setup_container.assert_called_once_with(container, app)
            runner_type.assert_called_once_with(
                worker=worker,
                enabled=True,
                poll_interval_seconds=7,
                max_concurrent_runtimes=2,
            )
            audio_runner_type.assert_called_once_with(audio_worker, enabled=True)
            self.assertEqual(app.title, "Anki Builder Web")
            self.assertIsNone(app.docs_url)
            route_paths = {getattr(route, "path", None) for route in app.routes}
            self.assertIn("/static", route_paths)
            self.assertGreater(len(app.routes), 2)

            async with app.router.lifespan_context(app):
                runner.start.assert_called_once_with()
                audio_runner.start.assert_called_once_with()
                audio_runner.stop.assert_not_awaited()
                runner.stop.assert_not_awaited()
                self.assertFalse(container.closed)

            audio_runner.stop.assert_awaited_once_with()
            runner.stop.assert_awaited_once_with()
            self.assertEqual(stopped, ["audio", "sync"])
            self.assertTrue(container.closed)


class _Container:
    def __init__(self, services: dict[type[object], object]) -> None:
        self.services = services
        self.closed = False

    def get(self, dependency: type[object]) -> object:
        return self.services[dependency]

    def close(self) -> None:
        self.closed = True


if __name__ == "__main__":
    unittest.main()
