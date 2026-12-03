"""Identity continuity must not depend on refreshable login keys."""

import unittest

from anki_builder_app.users.ankiweb_identity import same_ankiweb_account


class AnkiWebIdentityTests(unittest.TestCase):
    def test_refresh_and_server_routing_preserve_identity(self):
        self.assertTrue(
            same_ankiweb_account(
                {"syncUser": " Person@example.test ", "syncKey": "old", "hostNum": 1},
                {"syncUser": "person@example.test", "syncKey": "new", "hostNum": 28},
            )
        )

    def test_account_or_server_change_never_reuses_a_collection(self):
        old = {"syncUser": "a@example.test", "syncKey": "old"}
        for new in (
            {"syncUser": "b@example.test", "syncKey": "old"},
            {**old, "customSyncUrl": "https://private.example.test"},
            {"syncKey": "new"},
            {},
        ):
            with self.subTest(new=new):
                self.assertFalse(same_ankiweb_account(old, new))

    def test_legacy_state_requires_the_exact_existing_key(self):
        self.assertTrue(same_ankiweb_account({"syncKey": "key"}, {"syncKey": "key"}))
        self.assertFalse(same_ankiweb_account({}, {}))
