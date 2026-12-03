"""Signed proxy admission and OAuth boundaries against native Anki storage."""

import asyncio
import base64
from dataclasses import replace
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest


@unittest.skipUnless(importlib.util.find_spec("anki") and importlib.util.find_spec("nacl"),
                     "install the local UI requirements.lock")
class ActivityTests(unittest.TestCase):
    def setUp(self):
        from nacl.signing import SigningKey
        from anki_builder_app.interfaces.local_ui.activity import ActivityConfig
        self.key = SigningKey.generate()
        self.config = ActivityConfig("12345678", "https://demo.example", self.key.verify_key.encode().hex())

    def signed(self, *, expired=False, encoding="base64"):
        now = int(time.time())
        payload = json.dumps({"created_at": now - 20, "expires_at": now - 1 if expired else now + 300}).encode()
        signature = self.key.sign(payload).signature
        return {"x-discord-proxy-payload": base64.b64encode(payload).decode(),
                "x-signature-timestamp": str(now - 20),
                "x-signature-ed25519": signature.hex() if encoding == "hex" else base64.b64encode(signature).decode()}

    def test_proxy_rejects_unsigned_forged_expired_and_malformed_context(self):
        from anki_builder_app.interfaces.local_ui.activity import ProxyVerifier
        verifier = ProxyVerifier(self.config.public_key)
        self.assertTrue(verifier.verify(self.signed()))
        self.assertTrue(verifier.verify(self.signed(encoding="hex")))
        for headers in ({}, self.signed(expired=True),
                        {**self.signed(), "x-signature-timestamp": "1"},
                        {**self.signed(), "x-discord-proxy-payload": "!!!"},
                        {**self.signed(), "x-signature-ed25519": "00" * 64}):
            self.assertFalse(verifier.verify(headers))

    def test_http_aliases_and_read_only_gate_preserve_collection(self):
        from fastapi.testclient import TestClient
        from anki_builder_app.interfaces.local_ui.activity import ActivityService
        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        with TemporaryDirectory() as directory:
            activity = ActivityService(self.config, None)
            with TestClient(create_app(LocalCollection(Path(directory)), activity=activity)) as client:
                self.assertEqual(401, client.get("/").status_code)
                self.assertEqual(200, client.get("/static/app.js").status_code)
                headers = self.signed()
                import re
                entry = client.get("/", headers=headers).text
                versioned_app = re.search(r'src="(/static/[^/]+/app.js)"', entry)[1]
                prefix = versioned_app.removesuffix("app.js")
                for asset in ("app.js", "host.js", "activity-layout.js", "local.css", "theme.css", "vendor/discord-sdk.js"):
                    self.assertEqual(200, client.get(prefix + asset).status_code, asset)
                self.assertIn(versioned_app, client.get("/", headers=headers).text)
                self.assertEqual(404, client.get("/static/obsolete/host.js").status_code)
                for prefix in ("", "/app/ui", "/.proxy", "/.proxy/app/ui"):
                    response = client.get(prefix + "/", headers=headers)
                    self.assertEqual(200, response.status_code)
                    self.assertIn("https://discord.com", response.headers["content-security-policy"])
                    self.assertEqual(200, client.get(prefix + "/static/host.js", headers=headers).status_code)
                    self.assertEqual(200, client.get(prefix + "/api/decks", headers=headers).status_code)
                self.assertNotIn("token", client.get("/api/session", headers=headers).json())
                self.assertEqual(30, len(client.get("/api/pathway", headers=headers).json()["modules"]))
                before = client.get("/api/decks", headers=headers).json()
                for path in ("decks", "answer", "reveal", "notes", "demo", "delete", "move", "suspend", "undo", "cards/1/edit", "language-sets", "language-sets/missing/languages", "language-sets/missing/comprehension", "pathway/greetings/prepare", "pathway/greetings.courtesy/study"):
                    self.assertEqual(403, client.post("/api/" + path, headers=headers, json={}).status_code)
                self.assertEqual(before, client.get("/api/decks", headers=headers).json())

    def test_multilingual_preview_is_read_only_and_does_not_record_reviews(self):
        from fastapi.testclient import TestClient
        from anki_builder_app.interfaces.local_ui.activity import ActivityService
        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        with TemporaryDirectory() as directory:
            collection = LocalCollection(Path(directory))
            collection.open()
            group_id = collection.create_language_set("Activity languages", "everyday", ["es", "en", "zh", "ja"])["id"]
            collection.close()
            with TestClient(create_app(collection, activity=ActivityService(self.config, None))) as client:
                headers = self.signed()
                before = client.get("/api/language-sets", headers=headers).json()
                group = before["sets"][0]
                self.assertEqual((6, 24), (group["notes"], group["cards"]))
                for translation in group["entries"][0]["translations"]:
                    preview = client.get("/api/cards/" + translation["card_id"], headers=headers)
                    self.assertEqual(200, preview.status_code)
                    self.assertIn(translation["text"], preview.json()["front_html"])
                self.assertEqual(403, client.post("/api/language-sets", headers=headers, json={
                    "name": "Denied", "sample": "travel", "languages": ["es", "en"]}).status_code)
                self.assertEqual(403, client.post(f"/api/language-sets/{group_id}/languages", headers=headers,
                                                 json={"language": "fr"}).status_code)
                self.assertEqual(403, client.post(f"/api/language-sets/{group_id}/comprehension", headers=headers,
                                                 json={}).status_code)
                self.assertEqual(before, client.get("/api/language-sets", headers=headers).json())
                self.assertEqual(0, client.get("/api/progress", headers=headers).json()["reviews"])

    def test_verified_launch_cookie_admits_unsigned_requests_until_expiry(self):
        from fastapi.testclient import TestClient
        from anki_builder_app.interfaces.local_ui.activity import ActivityService
        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        activity = ActivityService(self.config, None)
        with TemporaryDirectory() as directory:
            app = create_app(LocalCollection(Path(directory)), activity=activity,
                             allowed_hosts=("12345678.discordsays.com",))
            with TestClient(app, base_url=self.config.proxy_origin) as client:
                response = client.get("/", headers=self.signed())
                cookie = response.headers["set-cookie"]
                for flag in ("HttpOnly", "Secure", "SameSite=None", "Partitioned", "Domain=12345678.discordsays.com"):
                    self.assertIn(flag, cookie)
                self.assertEqual(200, client.get("/api/decks").status_code)
                self.assertEqual(401, client.get("/api/decks", headers=self.signed(expired=True)).status_code)
                self.assertEqual(403, client.post("/api/demo", json={}).status_code)
                import re
                token = re.search(r'<meta name="activity-launch" content="([^"]+)">', response.text)[1]
                client.cookies.clear()
                self.assertEqual(401, client.get("/api/decks").status_code)
                self.assertEqual(200, client.get("/api/decks", headers={"x-activity-launch": token}).status_code)
                activity.proxy_sessions = {key: 0 for key in activity.proxy_sessions}
                self.assertEqual(401, client.get("/api/decks").status_code)
                self.assertEqual(401, client.get("/api/decks", headers={"x-activity-launch": token}).status_code)

    def test_oauth_exchange_identity_session_origin_and_single_use_challenge(self):
        import httpx
        from fastapi.testclient import TestClient
        from anki_builder_app.interfaces.local_ui.activity import ActivityConfig, ActivityService, DiscordOAuthClient
        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        calls = []
        def discord(request):
            calls.append(request.url.path)
            if request.url.path.endswith("/token"):
                return httpx.Response(200, json={"access_token": "external-token", "token_type": "Bearer", "scope": "identify", "expires_in": 900})
            self.assertEqual("Bearer external-token", request.headers["authorization"])
            return httpx.Response(200, json={"id": "87654321", "username": "Demo student"})
        config = ActivityConfig(self.config.client_id, self.config.public_origin, self.config.public_key, "test-secret")
        oauth = DiscordOAuthClient(config, httpx.AsyncClient(transport=httpx.MockTransport(discord)))
        activity = ActivityService(config, oauth)
        with TemporaryDirectory() as directory:
            with TestClient(create_app(LocalCollection(Path(directory)), activity=activity)) as client:
                headers = self.signed()
                self.assertEqual(401, client.get("/api/decks", headers=headers).status_code)
                nonce = client.get("/api/activity/challenge", headers=headers).json()["challenge"]
                body = {"challenge": nonce, "state": nonce, "code": "demo-code"}
                self.assertEqual(403, client.post("/api/activity/token", headers=headers, json=body).status_code)
                headers["origin"] = config.proxy_origin
                response = client.post("/api/activity/token", headers=headers, json=body)
                self.assertEqual(200, response.status_code)
                session = response.json()
                self.assertEqual("87654321", session["user"]["id"])
                self.assertNotIn("test-secret", response.text)
                self.assertEqual(409, client.post("/api/activity/token", headers=headers, json=body).status_code)
                self.assertEqual(2, len(calls))
                headers["authorization"] = "Bearer " + session["session_token"]
                self.assertEqual(200, client.get("/api/decks", headers=headers).status_code)
                self.assertEqual(403, client.post("/api/answer", headers=headers, json={}).status_code)
                token = session["session_token"]
                activity.sessions[token] = replace(activity.sessions[token], expires=0)
                self.assertEqual(401, client.get("/api/decks", headers=headers).status_code)

    def test_personal_activity_reviews_persist_without_cross_account_access(self):
        import hashlib
        import httpx
        from anki_builder_app.interfaces.local_ui.connected_decks import ConnectedDecksClient

        from fastapi.testclient import TestClient
        from anki_builder_app.interfaces.local_ui.activity import ActivityConfig, ActivityService
        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import ActivityCollections, LocalCollection

        class TestOAuth:
            async def exchange(self, code):
                return {"access_token": code, "expires_in": 300, "user": {"id": code, "name": code}}

            async def close(self):
                pass

        config = ActivityConfig(self.config.client_id, self.config.public_origin,
                                self.config.public_key, "test-secret")
        signed = {**self.signed(), "Origin": config.proxy_origin}

        unlinked = {"preview-only"}

        def linked_account(request):
            self.assertEqual("true", request.url.params["access_only"])
            if request.headers["authorization"] == "Bearer service-down":
                return httpx.Response(503)
            state = "setup_required" if request.headers["authorization"][7:] in unlinked else "ready"
            return httpx.Response(200, json={"state": state})

        def sign_in(client, account):
            nonce = client.get("/api/activity/challenge", headers=signed).json()["challenge"]
            result = client.post("/api/activity/token", headers=signed,
                                 json={"challenge": nonce, "state": nonce, "code": account}).json()
            self.assertEqual(account in unlinked or account == "service-down", result["read_only"])
            return {**signed, "Authorization": "Bearer " + result["session_token"]}

        with TemporaryDirectory() as directory:
            root = Path(directory)

            def app():
                return create_app(LocalCollection(root / "demo"), activity=ActivityService(config, TestOAuth()),
                                  activity_collections=ActivityCollections(root / "accounts"),
                                  connected_decks=ConnectedDecksClient("https://accounts.example",
                                      httpx.AsyncClient(transport=httpx.MockTransport(linked_account))))

            with TestClient(app()) as client:
                lesson = "/api/pathway/greetings.courtesy"
                request = {"language": "wuu", "cumulative": False}
                self.assertFalse(client.get("/api/activity/config", headers=signed).json()["read_only"])
                self.assertEqual(401, client.post(lesson + "/prepare", headers=signed, json=request).status_code)
                self.assertEqual(401, client.get("/api/workspace", headers=signed).status_code)
                first = sign_in(client, "learner-one")
                second = sign_in(client, "learner-two")
                offline = sign_in(client, "service-down")
                self.assertEqual(200, client.get("/api/pathway", headers=offline).status_code)
                self.assertEqual(503, client.post(lesson + "/prepare", headers=offline, json=request).status_code)
                preview = sign_in(client, "preview-only")
                self.assertEqual(200, client.get("/api/pathway", headers=preview).status_code)
                self.assertEqual(403, client.post(lesson + "/prepare", headers=preview, json=request).status_code)
                self.assertEqual(403, client.get("/api/review/1", headers=preview).status_code)
                self.assertEqual(403, client.post("/api/answer", headers=preview, json={"token": "old", "rating": 3}).status_code)
                self.assertEqual(403, client.post(lesson + "/prepare", headers={**first, "Origin": "https://elsewhere.example"},
                                                  json=request).status_code)
                self.assertEqual(200, client.post(lesson + "/prepare", headers=first, json=request).status_code)
                session = client.post(lesson + "/study", headers=first, json=request).json()
                question = client.get("/api/review/" + session["deck_id"], headers=first).json()
                token = {"token": question["token"]}
                self.assertNotIn("intervals", question)
                self.assertEqual(409, client.post("/api/answer", headers=first, json={**token, "rating": 4}).status_code)
                self.assertEqual(409, client.post("/api/reveal", headers=second, json=token).status_code)
                revealed = client.post("/api/reveal", headers=first, json=token).json()
                self.assertEqual(4, len(revealed["intervals"]))
                self.assertEqual(422, client.post("/api/answer", headers=first, json=token).status_code)
                self.assertTrue(client.post("/api/answer", headers=first, json={**token, "rating": 4}).json()["saved"])
                self.assertEqual(409, client.post("/api/answer", headers=first, json={**token, "rating": 4}).status_code)
                unlinked.add("learner-two")
                self.assertEqual(403, client.post(lesson + "/prepare", headers=second, json=request).status_code)
                self.assertEqual(0, client.get("/api/progress", headers=second).json()["reviews"])
                self.assertEqual(1, client.get("/api/progress", headers=first).json()["reviews"])
                self.assertEqual(["Default"], [deck["name"] for deck in client.get("/api/decks", headers=second).json()])
                for auth in (first, second):
                    self.assertEqual({
                        "decks": client.get("/api/decks", headers=auth).json(),
                        "undo": client.get("/api/undo", headers=auth).json(),
                    }, client.get("/api/workspace", headers=auth).json())
                self.assertNotEqual(
                    client.get("/api/workspace", headers=first).json(),
                    client.get("/api/workspace", headers=second).json(),
                )
                media = root / "accounts" / hashlib.sha256(b"learner-one").hexdigest() / "collection.media"
                (media / "diagram.svg").write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"/>')
                (media / "other.html").write_text("<html>Unsupported file</html>")
                (media / "linked.svg").symlink_to(media / "diagram.svg")
                url = "/api/media"
                response = client.get(url, headers=first, params={"name": "diagram.svg"})
                self.assertEqual("image/svg+xml", response.headers["content-type"])
                self.assertEqual("attachment", response.headers["content-disposition"])
                self.assertEqual(401, client.get(url, headers=signed, params={"name": "diagram.svg"}).status_code)
                self.assertEqual(404, client.get(url, headers=second, params={"name": "diagram.svg"}).status_code)
                for name in ("linked.svg", "../collection.media/diagram.svg", "other.html"):
                    self.assertEqual(404, client.get(url, headers=first, params={"name": name}).status_code)
                self.assertFalse((root / "demo").exists())

            with TestClient(app()) as client:
                self.assertEqual(1, client.get("/api/progress", headers=sign_in(client, "learner-one")).json()["reviews"])

    def test_remote_audio_requires_signed_launch_and_oauth_and_returns_mp3(self):
        import httpx
        from fastapi.testclient import TestClient

        from anki_builder_app.external.http import ExternalHttpResponse
        from anki_builder_app.interfaces.local_ui.activity import ActivityConfig, ActivityService, DiscordOAuthClient
        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import LocalCollection
        from anki_builder_app.libs.tts.service import TtsServiceClient, TtsServiceSettings

        class SpeechTransport:
            def __init__(self):
                self.requests = []

            def execute(self, request):
                self.requests.append(request)
                return ExternalHttpResponse(200, b"test-audio", None, (
                    ("Content-Type", "audio/mpeg"),
                    ("X-TTS-Engine", "edge"),
                    ("X-TTS-Voice", "ja-JP-NanamiNeural"),
                    ("X-Synthesis-Identity", "a" * 64),
                    ("X-TTS-Engine-Identity", "engine-v1-" + "b" * 64),
                ))

        def discord(request):
            if request.url.path.endswith("/token"):
                return httpx.Response(200, json={
                    "access_token": "external-token", "token_type": "Bearer",
                    "scope": "identify", "expires_in": 900,
                })
            return httpx.Response(200, json={"id": "87654321", "username": "Demo student"})

        transport = SpeechTransport()
        speech = TtsServiceClient(TtsServiceSettings("https://speech.example", "server-only", 5.0), transport)
        config = ActivityConfig(self.config.client_id, self.config.public_origin, self.config.public_key, "test-secret")
        oauth = DiscordOAuthClient(config, httpx.AsyncClient(transport=httpx.MockTransport(discord)))
        activity = ActivityService(config, oauth)
        with TemporaryDirectory() as directory:
            app = create_app(LocalCollection(Path(directory)), activity=activity, speech=speech)
            with TestClient(app) as client:
                text = "おはよう"
                body = {"language": "ja", "text": text}
                headers = {**self.signed(), "Origin": config.proxy_origin}
                self.assertEqual(401, client.post("/api/speech", json=body).status_code)
                self.assertEqual(401, client.post("/api/speech", headers=headers, json=body).status_code)

                nonce = client.get("/api/activity/challenge", headers=headers).json()["challenge"]
                session = client.post("/api/activity/token", headers=headers,
                                      json={"challenge": nonce, "state": nonce, "code": "demo-code"}).json()
                headers["Authorization"] = "Bearer " + session["session_token"]
                self.assertEqual(403, client.post("/api/speech", headers={**headers, "Origin": "https://elsewhere.example"},
                                                  json=body).status_code)
                self.assertEqual(422, client.post("/api/speech", headers=headers,
                                                  json={**body, "language": "fr"}).status_code)
                self.assertEqual(403, client.post("/api/answer", headers=headers, json={}).status_code)
                self.assertEqual([], transport.requests)

                config_response = client.get("/api/activity/config", headers=headers)
                self.assertEqual({"zh", "ja", "en"}, set(config_response.json()["speech_languages"]))
                self.assertNotIn("server-only", config_response.text)
                response = client.post("/.proxy/api/speech", headers=headers, json=body)
                self.assertEqual(200, response.status_code)
                self.assertEqual("audio/mpeg", response.headers["content-type"])
                self.assertEqual("no-store", response.headers["cache-control"])
                self.assertEqual(b"test-audio", response.content)
                request, = transport.requests
                self.assertEqual("https://speech.example/v1/synthesize", request.url)
                self.assertEqual("Bearer server-only", request.headers["Authorization"])
                self.assertEqual(text, request.json_body["text"])
                self.assertEqual("ja-JP-NanamiNeural", request.json_body["voice"])

    def test_oauth_does_not_reveal_upstream_errors(self):
        import httpx
        from anki_builder_app.interfaces.local_ui.activity import ActivityConfig, DiscordOAuthClient
        config = ActivityConfig(self.config.client_id, self.config.public_origin, self.config.public_key, "test-secret")
        async def check():
            for response in (httpx.Response(400, text="private provider diagnostic"),
                             httpx.Response(200, json=[]), httpx.Response(200, text="not-json")):
                oauth = DiscordOAuthClient(config, httpx.AsyncClient(transport=httpx.MockTransport(lambda request, response=response: response)))
                with self.assertRaisesRegex(ValueError, "Discord authentication is unavailable"):
                    await oauth.exchange("test-code")
                await oauth.close()
        asyncio.run(check())
