"""HTTP admission and review contracts against a tiny real collection."""

import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


@unittest.skipUnless(importlib.util.find_spec("anki"), "install the local UI requirements.lock")
class LocalAppTests(unittest.TestCase):
    def test_token_required_and_rating_requires_reveal(self) -> None:
        from fastapi.testclient import TestClient

        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection

        with TemporaryDirectory() as directory:
            with TestClient(create_app(LocalCollection(Path(directory)))) as client:
                self.assertEqual(200, client.get("/").status_code)
                self.assertEqual(200, client.get("/theme.css").status_code)
                self.assertEqual(403, client.post("/api/decks", json={"name": "Denied"}).status_code)
                token = client.get("/api/session").json()["token"]
                headers = {"X-Local-Token": token}
                decks = client.get("/api/decks").json()
                deck = next(d for d in decks if d["name"] == "Local sample")
                card = client.get(f'/api/review/{deck["id"]}').json()
                body = {"token": card["token"], "rating": 3}
                self.assertEqual(409, client.post("/api/answer", json=body, headers=headers).status_code)
                self.assertEqual(200, client.post("/api/reveal", json=body, headers=headers).status_code)
                self.assertEqual(200, client.post("/api/answer", json=body, headers=headers).status_code)
                self.assertEqual(409, client.post("/api/answer", json=body, headers=headers).status_code)
                self.assertEqual(422, client.post("/api/answer", json={**body, "rating": 5}, headers=headers).status_code)
                self.assertEqual(400, client.get("/api/session", headers={"Host": "other.example"}).status_code)
