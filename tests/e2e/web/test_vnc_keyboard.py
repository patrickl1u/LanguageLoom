"""Connected VNC keyboard layout with deterministic browser viewport events."""

from __future__ import annotations

import os
from pathlib import Path
import unittest

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from tests.helpers.web_server import RunningWebServer

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:  # pragma: no cover - optional outside browser CI
    expect = None
    sync_playwright = None


_PAGE = """<!doctype html>
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/style.css">
<script type="module" src="/static/anki_registration_vnc.js"></script>
<main><div style="height:700px">Setup instructions</div><section class="panel stack">
<div id="registration-vnc-screen" class="vnc-screen" data-vnc-ws="/test-vnc"></div>
<button id="finish">Save AnkiWeb Login and Start Sync</button>
</section><div style="height:700px">Setup footer</div></main>
"""

# The external RFB port is fake; controller, keysyms and stylesheet are real.
_RFB = """
export default class RFB extends EventTarget {
    constructor(screen) {
        super();
        window.testConnections = (window.testConnections || 0) + 1;
        window.testRfb = this;
        window.testSent = [];
        window.testScreen = screen;
        const display = document.createElement('div');
        display.tabIndex = 0;
        display.textContent = 'AnkiWeb Login — synthetic remote display';
        display.addEventListener('click', () => display.focus({preventScroll: true}));
        screen.append(display);
        queueMicrotask(() => this.dispatchEvent(new Event('connect')));
    }
    sendKey(keysym, code) { window.testSent.push({keysym, code}); }
    disconnect() { this.dispatchEvent(new Event('disconnect')); }
}
"""

_VIEWPORT = """() => {
    window.testViewport = Object.assign(new EventTarget(), {
        width: innerWidth, height: innerHeight, offsetLeft: 0, offsetTop: 0, scale: 1,
    });
    Object.defineProperty(window, 'visualViewport', {value: window.testViewport});
}"""


