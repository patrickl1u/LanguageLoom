"""Tests for web synchronizer-token validation."""

from __future__ import annotations

import unittest
import re
from pathlib import Path
from urllib.parse import urlencode

from fastapi import HTTPException
from starlette.requests import Request

from anki_builder_app.interfaces.web.csrf import require_csrf_token
from anki_builder_app.interfaces.web.routes import router

from tests.helpers.web_routes import (
    _composed_routes,
)


class CsrfProtectionTests(unittest.IsolatedAsyncioTestCase):
    def test_every_post_route_and_form_declares_csrf_protection(self) -> None:
        unprotected_routes = [
            route.path
            for route in _composed_routes(router)
            if "POST" in (getattr(route, "methods", None) or set())
            and not any(
                dependency.dependency is require_csrf_token
                for dependency in getattr(route, "dependencies", [])
            )
        ]
        templates_dir = (
            Path(__file__).parents[4]
            / "anki_builder_app"
            / "interfaces"
            / "web"
            / "templates"
        )
        unprotected_forms: list[str] = []
        for template in templates_dir.glob("*.html"):
            text = template.read_text(encoding="utf-8")
            forms = re.findall(
                r'<form\b(?=[^>]*method="post")[^>]*>.*?</form>',
                text,
                flags=re.IGNORECASE | re.DOTALL,
            )
            unprotected_forms.extend(
                template.name
                for form in forms
                if 'include "_csrf_input.html"' not in form
            )

        self.assertEqual(unprotected_routes, [])
        self.assertEqual(unprotected_forms, [])

    async def test_accepts_matching_header_token(self) -> None:
        request = _request(headers={"x-csrf-token": "session-token"})
        request.state.web_csrf_token = "session-token"

        await require_csrf_token(request)

    async def test_accepts_matching_form_token(self) -> None:
        request = _request(form={"_csrf_token": "session-token", "value": "kept"})
        request.state.web_csrf_token = "session-token"

        await require_csrf_token(request)

        form = await request.form()
        self.assertEqual(form["value"], "kept")

    async def test_multipart_upload_remains_available_after_validation(self) -> None:
        boundary = "csrf-test-boundary"
        body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="_csrf_token"\r\n\r\n'
            "session-token\r\n"
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="settings"; filename="settings.json"\r\n'
            "Content-Type: application/json\r\n\r\n"
            "{}\r\n"
            f"--{boundary}--\r\n"
        ).encode("ascii")
        request = _request(
            body=body,
            content_type=f"multipart/form-data; boundary={boundary}",
        )
        request.state.web_csrf_token = "session-token"

        await require_csrf_token(request)

        form = await request.form()
        self.assertEqual(form["settings"].filename, "settings.json")
        await form["settings"].close()

    async def test_rejects_missing_and_forged_tokens(self) -> None:
        missing = _request()
        missing.state.web_csrf_token = "session-token"
        forged = _request(headers={"x-csrf-token": "forged"})
        forged.state.web_csrf_token = "session-token"

        with self.assertRaisesRegex(HTTPException, "invalid CSRF token") as missing_error:
            await require_csrf_token(missing)
        with self.assertRaisesRegex(HTTPException, "invalid CSRF token") as forged_error:
            await require_csrf_token(forged)

        self.assertEqual(missing_error.exception.status_code, 403)
        self.assertEqual(forged_error.exception.status_code, 403)

    async def test_rejects_request_without_server_session_token(self) -> None:
        request = _request(headers={"x-csrf-token": "submitted"})

        with self.assertRaisesRegex(HTTPException, "missing server-side CSRF token") as error:
            await require_csrf_token(request)

        self.assertEqual(error.exception.status_code, 403)


def _request(
    *,
    headers: dict[str, str] | None = None,
    form: dict[str, str] | None = None,
    body: bytes | None = None,
    content_type: str = "",
) -> Request:
    request_body = body if body is not None else urlencode(form or {}).encode("ascii")
    raw_headers = [
        (name.lower().encode("ascii"), value.encode("ascii"))
        for name, value in (headers or {}).items()
    ]
    if form is not None:
        raw_headers.append((b"content-type", b"application/x-www-form-urlencoded"))
    elif content_type:
        raw_headers.append((b"content-type", content_type.encode("ascii")))
    if request_body:
        raw_headers.append((b"content-length", str(len(request_body)).encode("ascii")))
    delivered = False

    async def receive() -> dict[str, object]:
        nonlocal delivered
        if delivered:
            return {"type": "http.request", "body": b"", "more_body": False}
        delivered = True
        return {"type": "http.request", "body": request_body, "more_body": False}

    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/action",
            "query_string": b"",
            "headers": raw_headers,
        },
        receive,
    )


if __name__ == "__main__":
    unittest.main()
