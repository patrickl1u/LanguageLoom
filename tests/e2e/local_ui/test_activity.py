"""Exercise the real bundled SDK through a deterministic Discord parent/proxy port."""

import base64
import importlib.util
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest


@unittest.skipUnless(importlib.util.find_spec("anki") and importlib.util.find_spec("nacl"),
                     "install the local UI requirements.lock")
class ActivityBrowserTests(unittest.TestCase):
    def test_real_sdk_handshake_and_signed_aliases_at_desktop_and_mobile(self):
        import httpx
        from nacl.signing import SigningKey
        from playwright.sync_api import expect, sync_playwright
        from anki_builder_app.external.http import ExternalHttpResponse
        from anki_builder_app.interfaces.local_ui.activity import ActivityConfig, ActivityService, DiscordOAuthClient
        from anki_builder_app.interfaces.local_ui.app import create_app
        from anki_builder_app.interfaces.local_ui.collection import ActivityCollections, LocalCollection
        from anki_builder_app.interfaces.local_ui.connected_decks import ConnectedDecksClient
        from anki_builder_app.libs.tts.service import TtsServiceClient, TtsServiceSettings
        from tests.helpers.web_server import RunningWebServer

        sample = subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
             "-t", "0.1", "-f", "mp3", "pipe:1"],
            check=True, capture_output=True, timeout=10,
        ).stdout

        class SpeechTransport:
            def execute(self, request):
                return ExternalHttpResponse(200, sample, None, (
                    ("Content-Type", "audio/mpeg"),
                    ("X-TTS-Engine", request.json_body["engine"]),
                    ("X-TTS-Voice", request.json_body["voice"]),
                    ("X-Synthesis-Identity", "a" * 64),
                    ("X-TTS-Engine-Identity", "engine-v1-" + "b" * 64),
                ))

        speech = TtsServiceClient(TtsServiceSettings("https://speech.example", "test-key", 5), SpeechTransport())
        parent = """<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><script>
        window.commands = [];
        window.authenticated = false;
        addEventListener('message', (event) => {
          const [op, frame] = event.data;
          let data;
          if (op === 0) {
            event.source.postMessage([1, {cmd:'DISPATCH', evt:'READY', nonce:null,
              data:{v:1,config:{api_endpoint:'test',environment:'test'}}}], event.origin);
            return;
          }
          if (op !== 1 || !('args' in frame)) return;
          window.commands.push(frame.cmd);
          if (frame.cmd === 'SUBSCRIBE') {
            if (!window.authenticated) {
              event.source.postMessage([1, {cmd:frame.cmd,evt:'ERROR',nonce:frame.nonce,
                data:{code:4006,message:'Not authenticated'}}],event.origin);
              return;
            }
            window.layoutTarget = event.source;
            window.layoutOrigin = event.origin;
            data = {evt:frame.evt};
          }
          else if (frame.cmd === 'AUTHORIZE') data = {code:'test-code'};
          else if (frame.cmd === 'AUTHENTICATE') { window.authenticated = true; data = {
            access_token:'test-token', user:{id:'87654321',username:'Demo student',discriminator:'0',public_flags:0},
            scopes:['identify'],expires:'2099-01-01T00:00:00Z',application:{id:'12345678',name:'Demo',description:'',icon:null}}; }
          else return;
          event.source.postMessage([1, {cmd:frame.cmd,evt:null,nonce:frame.nonce,data}],event.origin);
        });
        </script><iframe style="width:100%;height:95vh;border:0" src="https://12345678.discordsays.com/PREFIX?frame_id=test&instance_id=test&platform=PLATFORM"></iframe>"""
        with sync_playwright() as pw:
            scenarios = (("unlinked", "chromium", None, False),
                         ("personal-sandbox", "chromium", None, False),
                         ("desktop", "chromium", None, False),
                         ("ios-frame", "webkit", "iPhone 13", False),
                         ("ios-webview", "webkit", "iPhone 13", True),
                         ("android-webview", "chromium", "Pixel 7", True))
            for label, engine, device, top_level in scenarios:
                if engine == "webkit" and not Path(pw.webkit.executable_path).is_file():
                    with self.subTest(platform=label):
                        self.skipTest("optional WebKit browser not installed; run playwright install webkit")
                    continue
                browser = getattr(pw, engine).launch()
                try:
                    with self.subTest(platform=label), TemporaryDirectory() as directory:
                        prefix = ".proxy/app/ui/" if device else ".proxy/"
                        if label == "ios-webview":
                            prefix = prefix.rstrip("/")
                        key = SigningKey.generate()
                        config = ActivityConfig("12345678", "https://demo.example", key.verify_key.encode().hex(), "test-secret")
                        def discord(request):
                            return httpx.Response(200, json=(
                                {"access_token":"test-token", "token_type":"Bearer", "scope":"identify", "expires_in":900}
                                if request.url.path.endswith("/token") else {"id":"87654321", "username":"Demo student"}))
                        activity = ActivityService(config, DiscordOAuthClient(config,
                            httpx.AsyncClient(transport=httpx.MockTransport(discord))))
                        unlinked = label == "unlinked"
                        personal = unlinked or label == "personal-sandbox"

                        def registered_decks(request, unlinked=unlinked):
                            self.assertEqual("Bearer test-token", request.headers.get("Authorization"))
                            if unlinked:
                                return httpx.Response(200, json={"state": "setup_required"})
                            if request.url.path == "/api/activity/connected-decks":
                                return httpx.Response(200, json={"state": "ready", "decks": [
                                    {"id": "52", "name": "Existing Japanese deck"},
                                ]})
                            if request.url.path == "/api/activity/connected-decks/52/study":
                                self.assertEqual("POST", request.method)
                                data = json.loads(request.content)
                                if data.get("rating"):
                                    self.assertEqual({"token": "review", "rating": 3}, data)
                                    registered_decks.rated = True
                                    return httpx.Response(200, json={"state": "ready", "saved": True})
                                return httpx.Response(200, json={
                                    "state": "ready", "finished": getattr(registered_decks, "rated", False),
                                    "counts": {"new": 1, "learning": 0, "review": 0},
                                    "token": "review", "revealed": bool(data.get("token")),
                                    "front": "Existing vocabulary question", "back": "Existing vocabulary answer",
                                    "intervals": ["1m", "5m", "10m", "4d"],
                                })
                            self.assertEqual("/api/activity/connected-decks/52", request.url.path)
                            deck_page = int(request.url.params["page"])
                            return httpx.Response(200, json={
                                "state": "ready", "name": "Existing Japanese deck", "page": deck_page,
                                "previous": deck_page > 1, "next": deck_page == 1,
                                "cards": [
                                    {"front": "挨拶", "back": "Preview from an older Activity.", "back_sections": [
                                        {"kind": "reading", "text": "あいさつ"},
                                        {"kind": "section", "label": "Definition", "text": "Greeting.\nA salutation."},
                                        {"kind": "section", "label": "Example translation", "text": "We exchanged greetings."},
                                    ]},
                                    {"front": "お疲れさま", "back": "Thanks for your hard work."},
                                    {"front": "また明日", "back": "See you tomorrow."},
                                    {"front": "気をつけて", "back": "Take care."},
                                ] if deck_page == 1 else [],
                            })

                        collection = LocalCollection(Path(directory) / "demo")
                        if not personal:
                            collection.open()
                            collection.create_language_set("Activity essentials", "everyday", ["es", "en", "zh", "ja"])
                            collection.close()
                        app = create_app(
                            collection, activity=activity, speech=speech, shanghainese_speech=speech,
                            activity_collections=ActivityCollections(Path(directory) / "accounts") if personal else None,
                            connected_decks=ConnectedDecksClient(
                                "https://decks.example", httpx.AsyncClient(transport=httpx.MockTransport(registered_decks)),
                            ) if personal else None,
                        )
                        with RunningWebServer(app) as server, httpx.Client() as transport:
                            page = browser.new_page(**(pw.devices[device] if device else
                                                       {"viewport": {"width": 1440, "height": 1000}}))
                            workspace_requests = []

                            def proxy(route, request, key=key, workspace_requests=workspace_requests):
                                from urllib.parse import urlsplit
                                parsed = urlsplit(route.request.url)
                                if parsed.path in {"/api/workspace", "/api/decks", "/api/undo"}:
                                    workspace_requests.append(parsed.path)
                                now = int(time.time())
                                payload = json.dumps({"created_at":now,"expires_at":now+300}).encode()
                                # WebViews may block third-party cookies; API admission must still work.
                                headers = {k:v for k,v in route.request.headers.items() if k not in {"host", "content-length", "cookie"}}
                                if parsed.path in {"/.proxy/", "/.proxy/app/ui/", "/.proxy/app/ui"}:
                                    headers.update({"x-discord-proxy-payload":base64.b64encode(payload).decode(),
                                        "x-signature-timestamp":str(now),"x-signature-ed25519":base64.b64encode(key.sign(payload).signature).decode()})
                                response = transport.request(route.request.method,
                                    server.base_url + parsed.path + ("?"+parsed.query if parsed.query else ""),
                                    headers=headers, content=route.request.post_data_buffer)
                                route.fulfill(status=response.status_code,body=response.content,
                                    headers={k:v for k,v in response.headers.items() if k not in {"content-length","transfer-encoding","content-encoding"}})
                            page.route("https://12345678.discordsays.com/**", proxy)
                            fixture = parent.replace("PREFIX", prefix).replace("PLATFORM", "mobile" if device else "desktop")
                            if personal:
                                fixture = fixture.replace("<iframe ", '<iframe sandbox="allow-scripts allow-same-origin" ')
                                page.add_init_script("""
                                    window.testSpoken = [];
                                    window.SpeechSynthesisUtterance = class {constructor(text) {this.text = text;}};
                                    Object.defineProperty(window, 'speechSynthesis', {value: {
                                        getVoices: () => [{lang: 'es-ES'}, {lang: 'fr-FR'}],
                                        speak: utterance => {
                                            window.testSpoken.push([utterance.lang, utterance.text]);
                                            utterance.onend();
                                        },
                                        cancel: () => {},
                                    }});
                                """)
                            page.route("https://discord.com/test", lambda route, request, fixture=fixture: route.fulfill(content_type="text/html", body=fixture))
                            try:
                                if top_level:
                                    page.add_init_script(parent.split("<script>")[1].split("</script>")[0])
                                    page.goto("https://12345678.discordsays.com/" + prefix + "?frame_id=test&instance_id=test&platform=mobile")
                                    activity_frame = page
                                else:
                                    page.goto("https://discord.com/test")
                                    activity_frame = page.frame_locator("iframe")
                                if unlinked:
                                    expect(activity_frame.locator("#host-status")).to_contain_text("/setup")
                                    expect(activity_frame.locator("#lab-view")).to_be_visible()
                                    activity_frame.get_by_role("button", name="Show Shanghainese path").click()
                                    activity_frame.get_by_role("button", name="Shanghainese: Hello and goodbye").click()
                                    expect(activity_frame.locator("#path-start")).to_be_hidden()
                                    activity_frame.locator("#path-preview").click()
                                    expect(activity_frame.frame_locator("#path-card").locator(".word")).to_be_visible()
                                    continue
                                if personal:
                                    expect(activity_frame.locator("#host-status")).to_contain_text("your Activity collection")
                                    expect(activity_frame.locator("#status")).to_contain_text("Choose a deck to study.")
                                    self.assertEqual(["/api/workspace"], workspace_requests)
                                    activity_frame.get_by_role("button", name="Existing Japanese deck", exact=True).click()
                                    expect(activity_frame.frame_locator("#card").locator("body")).to_contain_text("Existing vocabulary question")
                                    activity_frame.locator("#reveal").click()
                                    expect(activity_frame.frame_locator("#card").locator("body")).to_contain_text("Existing vocabulary answer")
                                    activity_frame.locator("#ratings button").nth(2).click()
                                    expect(activity_frame.locator("#status")).to_contain_text("Nothing due")
                                    activity_frame.get_by_role("button", name="Browse", exact=True).click()
                                    picker = activity_frame.get_by_role("complementary", name="Decks")
                                    expect(picker.get_by_role("button", name="All Activity decks", exact=True)).to_be_visible()
                                    linked = picker.get_by_role("button", name="Existing Japanese deck", exact=True)
                                    linked.click()
                                    expect(linked).to_have_attribute("aria-pressed", "true")
                                    expect(activity_frame.get_by_label("Search cards")).to_be_hidden()
                                    expect(activity_frame.get_by_role("button", name="Add note", exact=True)).to_be_hidden()
                                    preview = activity_frame.get_by_role("region", name="Linked Anki cards")
                                    cards = preview.get_by_role("listitem")
                                    expect(cards).to_have_count(4)
                                    answer = cards.nth(0).get_by_text("A salutation.", exact=False)
                                    expect(cards.nth(0).get_by_text("Show answer", exact=True)).to_be_visible()
                                    expect(answer).to_be_hidden()
                                    cards.nth(0).locator("summary").press("Enter")
                                    expect(answer).to_be_visible()
                                    for label in ("Reading", "Definition", "Example translation"):
                                        expect(cards.nth(0).get_by_text(label, exact=True)).to_be_visible()
                                    expect(cards.nth(0).get_by_text("あいさつ", exact=True)).to_be_visible()
                                    expect(cards.nth(0).get_by_text("Preview from an older Activity.")).to_have_count(0)
                                    expect(cards.nth(0).get_by_text("Hide answer", exact=True)).to_be_visible()
                                    cards.nth(1).locator("summary").click()
                                    expect(cards.nth(1).get_by_text("Thanks for your hard work.", exact=True)).to_be_visible()
                                    cards.nth(1).locator("summary").click()
                                    expect(cards.nth(1).get_by_text("Thanks for your hard work.", exact=True)).to_be_hidden()

                                    desktop_first, desktop_second = (cards.nth(i).bounding_box() for i in range(2))
                                    self.assertGreater(desktop_second["x"], desktop_first["x"])
                                    page.set_viewport_size({"width": 390, "height": 844})
                                    expect(preview).to_be_visible()
                                    # Scroll anchoring can move the parent iframe during resize.
                                    # Measure both cards in one layout pass inside the Activity.
                                    mobile_first, mobile_second = cards.evaluate_all(
                                        "cards => cards.slice(0, 2).map(card => card.getBoundingClientRect().toJSON())"
                                    )
                                    self.assertAlmostEqual(mobile_second["x"], mobile_first["x"], delta=1)
                                    self.assertGreater(mobile_second["y"], mobile_first["y"] + mobile_first["height"])
                                    expect(cards.nth(0).get_by_text("Hide answer", exact=True)).to_be_visible()
                                    page.set_viewport_size({"width": 1440, "height": 1000})

                                    previous = preview.get_by_role("button", name="Previous page")
                                    next_page = preview.get_by_role("button", name="Next page")
                                    expect(previous).to_be_disabled()
                                    next_page.click()
                                    expect(preview.get_by_role("status")).to_have_text("Page 2")
                                    expect(preview.get_by_text("No cards on this page.", exact=True)).to_be_visible()
                                    expect(next_page).to_be_disabled()
                                    previous.click()
                                    expect(preview.get_by_role("status")).to_have_text("Page 1")
                                    expect(answer).to_be_hidden()
                                    picker.get_by_role("button", name="All Activity decks", exact=True).click()
                                    expect(activity_frame.get_by_label("Search cards")).to_be_visible()
                                    expect(preview).to_be_hidden()
                                    activity_frame.get_by_role("button", name="Language lab", exact=True).click()
                                    activity_frame.get_by_role("button", name="Show Shanghainese path").click()
                                    activity_frame.get_by_role("button", name="Shanghainese: Hello and goodbye").click()
                                    with page.expect_response(lambda response: response.url.endswith("/greetings.courtesy/prepare"), timeout=5000) as preparation:
                                        activity_frame.get_by_role("button", name="Start lesson", exact=True).click()
                                    self.assertEqual(200, preparation.value.status)
                                    expect(activity_frame.frame_locator("#card").locator(".word")).to_have_text("侬好")
                                    activity_frame.get_by_role("button", name="Show answer").click()
                                    expect(activity_frame.frame_locator("#card").locator(".example-reading")).to_have_text("zy sio lin a, non ho!")
                                    activity_frame.get_by_role("button", name="Good").click()
                                    activity_frame.get_by_role("button", name="Language lab", exact=True).click()
                                    expect(activity_frame.get_by_role("button", name="Shanghainese: Hello and goodbye")).to_contain_text("1 / 4 practiced")
                                    activity_frame.get_by_role("button", name="Show French path").click()
                                    activity_frame.get_by_role("button", name="Shanghainese: Keep a conversation going").click()
                                    activity_frame.locator("#path-lesson-cumulative").uncheck()
                                    activity_frame.locator("#path-preview").click()
                                    preview_answer = activity_frame.frame_locator("#path-card")
                                    expect(preview_answer.locator("[data-reference-lang]")).to_have_count(5)
                                    expect(preview_answer.locator('[data-reference-lang="fr"] p')).to_have_text("Je suis vraiment désolé !")
                                    activity_frame.get_by_role("button", name="Back to lesson").click()
                                    activity_frame.locator("#path-start").click()
                                    review_answer = activity_frame.frame_locator("#card")
                                    expect(review_answer.locator(".word")).to_have_text("好")
                                    activity_frame.get_by_role("button", name="Show answer").click()
                                    expect(review_answer.locator("[data-reference-lang]")).to_have_count(5)
                                    for label, caption, language, text in (
                                        ("Chinese", "Word", "zh", "好"),
                                        ("Chinese", "Example", "zh", "我真不好意思！"),
                                        ("Shanghainese", "Word", "wuu", "好"),
                                        ("Shanghainese", "Example", "wuu", "我真真勿好意思！"),
                                        ("Japanese", "Example", "ja", "本当にごめんなさい！"),
                                    ):
                                        button = activity_frame.get_by_role("button", name=f"Listen in {label}: {text}", exact=True)
                                        expect(button).to_have_text(f"{label} · {caption}")
                                        with page.expect_response(lambda reply: reply.url.endswith("/api/speech")) as played:
                                            button.click()
                                        self.assertEqual({"language": language, "text": text}, played.value.request.post_data_json)
                                        expect(button).to_have_attribute("aria-pressed", "false")
                                    for label, language, text in (
                                        ("Spanish", "es-ES", "¡Lo siento muchísimo!"),
                                        ("French", "fr-FR", "Je suis vraiment désolé !"),
                                    ):
                                        activity_frame.get_by_role("button", name=f"Listen in {label}: {text}", exact=True).click()
                                        self.assertEqual([language, text], activity_frame.locator("html").evaluate("() => window.testSpoken.at(-1)"))
                                    activity_frame.get_by_role("button", name="Language lab", exact=True).click()
                                    activity_frame.get_by_role("button", name="Hide French path").click()
                                    activity_frame.get_by_role("button", name="Shanghainese: Keep a conversation going").click()
                                    activity_frame.locator("#path-preview").click()
                                    activity_frame.get_by_role("button", name="Show meaning", exact=True).click()
                                    expect(activity_frame.frame_locator("#path-card").locator("[data-reference-lang]")).to_have_count(4)
                                    expect(activity_frame.frame_locator("#path-card").locator('[data-reference-lang="fr"]')).to_have_count(0)
                                    activity_frame.get_by_role("button", name="Back to lesson").click()
                                    activity_frame.get_by_role("button", name="Close lesson").click()
                                    activity_frame.locator("#lab-vocabulary > summary").click()
                                    activity_frame.locator("#lab-create-panel > summary").click()
                                    activity_frame.get_by_role("button", name="Create language set").click()
                                    confirmation = activity_frame.get_by_role("dialog", name="Create vocabulary set?")
                                    confirmation.get_by_role("button", name="Create set").click()
                                    expect(activity_frame.locator("#lab-set-summary")).to_have_text("6 shared notes / 24 cards / 4 directions")
                                    activity_frame.get_by_role("button", name="Browse", exact=True).click()
                                    activity_frame.locator(".card-link").first.click()
                                    activity_frame.locator("#note-fields textarea").first.fill("Unsaved draft")
                                    activity_frame.get_by_role("button", name="Progress", exact=True).click()
                                    discard = activity_frame.get_by_role("dialog", name="Discard note changes?")
                                    discard.get_by_role("button", name="Cancel").click()
                                    expect(activity_frame.locator("#note-fields textarea").first).to_have_value("Unsaved draft")
                                    activity_frame.get_by_role("button", name="Progress", exact=True).click()
                                    discard.get_by_role("button", name="Discard changes").click()
                                    expect(activity_frame.locator("#progress-view")).to_be_visible()
                                    continue
                                expect(activity_frame.locator(".card-link")).to_have_count(27)
                                expect(activity_frame.locator("#host-status")).to_contain_text("Signed in as Demo student")
                                activity_frame.locator(".card-link").first.click()
                                self.assertTrue(activity_frame.locator("body").evaluate("() => document.documentElement.scrollWidth <= document.documentElement.clientWidth"))
                                expect(activity_frame.locator("#save-note")).to_be_disabled()
                                expect(activity_frame.locator("#note-fields textarea").first).to_be_disabled()
                                activity_frame.get_by_role("button", name="Show back", exact=True).click()
                                activity_frame.get_by_role("button", name="Progress", exact=True).click()
                                expect(activity_frame.locator("#activity-summary")).to_be_visible()
                                self.assertEqual(["AUTHORIZE", "AUTHENTICATE", "SUBSCRIBE"], page.evaluate("window.commands"))
                                self.assertTrue(activity_frame.locator("body").evaluate("() => document.documentElement.scrollWidth <= innerWidth"))
                                if device:
                                    page.set_viewport_size({"width": 844, "height": 390})
                                    expect(activity_frame.locator("#activity-summary")).to_be_visible()
                                    self.assertTrue(activity_frame.locator("body").evaluate("() => document.documentElement.scrollWidth <= innerWidth"))
                                    saved_scroll = activity_frame.locator("body").evaluate("() => { scrollTo(0, 200); return scrollY; }")
                                    self.assertGreater(saved_scroll, 0)
                                    dispatch = """mode => window.layoutTarget.postMessage([1, {
                                        cmd:'DISPATCH', evt:'ACTIVITY_LAYOUT_MODE_UPDATE', nonce:null,
                                        data:{layout_mode:mode}}],window.layoutOrigin)"""
                                    page.evaluate(dispatch, 1)
                                    expect(activity_frame.locator("#activity-placeholder")).to_be_visible()
                                    expect(activity_frame.locator("#tile-cards")).to_have_text("27")
                                    expect(activity_frame.locator("#tile-due")).to_have_text("0")
                                    expect(activity_frame.locator("#tile-today")).to_have_text("0")
                                    expect(activity_frame.locator("#activity-placeholder button")).to_have_count(0)
                                    expect(activity_frame.locator("#progress-view")).to_be_hidden()
                                    self.assertTrue(activity_frame.locator("main").evaluate("el => el.inert"))
                                    page.evaluate(dispatch, 0)
                                    expect(activity_frame.locator("#activity-placeholder")).to_be_hidden()
                                    restored = activity_frame.locator("body").evaluate("() => new Promise(resolve => requestAnimationFrame(() => resolve(scrollY)))")
                                    self.assertAlmostEqual(saved_scroll, restored, delta=1)
                                    expect(activity_frame.locator("#activity-summary")).to_be_visible()
                                    page.evaluate(dispatch, 2)
                                    expect(activity_frame.locator("#activity-placeholder")).to_be_visible()
                                    page.evaluate(dispatch, 0)
                                    expect(activity_frame.locator("#activity-placeholder")).to_be_hidden()
                                    page.set_viewport_size({"width": 240, "height": 240})
                                    expect(activity_frame.locator("#activity-placeholder")).to_be_visible()
                                    tile = activity_frame.locator("#activity-placeholder").evaluate("el => ({top:el.getBoundingClientRect().top, height:el.getBoundingClientRect().height, viewport:innerHeight})")
                                    self.assertAlmostEqual(0, tile["top"], delta=1)
                                    self.assertAlmostEqual(tile["viewport"], tile["height"], delta=1)
                                    for size in ({"width": 390, "height": 180}, {"width": 120, "height": 100}):
                                        page.set_viewport_size(size)
                                        expect(activity_frame.locator("#activity-placeholder")).to_be_visible()
                                        overflow = activity_frame.locator("#activity-placeholder").evaluate("""el => {
                                          const box = el.getBoundingClientRect();
                                          return [...el.querySelectorAll('dt, dd')].flatMap(stat => {
                                            const rect = stat.getBoundingClientRect();
                                            const fits = rect.top >= box.top && rect.bottom <= box.bottom &&
                                              rect.left >= box.left && rect.right <= box.right;
                                            return fits ? [] : [{tile: box.toJSON(), stat: rect.toJSON(), text: stat.textContent}];
                                          });
                                        }""")
                                        self.assertEqual([], overflow, size)
                                    page.set_viewport_size({"width": 390, "height": 844})
                                    expect(activity_frame.locator("#activity-placeholder")).to_be_hidden()
                                    expect(activity_frame.locator("#activity-summary")).to_be_visible()
                                    activity_frame.locator("body").evaluate("""() => {
                                      Object.defineProperty(visualViewport, 'height', {value:180, configurable:true});
                                      visualViewport.dispatchEvent(new Event('resize'));
                                    }""")
                                    expect(activity_frame.locator("#activity-placeholder")).to_be_visible()
                                    visible_height = activity_frame.locator("#activity-placeholder").evaluate("el => el.getBoundingClientRect().height")
                                    self.assertAlmostEqual(180, visible_height, delta=1)
                                    activity_frame.locator("body").evaluate("""() => {
                                      delete visualViewport.height;
                                      visualViewport.dispatchEvent(new Event('resize'));
                                    }""")
                                    expect(activity_frame.locator("#activity-placeholder")).to_be_hidden()
                                    activity_frame.locator("body").evaluate("""() => {
                                      const style = document.documentElement.style;
                                      style.setProperty('--discord-safe-area-inset-top', '100px');
                                      style.setProperty('--discord-safe-area-inset-left', '70px');
                                      style.setProperty('--discord-safe-area-inset-right', '140px');
                                      style.setProperty('--discord-safe-area-inset-bottom', '564px');
                                    }""")
                                    expect(activity_frame.locator("#activity-placeholder")).to_be_visible()
                                    box = activity_frame.locator("#activity-placeholder").evaluate("el => { const r=el.getBoundingClientRect(); return {left:r.left,top:r.top,width:r.width,height:r.height}; }")
                                    self.assertAlmostEqual(70, box["left"], delta=1)
                                    self.assertAlmostEqual(100, box["top"], delta=1)
                                    self.assertLessEqual(box["width"], 180)
                                    self.assertLessEqual(box["height"], 180)
                                    activity_frame.locator("body").evaluate("""() => {
                                      const style = document.documentElement.style;
                                      for (const edge of ['top','left','right','bottom']) style.removeProperty('--discord-safe-area-inset-' + edge);
                                    }""")
                                    expect(activity_frame.locator("#activity-placeholder")).to_be_hidden()
                                    activity_frame.get_by_role("button", name="Browse", exact=True).click()
                                    expect(activity_frame.locator(".card-link")).to_have_count(27)
                                    expect(activity_frame.locator("#search")).to_be_enabled()
                                    activity_frame.locator("#search").focus()
                                    page.set_viewport_size({"width": 240, "height": 240})
                                    expect(activity_frame.locator("#activity-placeholder")).to_be_hidden()
                                activity_frame.locator("#search").blur()
                                if device:
                                    page.set_viewport_size({"width": 390, "height": 844})
                                activity_frame.get_by_role("button", name="Language lab", exact=True).click()
                                activity_frame.locator("#lab-vocabulary").evaluate("el => el.open = true")
                                expect(activity_frame.locator(".pathway-row")).to_have_count(30)
                                expect(activity_frame.locator("#path-cumulative")).to_be_checked()
                                activity_frame.locator("#path-cumulative").uncheck()
                                expect(activity_frame.locator("#path-cumulative")).not_to_be_checked()
                                activity_frame.get_by_role("button", name="Show French path").click()
                                expect(activity_frame.locator('.path-node[data-language="fr"]')).to_have_count(30)
                                activity_frame.get_by_role("button", name="French: Hello and goodbye", exact=True).click()
                                expect(activity_frame.locator("#path-lesson-words")).to_contain_text("bonjour")
                                lesson_cards = activity_frame.locator("#path-cards-dialog")
                                card = activity_frame.frame_locator("#path-card").locator("body")
                                back = lesson_cards.get_by_role("button", name="Back to lesson")
                                activity_frame.locator("#path-start").click()
                                expect(card).to_contain_text("bonjour")
                                expect(card).not_to_contain_text("Hello")
                                lesson_cards.get_by_role("button", name="Show meaning").click()
                                expect(card).to_contain_text("Hello")
                                lesson_cards.get_by_role("button", name="Next", exact=True).click()
                                expect(lesson_cards.locator("#path-cards-position")).to_have_text("Card 2 of 4")
                                back.click()
                                activity_frame.locator("#path-preview").click()
                                expect(card).to_contain_text("Hello")
                                back.click()
                                activity_frame.locator("#path-browse").click()
                                expect(lesson_cards.locator("#path-cards-list li")).to_have_count(4)
                                back.click()
                                activity_frame.get_by_role("button", name="Close lesson", exact=True).click()
                                if not device:
                                    activity_frame.get_by_role("button", name="Show Shanghainese path").click()
                                    expect(activity_frame.locator('.path-node[data-language="wuu"]')).to_have_count(30)
                                    activity_frame.get_by_role("button", name="Shanghainese: Hello and goodbye").click()
                                    activity_frame.locator("#path-preview").click()
                                    expect(card).to_contain_text("侬好")
                                    expect(card).to_contain_text("是小林啊，你好！")
                                    expect(card.locator(".example-reading")).to_have_text("zy sio lin a, non ho!")
                                    for text in ("侬好", "是小林啊，侬好！"):
                                        listen_wuu = lesson_cards.get_by_role("button", name=f"Listen in Shanghainese: {text}", exact=True)
                                        with page.expect_response(lambda response: response.url.endswith("/api/speech")) as recording:
                                            listen_wuu.click()
                                        self.assertEqual(200, recording.value.status)
                                        self.assertEqual({"language": "wuu", "text": text}, recording.value.request.post_data_json)
                                        expect(listen_wuu).to_have_attribute("aria-pressed", "false")
                                    back.click()
                                    activity_frame.locator("#path-next-lesson").click()
                                    expect(activity_frame.locator("#path-lesson-title")).to_have_text("Keep a conversation going")
                                    activity_frame.locator("#path-browse").click()
                                    lesson_cards.get_by_role("button", name="好", exact=True).first.click()
                                    expect(card).to_contain_text("I’m really sorry!")
                                    back.click()
                                    activity_frame.get_by_role("button", name="Close lesson", exact=True).click()
                                expect(activity_frame.locator("#lab-set-summary")).to_have_text("6 shared notes / 24 cards / 4 directions")
                                expect(activity_frame.locator("#lab-create-panel")).to_be_hidden()
                                expect(activity_frame.locator("#lab-study")).to_be_disabled()
                                expect(activity_frame.locator("#lab-add-french")).to_be_disabled()
                                activity_frame.get_by_role("button", name="Chinese comprehension", exact=True).click()
                                expect(activity_frame.locator("#lab-route")).to_contain_text("Chinese comprehension")
                                listen = activity_frame.get_by_role("button", name="Listen in Chinese: ", exact=False).first
                                with page.expect_response(lambda response: response.url.endswith("/api/speech")) as remote:
                                    listen.click()
                                self.assertEqual(200, remote.value.status)
                                self.assertEqual("zh", remote.value.request.post_data_json["language"])
                                expect(listen).to_have_attribute("aria-pressed", "false")
                                expect(activity_frame.locator("#lab-card-audio .audio-status").first).to_be_empty()
                                activity_frame.locator("#lab-flip").click()
                                expect(activity_frame.frame_locator("#lab-card").locator("body")).to_contain_text("Spanish")
                                activity_frame.get_by_role("button", name="Browse shared notes", exact=True).click()
                                expect(activity_frame.locator(".card-link")).to_have_count(6)
                                activity_frame.get_by_role("button", name="Language lab", exact=True).click()
                                activity_frame.locator("#lab-vocabulary").evaluate("el => el.open = true")
                                activity_frame.get_by_role("button", name="View deck progress", exact=True).click()
                                expect(activity_frame.locator("#status")).to_contain_text("6 cards")
                                self.assertTrue(activity_frame.locator("body").evaluate("() => document.documentElement.scrollWidth <= innerWidth"))
                            finally:
                                page.close()
                finally:
                    browser.close()
