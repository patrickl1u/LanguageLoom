"""Tests for trusted-administration router composition."""

from __future__ import annotations

import unittest

from anki_builder_app.interfaces.web.admin.routes import router


class AdministrationRouterTests(unittest.TestCase):
    def test_router_composes_every_owned_admin_surface(self) -> None:
        paths = {
            route.path
            for included in router.routes
            for route in included.original_router.routes
        }

        self.assertTrue(
            {
                "/admin",
                "/admin/users",
                "/admin/acting-user",
                "/admin/onboarding/{app_user_id}/approve",
                "/admin/onboarding/admission/{action}",
                "/admin/users/{user_id}/settings/export",
                "/admin/users/{user_id}/sync",
                "/admin/users/{user_id}/targets/{target_id}/delete",
                "/admin/users/{user_id}/discord-id",
                "/admin/audio-refresh",
                "/admin/audio-refresh/{job_id}",
            }.issubset(paths)
        )


if __name__ == "__main__":
    unittest.main()
