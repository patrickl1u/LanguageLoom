"""Read-only trusted administration views of persisted audio refresh jobs."""

from __future__ import annotations

from urllib.parse import quote, urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from anki_builder_app.audio.voices import voice_preset
from anki_builder_app.audio_refresh.models import ACTIVE_REFRESH_STATES, AudioRefreshJob
from anki_builder_app.interfaces.audio_refresh_presentation import (
    GENERATION_LABELS, STATE_LABELS, SYNC_LABELS, wait_reason,
)

from ..dependencies import WebRequestDependencies, web_dependencies
from ..page_context import admin_page_context
from ..session import administration_actor
from ..templating import templates


router = APIRouter()
PAGE_SIZE = 25
_NO_STORE = {"cache-control": "no-store"}


def _dependencies(request: Request) -> WebRequestDependencies:
    dependencies = web_dependencies(request)
    try:
        administration_actor(request, dependencies.web_config)
    except ValueError as error:
        raise HTTPException(status_code=403, detail="A trusted browser session is required.") from error
    return dependencies


def _filters(state: str, app_user_id: str, offset: int) -> tuple[str | None, int | None]:
    if state and state not in STATE_LABELS:
        raise HTTPException(status_code=400, detail="Choose a supported audio update state.")
    if offset < 0 or offset > 10000:
        raise HTTPException(status_code=400, detail="The requested page is unavailable.")
    if app_user_id and (not app_user_id.isascii() or not app_user_id.isdecimal() or len(app_user_id) > 18 or int(app_user_id) <= 0):
        raise HTTPException(status_code=400, detail="Enter a positive application user ID.")
    return state or None, int(app_user_id) if app_user_id else None


def job_row(job: AudioRefreshJob) -> dict[str, object]:
    """Expose the safe job DTO only, with fixed human-readable diagnostics."""
    return {
        "id": job.id,
        "url": f"/admin/audio-refresh/{quote(job.id, safe='')}",
        "app_user_id": job.snapshot.app_user_id,
        "profile_id": job.snapshot.profile_id,
        "deck_name": job.snapshot.deck_name,
        "voice": voice_preset(job.snapshot.voice_id, "zh").label,
        "settings_revision": job.snapshot.settings_revision,
        "state": job.state,
        "state_label": STATE_LABELS[job.state],
        "phase": GENERATION_LABELS[job.generation_state],
        "sync": SYNC_LABELS[job.sync_state],
        "reason": wait_reason(job),
        "notes": f"{job.processed_notes} / {job.total_notes if job.total_notes is not None else 'not counted yet'}",
        "clips": f"{job.counts.updated} updated · {job.counts.current} current · {job.counts.preserved} preserved · {job.counts.failed} failed",
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "active": job.state in ACTIVE_REFRESH_STATES or job.sync_state in {"pending", "media_pending"},
    }


def _list(
    dependencies: WebRequestDependencies, *, state: str, app_user_id: str, offset: int,
) -> tuple[list[dict[str, object]], bool]:
    state_filter, owner_filter = _filters(state, app_user_id, offset)
    jobs = dependencies.audio_refresh.list_jobs(
        limit=PAGE_SIZE + 1, offset=offset, state=state_filter, app_user_id=owner_filter,
    )
    return [job_row(job) for job in jobs[:PAGE_SIZE]], len(jobs) > PAGE_SIZE


def _query(state: str, app_user_id: str, offset: int) -> str:
    return urlencode({"state": state, "app_user_id": app_user_id, "offset": offset})


@router.get("/admin/audio-refresh", response_class=HTMLResponse)
def audio_refresh_page(
    request: Request, state: str = "", app_user_id: str = "", offset: int = 0,
) -> HTMLResponse:
    dependencies = _dependencies(request)
    jobs, has_next = _list(dependencies, state=state, app_user_id=app_user_id, offset=offset)
    return templates.TemplateResponse(
        request, "audio_refresh.html",
        admin_page_context(
            request, dependencies, jobs=jobs, states=STATE_LABELS,
            state_filter=state, owner_filter=app_user_id,
            has_next=has_next and offset < 10000,
            status_url="/admin/audio-refresh/status?" + _query(state, app_user_id, offset),
            previous_url=("/admin/audio-refresh?" + _query(state, app_user_id, max(0, offset - PAGE_SIZE))) if offset else "",
            next_url="/admin/audio-refresh?" + _query(state, app_user_id, offset + PAGE_SIZE),
        ), headers=_NO_STORE,
    )


@router.get("/admin/audio-refresh/status")
def audio_refresh_status(
    request: Request, state: str = "", app_user_id: str = "", offset: int = 0,
) -> JSONResponse:
    jobs, has_next = _list(_dependencies(request), state=state, app_user_id=app_user_id, offset=offset)
    return JSONResponse({"jobs": jobs, "has_next": has_next and offset < 10000}, headers=_NO_STORE)


def _job(dependencies: WebRequestDependencies, job_id: str) -> AudioRefreshJob:
    if not job_id or len(job_id) > 80:
        raise HTTPException(status_code=404, detail="Audio update not found.")
    job = dependencies.audio_refresh.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Audio update not found.")
    return job


@router.get("/admin/audio-refresh/{job_id}", response_class=HTMLResponse)
def audio_refresh_detail(request: Request, job_id: str) -> HTMLResponse:
    dependencies = _dependencies(request)
    row = job_row(_job(dependencies, job_id))
    return templates.TemplateResponse(
        request, "audio_refresh_detail.html",
        admin_page_context(request, dependencies, job=row, status_url=str(row["url"]) + "/status"),
        headers=_NO_STORE,
    )


@router.get("/admin/audio-refresh/{job_id}/status")
def audio_refresh_detail_status(request: Request, job_id: str) -> JSONResponse:
    row = job_row(_job(_dependencies(request), job_id))
    return JSONResponse({"job": row}, headers=_NO_STORE)
