"""Tests for root web feature-router composition."""

from __future__ import annotations

from collections import Counter
import unittest

from anki_builder_app.interfaces.web import routes
from tests.helpers.web_routes import _composed_routes


class RootRouteTests(unittest.TestCase):
    def test_root_module_contains_composition_only(self) -> None:
        endpoint_names = {
            "status_page",
            "sync_now",
            "browse_page",
            "edit_note_page",
            "translate_page",
            "addcards_page",
        }

        self.assertEqual(endpoint_names.intersection(vars(routes)), set())

    def test_composed_routes_have_unique_method_and_path_pairs(self) -> None:
        pairs = [
            (method, route.path)
            for route in _composed_routes(routes.router)
            for method in sorted(getattr(route, "methods", set()) or set())
        ]
        duplicates = [
            pair
            for pair, count in Counter(pairs).items()
            if count > 1
        ]

        self.assertEqual(duplicates, [])
        self.assertIn(("GET", "/status"), pairs)
        self.assertIn(("POST", "/sync"), pairs)


if __name__ == "__main__":
    unittest.main()
