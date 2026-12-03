"""Connected decks verify their Discord audience and use only the owner's collection."""

from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from anki_builder_app.anki_runtime import AnkiOperationAccessMode, AnkiProfileLoadMode
from anki_builder_app.interfaces.web import activity_deck_routes
from anki_builder_app.users import AnkiAccount, AppUser


class ActivityDeckRoutesTests(unittest.TestCase):
    def test_discord_audience_and_account_scope_fence_deck_access(self):
        accounts = {
            1: AnkiAccount("a", 1, "First", "primary", "first", "registered", "ok", "", "",
                           '{"syncKey":"fixture"}', "", ""),
            2: AnkiAccount("b", 2, "Second", "primary", "second", "registered", "ok", "", "",
                           '{"syncKey":"fixture"}', "", ""),
        }
        users = {"1234567": AppUser(1, "First", "active", "", ""), "2345678": AppUser(2, "Second", "active", "", "")}
        operations = []
        queued = []
        reviews = []

        class Decks:
            def __init__(self, owner):
                self.owner = owner

            def invoke(self, action, params=None):
                if action == "deckNamesAndIds":
                    return {"Imported deck": 9} if self.owner == 1 else {"Other deck": 8}
                if action == "ankiBuilderStudyDeck":
                    reviews.append((self.owner, dict(params)))
                    if self.owner != 1 or params.get("token") != "shown":
                        return {"state": "changed"}
                    if params.get("checkRating"):
                        return {"state": "ready", "can_rate": True}
                    assert queued == [1]
                    return {"state": "ready", "saved": True}
                assert self.owner == 1 and action == "cardsInfo" and params == {"cards": [50]}
                return [
                    {
                        "cardId": 50,
                        "deckName": "Imported deck",
                        "question": "<STYLE>" + ".card { color: red; }" * 100 + "</STYLE><div><b>hello</b> &amp; hi</div>",
                        "answer": (
                            '<style>.card{}</style><div>hello &amp; hi</div><hr id="answer">'
                            '<div class="kana">よみ</div><div class="audio-row"><div>Word</div>Sentence</div>'
                            '<div class="section"><b>Definition</b><br><div>bonjour<br>salut &lt;3</div></div>'
                            '<script>discard()</script><div class="section example-translation">'
                            '<b>Example translation</b><br>Good morning.</div>'
                        ),
                    },
                    {"cardId": 60, "deckName": "Other deck", "question": "private", "answer": "private"},
                ]

            def find_cards(self, query):
                assert self.owner == 1 and query == "did:9"
                return [50]

        @contextmanager
        def open_session(operation):
            operations.append(operation)
            yield Decks(operation.app_user_id)

        dependencies = SimpleNamespace(
            profiles=SimpleNamespace(profiles_for_app_user=lambda _: []),
            sync_queue=SimpleNamespace(enqueue=lambda **kwargs: queued.append(kwargs["app_user_id"])),
            identities=SimpleNamespace(user_for_identity=lambda provider, subject: users.get(subject)),
            accounts=SimpleNamespace(account_for_user=accounts.get),
            anki_gateway_client_factory=SimpleNamespace(open_session=open_session),
        )

        def discord(request):
            token = request.headers["authorization"]
            subject = "2345678" if token == "Bearer second-user" else "1234567"
            audience = "3333333" if token == "Bearer other-app" else "1111111"
            return httpx.Response(200, json={"application": {"id": audience},
                                            "scopes": ["identify"], "user": {"id": subject}})

        with httpx.Client(transport=httpx.MockTransport(discord)) as verifier:
            app = FastAPI()
            app.include_router(activity_deck_routes.connected_decks_router(
                lambda auth: activity_deck_routes.discord_activity_owner(verifier, "1111111", auth)
            ))
            path = activity_deck_routes.ACTIVITY_DECKS_PATH
            first = {"Authorization": "Bearer first-user"}
            second = {"Authorization": "Bearer second-user"}
            with TestClient(app) as client, patch.object(activity_deck_routes, "web_dependencies", return_value=dependencies):
                self.assertEqual(401, client.get(path).status_code)
                self.assertEqual(403, client.get(path, headers={"Authorization": "Bearer other-app"}).status_code)
                self.assertEqual({"state": "ready"}, client.get(path, headers=first, params={"access_only": "true"}).json())
                self.assertEqual([], operations)
                decks = client.get(path, headers=first, params={"user_id": "2345678"})
                self.assertEqual([{"id": "9", "name": "Imported deck"}], decks.json()["decks"])
                self.assertEqual("no-store", decks.headers["cache-control"])
                self.assertEqual(404, client.get(path + "/9", headers=second).status_code)
                cards = client.get(path + "/9", headers=first)
                [card] = cards.json()["cards"]
                self.assertEqual("hello & hi", card["front"])
                self.assertIn("bonjour\nsalut <3", card["back"])
                self.assertEqual([
                    {"kind": "reading", "text": "よみ"},
                    {"kind": "section", "label": "Definition", "text": "bonjour\nsalut <3"},
                    {"kind": "section", "label": "Example translation", "text": "Good morning."},
                ], card["back_sections"])
                study = path + "/9/study"
                body = {"token": "shown", "rating": 3}
                self.assertEqual(401, client.post(study, json=body).status_code)
                self.assertEqual(409, client.post(study, headers=second, json=body).status_code)
                self.assertEqual([], queued)
                self.assertTrue(client.post(study, headers=first, json=body).json()["saved"])
                self.assertEqual([(2, "b"), (1, "a"), (1, "a")],
                                 [(owner, params["account"]) for owner, params in reviews])
                accounts[1] = replace(accounts[1], registration_status="pending")
                self.assertEqual({"state": "setup_required"}, client.get(path, headers=first).json())

                self.assertEqual({"state": "setup_required"}, client.post(study, headers=first, json=body).json())
        self.assertEqual(["a", "b", "a", "b", "a"], [op.account_id for op in operations])
        for operation in operations[3:]:
            self.assertIs(AnkiOperationAccessMode.NORMAL, operation.access_mode)
            self.assertIs(AnkiProfileLoadMode.EXISTING_ONLY, operation.profile_load_mode)
        for operation in operations[:3]:
            self.assertIs(AnkiOperationAccessMode.READ_ONLY, operation.access_mode)
            self.assertIs(AnkiProfileLoadMode.EXISTING_ONLY, operation.profile_load_mode)
