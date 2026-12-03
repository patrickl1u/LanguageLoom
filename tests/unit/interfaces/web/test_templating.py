"""Tests for shared web template and operational layout contracts."""

from __future__ import annotations

from pathlib import Path
import re
import unittest

from anki_builder_app.interfaces.web.templating import templates


WEB_ROOT = Path(__file__).parents[4] / "anki_builder_app" / "interfaces" / "web"
ONBOARDING_ROOT = (
    Path(__file__).parents[4] / "anki_builder_app" / "interfaces" / "onboarding"
)


class WebTemplatingTests(unittest.TestCase):
    def test_every_template_parses(self) -> None:
        template_names = sorted(
            path.name for path in (WEB_ROOT / "templates").glob("*.html")
        )

        for template_name in template_names:
            with self.subTest(template=template_name):
                templates.env.get_template(template_name)

    def test_base_exposes_grouped_navigation_and_persistent_context(self) -> None:
        base = _template_source("base.html")

        for group in ("Study", "Operations", "Admin"):
            self.assertIn(f'<span class="nav-group-label">{group}</span>', base)
        self.assertIn('aria-label="Active context"', base)
        self.assertIn("active_profile.language_pack_id", base)
        self.assertIn("active_profile.deck_name", base)
        self.assertIn("active_profile.model_name", base)
        self.assertIn('class="message" role="status"', base)
        self.assertIn('class="error" role="alert"', base)

    def test_operational_tables_have_named_keyboard_scroll_regions(self) -> None:
        for template_name in (
            "admin_users.html",
            "browse.html",
            "profiles.html",
            "registration.html",
            "sync_queue.html",
        ):
            source = _template_source(template_name)
            tables = len(re.findall(r"<table\b", source))
            scroll_regions = len(
                re.findall(
                    r'<div class="table-scroll" role="region" '
                    r'aria-label="[^"]+" tabindex="0">\s*<table\b',
                    source,
                )
            )

            with self.subTest(template=template_name):
                self.assertGreater(tables, 0)
                self.assertEqual(scroll_regions, tables)

    def test_stylesheet_defines_responsive_and_accessible_layout_states(self) -> None:
        stylesheet = (WEB_ROOT / "static" / "style.css").read_text(encoding="utf-8")

        self.assertIn(":focus-visible", stylesheet)
        self.assertIn(":user-invalid", stylesheet)
        self.assertIn("button:disabled", stylesheet)
        self.assertIn(".table-scroll table", stylesheet)
        self.assertIn(".table-scroll .target-table", stylesheet)
        self.assertIn("@media (max-width: 760px)", stylesheet)
        self.assertIn("@media (max-width: 960px)", stylesheet)
        self.assertIn(".context-bar dl", stylesheet)
        self.assertIn(".nav-group", stylesheet)

    def test_registration_surfaces_share_the_vnc_keyboard_status_contract(self) -> None:
        template_paths = (
            WEB_ROOT / "templates" / "registration.html",
            ONBOARDING_ROOT / "templates" / "setup.html",
        )

        for template_path in template_paths:
            with self.subTest(template=template_path.name):
                source = template_path.read_text(encoding="utf-8")
                self.assertIn('id="registration-vnc-screen"', source)
                self.assertIn('data-vnc-timeout-seconds="{{ vnc_session_timeout_seconds }}"', source)
                self.assertIn("<span data-vnc-status>Connecting...</span>", source)

        controller = (WEB_ROOT / "static" / "anki_registration_vnc.js").read_text(
            encoding="utf-8"
        )
        self.assertIn("screen.dataset.vncTimeoutSeconds", controller)
        self.assertIn("Registration session timed out. Reloading...", controller)
        self.assertIn("window.location.reload()", controller)

        stylesheet = (WEB_ROOT / "static" / "style.css").read_text(encoding="utf-8")
        self.assertIn(".vnc-keyboard-panel[hidden]", stylesheet)
        self.assertIn(".vnc-keyboard-keys", stylesheet)

    def test_registration_admin_exposes_quarantine_recovery(self) -> None:
        source = _template_source("registration.html")

        self.assertIn("instance.lifecycle_status", source)
        self.assertIn("instance.cleanup_error", source)
        self.assertIn(
            'action="/admin/anki-registration/instances/{{ instance.id }}/recover"',
            source,
        )
        self.assertIn('{% include "_csrf_input.html" %}', source)
        self.assertIn("Retry cleanup", source)


def _template_source(template_name: str) -> str:
    return (WEB_ROOT / "templates" / template_name).read_text(encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
