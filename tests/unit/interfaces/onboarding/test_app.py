"""Tests for the separate Tailnet onboarding application."""

from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import httpx

from anki_builder_app.interfaces.onboarding import app as onboarding_app


class OnboardingAppTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_errors_keep_capabilities_private_and_health_is_cookie_free(self) -> None:
        with (
            patch.object(onboarding_app, "load_app_config", return_value=SimpleNamespace()),
            patch.object(onboarding_app, "create_app_container", return_value=Mock()),
            patch.object(onboarding_app, "setup_fastapi_container"),
        ):
            app = onboarding_app.create_app()

        @app.get("/synthetic-failure")
        async def fail():
            raise RuntimeError("never return this private value")

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app, raise_app_exceptions=False),
                                    base_url="https://setup.example") as client:
            for path, code in (("/synthetic-failure", 500), ("/admin/users", 404),
                               ("/claim/" + "x" * 513, 400)):
                response = await client.get(path)
                self.assertEqual(response.status_code, code)
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertEqual(response.headers["referrer-policy"], "strict-origin")
                self.assertEqual(response.headers["x-frame-options"], "DENY")
                self.assertIn("form-action 'self'", response.headers["content-security-policy"])
                self.assertNotIn("private value", response.text)
            health = await client.get("/health")
            self.assertEqual(health.json(), {"status": "ok"})
            self.assertNotIn("set-cookie", health.headers)

    async def test_factory_owns_routes_container_and_shutdown(self) -> None:
        config = SimpleNamespace()
        container = Mock()
        with (
            patch.object(
                onboarding_app,
                "load_app_config",
                return_value=config,
            ),
            patch.object(
                onboarding_app,
                "create_app_container",
                return_value=container,
            ) as create_container,
            patch.object(onboarding_app, "setup_fastapi_container") as setup,
        ):
            app = onboarding_app.create_app()
            async with app.router.lifespan_context(app):
                pass

        paths = {route.path for route in onboarding_app.router.routes}
        app_paths = {
            path
            for route in app.routes
            if (path := getattr(route, "path", ""))
        }
        self.assertIn("/health", paths)
        self.assertIn("/setup", paths)
        self.assertIn("/static", app_paths)
        self.assertNotIn("/docs", paths)
        self.assertNotIn("/admin/users", paths)
        create_container.assert_called_once_with(config)
        setup.assert_called_once_with(container, app)
        container.close.assert_called_once_with()

    def test_main_uses_onboarding_bind_address(self) -> None:
        config = SimpleNamespace(
            onboarding=SimpleNamespace(host="127.0.0.2", port=9100)
        )
        app = object()
        with (
            patch.object(
                onboarding_app,
                "load_app_config",
                return_value=config,
            ),
            patch.object(onboarding_app, "create_app", return_value=app),
            patch("uvicorn.run") as run,
        ):
            onboarding_app.main()

        run.assert_called_once_with(
            app,
            host="127.0.0.2",
            port=9100,
            access_log=False,
            log_config=None,
            ws="websockets",
            ws_max_size=1024 * 1024,
            ws_max_queue=4,
        )


if __name__ == "__main__":
    unittest.main()
