"""Trusted audio status views use only bounded read-only progress access."""

from dataclasses import replace
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from starlette.requests import Request

from anki_builder_app.audio_refresh.models import AudioRefreshCounts
from anki_builder_app.interfaces.web.admin import audio_refresh
from tests.helpers.audio_refresh import audio_job


class ReadOnlyJobs:
    """Deliberately has no writer, Anki, audio-generation or queue-claim API."""
    def __init__(self, jobs):
        self.jobs = jobs
        self.queries = []

    def list_jobs(self, **filters):
        self.queries.append(filters)
        return tuple(self.jobs)

    def get_job(self, job_id):
        self.queries.append(job_id)
        return next((job for job in self.jobs if job.id == job_id), None)


class AudioRefreshAdminTests(unittest.TestCase):
    def setUp(self):
        self.reader = ReadOnlyJobs([audio_job()])
        self.dependencies = SimpleNamespace(
            audio_refresh=self.reader,
            web_config=SimpleNamespace(session_cookie_name="operator"),
        )
        self.patch = patch.object(audio_refresh, "web_dependencies", return_value=self.dependencies)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_list_is_bounded_filtered_and_does_not_expose_private_worker_fields(self):
        self.reader.jobs = [audio_job(id=f"job-{i}") for i in range(26)]
        response = audio_refresh.audio_refresh_status(_request(), state="running", app_user_id="17", offset=25)
        payload = json.loads(response.body)
        self.assertEqual(len(payload["jobs"]), 25)
        self.assertTrue(payload["has_next"])
        self.assertEqual(self.reader.queries, [{"limit": 26, "offset": 25, "state": "running", "app_user_id": 17}])
        self.assertEqual(response.headers["cache-control"], "no-store")
        for forbidden in ("lease", "token", "account_id", "runtime_id", "anki_profile_name", "reason_code"):
            self.assertNotIn(forbidden, response.body.decode())

    def test_invalid_filters_are_rejected_before_database_read(self):
        for filters in ({"state": "private error"}, {"app_user_id": "-1"}, {"app_user_id": "0"},
                        {"app_user_id": "1e10"}, {"offset": -1}, {"offset": 10001}):
            with self.subTest(filters=filters), self.assertRaises(HTTPException) as caught:
                audio_refresh.audio_refresh_status(_request(), **filters)
            self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(self.reader.queries, [])

    def test_all_views_require_existing_trusted_session_before_read(self):
        for route, args in (
            (audio_refresh.audio_refresh_page, ()),
            (audio_refresh.audio_refresh_status, ()),
            (audio_refresh.audio_refresh_detail, ("refresh-one",)),
            (audio_refresh.audio_refresh_detail_status, ("refresh-one",)),
        ):
            with self.subTest(route=route.__name__), self.assertRaises(HTTPException) as caught:
                route(_request(session=False), *args)
            self.assertEqual(caught.exception.status_code, 403)
        self.assertEqual(self.reader.queries, [])

    def test_detail_uses_fixed_reason_labels_and_distinguishes_sync_from_audio(self):
        self.reader.jobs = [audio_job(
            state="completed", generation_state="completed", sync_state="media_pending",
            reason_code="unrecognized_internal_reason", processed_notes=4, total_notes=4,
            counts=AudioRefreshCounts(updated=2, current=1, preserved=3, failed=0),
        )]
        response = audio_refresh.audio_refresh_detail_status(_request(), "refresh-one")
        job = json.loads(response.body)["job"]
        self.assertEqual(job["notes"], "4 / 4")
        self.assertEqual(job["clips"], "2 updated · 1 current · 3 preserved · 0 failed")
        self.assertIn("Audio upload pending", job["sync"])
        self.assertTrue(job["active"])
        self.assertNotIn("unrecognized_internal_reason", response.body.decode())
        self.assertEqual(self.reader.queries, ["refresh-one"])

    def test_unknown_job_is_not_found_and_routes_offer_no_mutations(self):
        with self.assertRaises(HTTPException) as caught:
            audio_refresh.audio_refresh_detail_status(_request(), "missing")
        self.assertEqual(caught.exception.status_code, 404)
        self.assertTrue(all(route.methods == {"GET"} for route in audio_refresh.router.routes))

    def test_templates_render_progress_filters_navigation_and_escape_deck_text(self):
        job = audio_job()
        self.reader.jobs = [replace(job, snapshot=replace(job.snapshot, deck_name='<img src=x onerror="alert(1)">'))]
        def context(request, dependencies, **extra):
            return {"request": request, **extra}
        with patch.object(audio_refresh, "admin_page_context", side_effect=context):
            listing = audio_refresh.audio_refresh_page(_request())
            detail = audio_refresh.audio_refresh_detail(_request(), job.id)
        for response in (listing, detail):
            rendered = response.body.decode()
            self.assertIn("&lt;img", rendered)
            self.assertNotIn('<img src=x', rendered)
            self.assertIn("/static/audio_refresh.js", rendered)
            self.assertIn('role="status"', rendered)
            self.assertNotIn('method="post"', rendered)
            self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn('method="get"', listing.body.decode())
        self.assertIn('aria-label="Audio update jobs"', listing.body.decode())
        self.assertIn("View audio progress", detail.body.decode())


def _request(*, session=True):
    request = Request({"type": "http", "method": "GET", "path": "/admin/audio-refresh", "query_string": b"", "headers": []})
    if session:
        request.state.web_session_id = "trusted-test-session"
    return request
