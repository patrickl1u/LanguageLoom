"""Explicit profile read values retain account and Discord-owner boundaries."""

from dataclasses import replace
import unittest

from anki_builder_app.study_profiles.projection import (
    MissingStudyProfileOwnerIdentityError,
    profile_from_target_values,
    profiles_from_inventory,
)
from anki_builder_app.study_targets.models import StudyTarget
from anki_builder_app.users import AnkiAccount, ExternalIdentity


class StudyProfileProjectionTests(unittest.TestCase):
    def setUp(self):
        self.target = StudyTarget(
            "owned", 1, "account", "Owned", "en", "zh", "chinese", "chinese-vocab",
            "Deck", "Lookup", "Model", True, True, None, None, "", "",
        )
        self.account = AnkiAccount("account", 1, "Account", "primary", "Profile",
                                   "registered", "idle", "", "", "{}", "", "")
        self.identity = ExternalIdentity(1, "discord", "123", "")

    def test_explicit_values_reject_foreign_account_or_identity(self):
        for account, identity in (
            (replace(self.account, app_user_id=2), self.identity),
            (replace(self.account, account_id="foreign"), self.identity),
            (self.account, replace(self.identity, app_user_id=2)),
            (self.account, replace(self.identity, provider="other")),
        ):
            with self.subTest(account=account.account_id, identity=identity), self.assertRaises(PermissionError):
                profile_from_target_values(self.target, account=account, identity=identity)
        with self.assertRaisesRegex(RuntimeError, "Anki account not found"):
            profile_from_target_values(self.target, account=None, identity=self.identity)
        with self.assertRaises(MissingStudyProfileOwnerIdentityError):
            profile_from_target_values(self.target, account=self.account, identity=None)

    def test_inventory_preserves_order_fields_and_skips_only_missing_owners(self):
        shared = replace(self.target, target_id="shared", app_user_id=None, anki_account_id="system")
        orphan = replace(self.target, target_id="orphan", app_user_id=2, anki_account_id="other")
        accounts = [self.account, replace(self.account, account_id="system", app_user_id=None),
                    replace(self.account, account_id="other", app_user_id=2)]
        profiles = profiles_from_inventory([shared, orphan, self.target], accounts, [self.identity])
        self.assertEqual([p.profile_id for p in profiles], ["shared", "owned"])
        self.assertEqual([p.owner_user_id for p in profiles], [None, 123])
        owned = profiles[-1]
        self.assertEqual((owned.deck_name, owned.lookup_deck_name, owned.model_name), ("Deck", "Lookup", "Model"))
        self.assertTrue(owned.is_default)
        with self.assertRaisesRegex(RuntimeError, "Anki account not found"):
            profiles_from_inventory([self.target], [], [self.identity])