class VncKeyboardE2ETests(unittest.TestCase):
    browser_name = "chromium"

    @classmethod
    def setUpClass(cls) -> None:
        if sync_playwright is None:
            cls._unavailable("playwright is not installed")
        cls._playwright = sync_playwright().start()
        try:
            cls._browser = getattr(cls._playwright, cls.browser_name).launch()
        except Exception as exc:
            cls._playwright.stop()
            cls._unavailable(f"Playwright {cls.browser_name} is unavailable: {exc}")
        cls.addClassCleanup(cls._playwright.stop)
        cls.addClassCleanup(cls._browser.close)
        app = FastAPI()
        app.mount("/static", StaticFiles(directory="anki_builder_app/interfaces/web/static"))

        @app.get("/")
        def page() -> HTMLResponse:
            return HTMLResponse(_PAGE)

        cls._server = RunningWebServer(app)
        cls._server.start()
        cls.addClassCleanup(cls._server.close)

    @classmethod
    def _unavailable(cls, message: str) -> None:
        if os.environ.get("ANKI_BUILDER_REQUIRE_BROWSER_E2E", "").lower() in {
            "true", "1", "yes", "on",
        }:
            raise RuntimeError(message)
        raise unittest.SkipTest(message)

    def setUp(self) -> None:
        self.context = self._browser.new_context(viewport={"width": 390, "height": 844})
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page_errors: list[str] = []
        self.page.on("pageerror", lambda error: self.page_errors.append(str(error)))
        self.page.route("**/vendor/novnc/core/rfb.js", lambda route: route.fulfill(
            content_type="text/javascript", body=_RFB,
        ))
        self.page.goto(self._server.base_url)
        expect(self.page.get_by_role("button", name="Open keyboard")).to_be_enabled()
        self.page.evaluate(_VIEWPORT)

    def tearDown(self) -> None:
        self.assertEqual(self.page_errors, [])

    def _open(self) -> None:
        self.page.get_by_role("button", name="Open keyboard").click()
        expect(self.page.get_by_role("dialog", name="Anki keyboard")).to_be_visible()
        expect(self.page.get_by_label("Keyboard input", exact=True)).to_be_focused()

    def _viewport(self, **values: float) -> None:
        self.page.evaluate("""async values => {
            Object.assign(window.testViewport, values);
            window.testViewport.dispatchEvent(new Event('resize'));
            window.testViewport.dispatchEvent(new Event('scroll'));
            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        }""", values)

    def _assert_fits(self) -> None:
        bounds = self.page.evaluate("""() => {
            const screen = document.querySelector('.vnc-screen').getBoundingClientRect();
            const keyboard = document.querySelector('.vnc-keyboard').getBoundingClientRect();
            const input = document.querySelector('.vnc-keyboard-input input');
            const viewport = window.testViewport;
            return {screen: screen.toJSON(), keyboard: keyboard.toJSON(),
                top: viewport.offsetTop, bottom: viewport.offsetTop + viewport.height,
                left: viewport.offsetLeft, right: viewport.offsetLeft + viewport.width,
                font: parseFloat(getComputedStyle(input).fontSize)};
        }""")
        screen, keyboard = bounds["screen"], bounds["keyboard"]
        self.assertGreaterEqual(screen["height"], 140)
        self.assertGreaterEqual(screen["top"], bounds["top"] - 1)
        self.assertLessEqual(screen["bottom"], keyboard["top"])
        self.assertLessEqual(keyboard["bottom"], bounds["bottom"] + 1)
        self.assertLessEqual(keyboard["height"], 150)
        self.assertGreaterEqual(keyboard["left"], bounds["left"] - 1)
        self.assertLessEqual(keyboard["right"], bounds["right"] + 1)
        self.assertGreaterEqual(bounds["font"], 16)

    def test_keyboard_shrink_and_offset_keep_remote_display_above_compact_controls(self) -> None:
        self._open()
        self._viewport(height=400, offsetTop=160)
        self._assert_fits()
        self.page.get_by_label("Keyboard input", exact=True).fill("user@example.test")
        expect(self.page.get_by_label("Keyboard input", exact=True)).to_have_value("")
        self._assert_fits()
        screenshot_dir = os.environ.get("ANKI_BUILDER_E2E_SCREENSHOT_DIR")
        if screenshot_dir:
            destination = Path(screenshot_dir)
            destination.mkdir(parents=True, exist_ok=True)
            self.page.screenshot(path=str(destination / "vnc-keyboard-focused-mobile.png"))
        self._viewport(width=740, height=320, offsetTop=0)
        self._assert_fits()
        # Native keyboard dismissal and remote-screen focus do not close the view.
        self._viewport(height=740)
        self.page.get_by_text("AnkiWeb Login — synthetic remote display").click()
        expect(self.page.get_by_role("dialog")).to_be_visible()
        self.page.get_by_label("Keyboard input", exact=True).click()
        self._viewport(height=400)
        self._assert_fits()
        self.assertEqual(self.page.evaluate("window.testConnections"), 1)

    def test_closing_restores_page_screen_and_scroll_without_reconnecting(self) -> None:
        self.page.get_by_role("button", name="Open keyboard").scroll_into_view_if_needed()
        before = self.page.evaluate("scrollY")
        self._open()
        self._viewport(height=400, offsetTop=160)
        self.page.get_by_role("button", name="Close keyboard").click()
        expect(self.page.get_by_role("dialog")).not_to_be_visible()
        expect(self.page.get_by_role("button", name="Open keyboard")).to_be_focused()
        self.assertAlmostEqual(self.page.evaluate("scrollY"), before, delta=1)
        self.assertTrue(self.page.evaluate("""() =>
            document.querySelector('main .vnc-screen') === window.testScreen"""))
        self._viewport(height=844, offsetTop=0)
        self._open()
        self.page.get_by_role("button", name="Close keyboard").click()
        self.page.locator("#finish").click()
        self.assertEqual(self.page.evaluate("window.testConnections"), 1)
        self.assertEqual(self.page.evaluate("document.body.style.overflow"), "")

    def test_text_composition_paste_and_navigation_keep_existing_forwarding(self) -> None:
        self._open()
        capture = self.page.get_by_label("Keyboard input", exact=True)
        capture.fill("A猫")
        capture.evaluate("""input => {
            input.dispatchEvent(new CompositionEvent('compositionstart', {bubbles: true}));
            input.value = 'あ';
            input.dispatchEvent(new InputEvent('input', {bubbles: true, isComposing: true}));
        }""")
        self.assertEqual(len(self.page.evaluate("window.testSent")), 2)
        capture.evaluate("""input => input.dispatchEvent(
            new CompositionEvent('compositionend', {bubbles: true, data: 'あ'}))""")
        capture.evaluate("""input => {
            input.value = 'hi';
            input.dispatchEvent(new InputEvent('input', {bubbles: true, inputType: 'insertFromPaste'}));
        }""")
        self.page.get_by_role("button", name="Tab", exact=True).click()
        capture.press("Backspace")
        capture.press("Enter")
        self.page.get_by_role("button", name="Escape", exact=True).click()
        expect(self.page.get_by_role("dialog")).to_be_visible()
        self.assertEqual(self.page.evaluate("window.testSent"), [
            {"keysym": ord("A"), "code": ""},
            {"keysym": 0x01000000 | ord("猫"), "code": ""},
            {"keysym": 0x01000000 | ord("あ"), "code": ""},
            {"keysym": ord("h"), "code": ""}, {"keysym": ord("i"), "code": ""},
            {"keysym": 0xFF09, "code": "Tab"}, {"keysym": 0xFF08, "code": "Backspace"},
            {"keysym": 0xFF0D, "code": "Enter"}, {"keysym": 0xFF1B, "code": "Escape"},
        ])
        expect(capture).to_have_value("")

    def test_disconnect_and_security_failure_exit_and_clear_composition(self) -> None:
        for event in ("disconnect", "securityfailure"):
            with self.subTest(event=event):
                self._open()
                capture = self.page.get_by_label("Keyboard input", exact=True)
                capture.evaluate("""input => {
                    input.dispatchEvent(new CompositionEvent('compositionstart'));
                    input.value = 'unfinished';
                }""")
                self.page.evaluate("event => window.testRfb.dispatchEvent(new Event(event))", event)
                expect(self.page.get_by_role("dialog")).not_to_be_visible()
                expect(self.page.get_by_role("button", name="Open keyboard")).to_be_disabled()
                self.assertEqual(capture.input_value(), "")
                self.assertEqual(self.page.evaluate("document.body.style.overflow"), "")
                self._viewport(height=400, offsetTop=160)
                self.page.evaluate("window.testRfb.dispatchEvent(new Event('connect'))")
                self._open()
                capture.fill("x")
                self.assertEqual(self.page.evaluate("window.testSent.at(-1).keysym"), ord("x"))
                self.page.get_by_role("button", name="Close keyboard").click()

    def test_pinch_zoom_keeps_layout_until_scale_returns_to_one(self) -> None:
        self._open()
        self._viewport(height=400)
        before = self.page.get_by_role("dialog").bounding_box()
        self._viewport(scale=2, width=195, height=200, offsetTop=50)
        self.assertEqual(self.page.get_by_role("dialog").bounding_box(), before)
        self._viewport(scale=1, width=390, height=400, offsetTop=160)
        self._assert_fits()

    def test_keyboard_navigation_can_exit_without_sending_local_keys_to_anki(self) -> None:
        self._open()
        capture = self.page.get_by_label("Keyboard input", exact=True)
        capture.press("Tab")
        expect(self.page.get_by_role("button", name="Tab", exact=True)).to_be_focused()
        capture.focus()
        capture.press("Shift+Tab")
        close = self.page.get_by_role("button", name="Close keyboard")
        expect(close).to_be_focused()
        close.press("Enter")
        expect(self.page.get_by_role("dialog")).not_to_be_visible()
        self._open()
        capture.press("Escape")
        expect(self.page.get_by_role("dialog")).not_to_be_visible()
        self.assertEqual(self.page.evaluate("window.testSent"), [])

    def test_opening_while_zoomed_initializes_current_viewport_even_after_reopen(self) -> None:
        for reopen in (False, True):
            with self.subTest(reopen=reopen):
                if reopen:
                    self._viewport(scale=1, width=390, height=844, offsetLeft=0, offsetTop=0)
                    self._open()
                    self._viewport(height=400, offsetTop=160)
                    self.page.get_by_role("button", name="Close keyboard").click()
                self._viewport(scale=2, width=195, height=240, offsetLeft=10, offsetTop=20)
                self._open()
                dialog = self.page.get_by_role("dialog")
                expected = {"x": 10, "y": 20, "width": 195, "height": 240}
                self.assertEqual(dialog.bounding_box(), expected)
                input_box = self.page.get_by_label("Keyboard input", exact=True).bounding_box()
                close_box = self.page.get_by_role("button", name="Close keyboard").bounding_box()
                self.assertGreater(input_box["width"], 40)
                self.assertLessEqual(input_box["x"] + input_box["width"], close_box["x"])
                self.assertLessEqual(close_box["x"] + close_box["width"], 205)
                self.assertLessEqual(close_box["y"] + close_box["height"], 260)
                self._viewport(scale=3, width=130, height=160, offsetTop=40)
                self.assertEqual(dialog.bounding_box(), expected)
                self._viewport(scale=1, width=390, height=400, offsetLeft=0, offsetTop=0)
                self._assert_fits()
                self.page.get_by_role("button", name="Close keyboard").click()

    def test_touch_landscape_opens_focused_view_and_local_cancel_restores_setup(self) -> None:
        context = self._browser.new_context(
            viewport={"width": 844, "height": 390}, has_touch=True, is_mobile=True,
        )
        self.addCleanup(context.close)
        page = context.new_page()
        page.route("**/vendor/novnc/core/rfb.js", lambda route: route.fulfill(
            content_type="text/javascript", body=_RFB,
        ))
        page.goto(self._server.base_url)
        page.get_by_role("button", name="Open keyboard").click()
        expect(page.get_by_role("dialog", name="Anki keyboard")).to_be_visible()
        # Esc in the capture input remains a remote key. Outside it, normal
        # dialog cancellation provides a keyboard-accessible local exit.
        page.get_by_role("button", name="Close keyboard").focus()
        page.keyboard.press("Escape")
        expect(page.get_by_role("dialog")).not_to_be_visible()
        expect(page.get_by_role("button", name="Open keyboard")).to_be_focused()

    def test_registration_timeout_closes_focused_view_before_reload(self) -> None:
        self.page.clock.install()
        self.page.route(self._server.base_url + "/", lambda route: route.fulfill(
            content_type="text/html", body=_PAGE.replace(
                'data-vnc-ws="/test-vnc"',
                'data-vnc-ws="/test-vnc" data-vnc-timeout-seconds="60"',
            ),
        ))
        self.page.reload()
        self._open()
        self.page.clock.run_for(59750)
        expect(self.page.get_by_role("dialog")).not_to_be_visible()
        expect(self.page.get_by_role("button", name="Open keyboard")).to_be_disabled()
        expect(self.page.locator("[data-vnc-status]")).to_contain_text("timed out")
        self.assertEqual(self.page.evaluate("document.body.style.overflow"), "")

    def test_pagehide_cancels_pending_viewport_update_and_restores_page(self) -> None:
        self._open()
        self.page.evaluate("""async () => {
            window.testViewport.dispatchEvent(new Event('resize'));
            window.dispatchEvent(new Event('pagehide'));
            await new Promise(resolve => requestAnimationFrame(resolve));
        }""")
        expect(self.page.get_by_role("dialog")).not_to_be_visible()
        self.assertEqual(self.page.evaluate("document.body.style.overflow"), "")
        self.assertEqual(self.page.evaluate("document.documentElement.style.overflow"), "")

    def test_desktop_stays_inline_and_missing_visual_viewport_still_opens(self) -> None:
        self.page.set_viewport_size({"width": 1280, "height": 900})
        self.page.get_by_role("button", name="Open keyboard").click()
        expect(self.page.get_by_role("dialog")).not_to_be_visible()
        self.page.get_by_label("Keyboard input", exact=True).fill("desktop")
        self.assertEqual(len(self.page.evaluate("window.testSent")), 7)
        self.page.get_by_role("button", name="Close keyboard").click()
        self.page.set_viewport_size({"width": 390, "height": 844})
        self.page.evaluate("Object.defineProperty(window, 'visualViewport', {value: null})")
        self._open()
        self.page.set_viewport_size({"width": 390, "height": 400})
        expect(self.page.get_by_role("dialog")).to_have_css("height", "400px")
