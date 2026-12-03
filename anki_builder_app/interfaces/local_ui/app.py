"""Loopback-only browser boundary; no production bootstrap or Discord imports."""

import asyncio
import hashlib
import mimetypes
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from anki_builder_app.external.calls import ExternalCallError

from .collection import ActivityCollections, LocalCollection
from anki_builder_app.interfaces.web.profile_settings_api import ProfileSettingsBinding, settings_router
from .activity import ActivityService, ProxyVerifier
from .connected_decks import ConnectedDecksClient
from anki_builder_app.interfaces.activity_study import LinkedReviewInput


if TYPE_CHECKING:
    from anki_builder_app.libs.tts.service import TtsServiceClient


SPEECH_VOICES = {
    "zh": "zh-CN-YunxiNeural",
    "ja": "ja-JP-NanamiNeural",
    "en": "en-US-AriaNeural",
}


class SpeechInput(BaseModel):
    language: Literal["zh", "ja", "en", "wuu"]
    text: str = Field(min_length=1, max_length=500)


class DeckInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class LanguageSetInput(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    sample: str = Field(max_length=32)
    languages: list[str] = Field(min_length=2, max_length=5)


class LanguageInput(BaseModel):
    language: str = Field(min_length=2, max_length=2)


class LessonInput(BaseModel):
    language: Literal["es", "en", "zh", "ja", "fr", "wuu"]
    cumulative: bool = True


class ReviewInput(BaseModel):
    token: str = Field(min_length=1, max_length=100)


class AnswerInput(ReviewInput):
    rating: int = Field(ge=1, le=4)


class EditInput(BaseModel):
    token: str
    fields: dict[str, str]
    tags: list[str]


class SelectionInput(BaseModel):
    selected: dict[str, str] = Field(min_length=1, max_length=200)
    deck_id: str = ""
    confirmed_note_ids: list[str] = Field(default_factory=list)
    suspended: bool = True


class AddInput(BaseModel):
    deck_id: str
    note_type: str
    fields: dict[str, str]
    tags: list[str] = Field(default_factory=list)


class UndoInput(BaseModel):
    step: int


class OptionsInput(BaseModel):
    token: str
    new_per_day: int = Field(ge=0, le=9999)
    reviews_per_day: int = Field(ge=0, le=9999)


class AuthorizationInput(BaseModel):
    code: str = Field(min_length=1, max_length=4096)
    challenge: str = Field(min_length=1, max_length=128)
    state: str = Field(min_length=1, max_length=128)


def create_app(collection: LocalCollection, *, allowed_hosts: tuple[str, ...] = (
    "127.0.0.1", "localhost", "testserver",
), activity: ActivityService | None = None,
    profile_settings: ProfileSettingsBinding | None = None,
    speech: "TtsServiceClient | None" = None,
    shanghainese_speech: "TtsServiceClient | None" = None,
    activity_collections: ActivityCollections | None = None,
    connected_decks: ConnectedDecksClient | None = None,
) -> FastAPI:
    if (speech is not None or shanghainese_speech is not None) and (activity is None or activity.oauth is None):
        raise ValueError("Remote Activity speech requires Discord OAuth sign-in.")
    if activity_collections is not None and (activity is None or activity.oauth is None or profile_settings is not None):
        raise ValueError("Personal Activity collections require Discord OAuth and separate profile settings.")
    if connected_decks is not None and (activity is None or activity.oauth is None):
        raise ValueError("Connected decks require Discord OAuth.")
    read_only = activity_collections is None or connected_decks is None
    speech_lock = asyncio.Lock()
    speech_languages = list(SPEECH_VOICES) if speech else []
    if shanghainese_speech:
        speech_languages.append("wuu")
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="local-anki")
    csrf_token = secrets.token_urlsafe(32)
    verifier = ProxyVerifier(activity.config.public_key) if activity else None

    async def run(method: Any, *args: Any) -> Any:
        return await asyncio.get_running_loop().run_in_executor(executor, partial(method, *args))

    async def collection_call(request: Request) -> Callable[..., Awaitable[Any]]:
        if activity and activity_collections and (
            request.method == "POST" or request.scope["path"].startswith("/api/review/")
        ):
            if connected_decks is None:
                raise HTTPException(503, "Linked Anki account verification is unavailable.")
            session = activity.session(request.headers.get("authorization", ""))
            if session is None:
                raise HTTPException(401, "Reopen the Activity to refresh your Discord sign-in.")
            linked = await connected_decks.read(session.access_token, access_only=True)
            if linked["state"] != "ready":
                raise HTTPException(403, "Link your Anki account with /setup to save cards and record reviews.")

        def invoke(method: Callable[..., Any], args: tuple[Any, ...]) -> Any:
            owner = activity_collections.get(request.state.activity_user["id"]) if activity_collections else collection
            return method(owner, *args)

        async def call(method: Callable[..., Any], *args: Any) -> Any:
            return await run(invoke, method, args)

        return call

    CollectionCall = Annotated[Callable[..., Awaitable[Any]], Depends(collection_call)]

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            if activity_collections is None:
                await run(collection.open)
            yield
        finally:
            if activity_collections is not None:
                await run(activity_collections.close)
            else:
                await run(collection.close)
            executor.shutdown(wait=True)
            if activity:
                await activity.close()
            if connected_decks:
                await connected_decks.close()

    app = FastAPI(title="Anki Builder Local", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.include_router(settings_router(profile_settings))
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(allowed_hosts))

    @app.middleware("http")
    async def protect(request: Request, call_next: Any) -> Any:
        launch = None
        if activity:
            path = request.scope["path"]
            for prefix in ("/.proxy/app/ui", "/.proxy", "/app/ui"):
                if path == prefix or path.startswith(prefix + "/"):
                    request.scope["path"] = path[len(prefix):] or "/"
                    break
            path = request.scope["path"]
            static = path.startswith("/static/") or path == "/theme.css"
            signed = verifier is not None and verifier.verify(request.headers)
            supplied = any(name in request.headers for name in (
                "x-signature-ed25519", "x-signature-timestamp", "x-discord-proxy-payload"))
            admitted = activity.has_launch(request.headers.get("x-activity-launch", "")) or activity.has_launch(
                request.cookies.get("__Secure-activity-launch", ""))
            if not static and not signed and (supplied or not admitted):
                return JSONResponse({"detail": "Open this Activity through Discord's authenticated proxy."}, status_code=401,
                                    headers={"Cache-Control": "no-store"})
            if signed and path == "/":
                launch = activity.launch(request.headers)
                request.state.activity_launch = launch[0]
            if request.method not in {"GET", "HEAD"}:
                if read_only and path != "/api/activity/token" and not (
                    (speech or shanghainese_speech) and path == "/api/speech"
                ):
                    return JSONResponse({"detail": "This Activity is available for preview only."}, status_code=403)
                if request.headers.get("origin") not in {activity.config.proxy_origin, activity.config.public_origin}:
                    return JSONResponse({"detail": "Open authorization inside the Activity."}, status_code=403)
            if activity.oauth and path.startswith("/api/") and not path.startswith("/api/activity/"):
                user = activity.user(request.headers.get("authorization", ""))
                if not user:
                    return JSONResponse({"detail": "Sign in through Discord to open your collection."}, status_code=401)
                request.state.activity_user = user
        elif request.method not in {"GET", "HEAD"} and not secrets.compare_digest(
            request.headers.get("x-local-token", ""), csrf_token
        ):
            return JSONResponse({"detail": "Refresh this local session before saving."}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        if activity and launch:
            token, duration = launch
            response.headers.append("Set-Cookie", (
                f"__Secure-activity-launch={token}; Max-Age={duration}; Path=/; "
                f"Domain={activity.config.client_id}.discordsays.com; Secure; HttpOnly; SameSite=None; Partitioned"
            ))
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' blob:; media-src blob:; frame-src 'self'; frame-ancestors " + (activity.config.frame_ancestors if activity else "'none'") +
            "; object-src 'none'; base-uri 'none'"
        )
        return response

    @app.exception_handler(ValueError)
    async def invalid_action(request: Request, error: ValueError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=409)

    assets = Path(__file__).with_name("static")
    theme_path = assets.parents[1] / "web" / "static" / "style.css"
    profile_script = theme_path.with_name("profile-settings.js")
    profile_template = theme_path.parents[1] / "templates" / "_profile_settings.html"
    digest = hashlib.sha256()
    for path in sorted(path for path in assets.rglob("*") if path.is_file()):
        digest.update(str(path.relative_to(assets)).encode())
        digest.update(path.read_bytes())
    digest.update(theme_path.read_bytes())
    digest.update(profile_script.read_bytes())
    digest.update(profile_template.read_bytes())
    revision = digest.hexdigest()[:16]

    @app.get("/theme.css")
    @app.get(f"/static/{revision}/theme.css")
    async def theme() -> FileResponse:
        return FileResponse(theme_path)

    @app.get("/static/profile-settings.js")
    @app.get(f"/static/{revision}/profile-settings.js")
    async def shared_profile_script() -> FileResponse:
        return FileResponse(profile_script)

    app.mount(f"/static/{revision}", StaticFiles(directory=assets), name="versioned-static")
    app.mount("/static", StaticFiles(directory=assets), name="static")

    @app.get("/")
    async def index(request: Request) -> Any:
        html = (assets / "index.html").read_text().replace('"/theme.css"', f'"/static/{revision}/theme.css"')
        html = html.replace("<!-- profile-settings-panel -->", profile_template.read_text())
        html = html.replace('"/static/local.css"', f'"/static/{revision}/local.css"')
        html = html.replace('"/static/app.js"', f'"/static/{revision}/app.js"')
        if activity:
            token = getattr(request.state, "activity_launch", "")
            html = html.replace("<!-- activity-launch -->", f'<meta name="activity-launch" content="{token}">')
        return HTMLResponse(html)

    @app.get("/api/session")
    async def session() -> dict[str, Any]:
        if activity:
            return {"host": "discord", "collection": "Synthetic Activity demo" if read_only else "Personal Anki collection"}
        return {"token": csrf_token, "host": "local", "collection": "Synthetic local collection",
                "speech_languages": speech_languages}

    @app.get("/api/activity/config")
    async def activity_config() -> Any:
        if not activity:
            return {"enabled": False}
        return {**activity.public_config(), "read_only": read_only, "speech_languages": speech_languages,
                "connected_decks": connected_decks is not None}

    if connected_decks is not None and activity is not None:
        def connected_deck_token(request: Request) -> str:
            session = activity.session(request.headers.get("authorization", ""))
            if session is None:
                raise HTTPException(401, "Sign in through Discord to open your connected decks.")
            return session.access_token

        @app.get("/api/activity/connected-decks")
        async def list_connected_decks(token: Annotated[str, Depends(connected_deck_token)]) -> dict:
            return await connected_decks.read(token)

        @app.get("/api/activity/connected-decks/{deck_id}")
        async def browse_connected_deck(
            token: Annotated[str, Depends(connected_deck_token)],
            deck_id: Annotated[int, PathParam(gt=0, le=2**63 - 1)],
            page: Annotated[int, Query(ge=1, le=2**31 - 1)] = 1,
        ) -> dict:
            return await connected_decks.read(token, deck_id=deck_id, page=page)

        @app.post("/api/activity/connected-decks/{deck_id}/study")
        async def study_connected_deck(
            token: Annotated[str, Depends(connected_deck_token)],
            deck_id: Annotated[int, PathParam(gt=0, le=2**63 - 1)],
            review: LinkedReviewInput,
        ) -> dict:
            result = await connected_decks.study(token, deck_id, review)
            if result["state"] == "setup_required":
                raise HTTPException(403, "Link your Anki account with /setup to study this deck.")
            if review.media:
                result["type"] = mimetypes.guess_type(review.media)[0] or "application/octet-stream"
            return result

    @app.post("/api/speech")
    async def synthesize(value: SpeechInput) -> Response:
        recorded = value.language == "wuu"
        client = shanghainese_speech if recorded else speech
        if client is None:
            raise HTTPException(404, "Remote audio is unavailable.")
        text = value.text.strip()
        if not text:
            raise HTTPException(422, "Enter text to play audio.")
        if speech_lock.locked():
            raise HTTPException(429, "Audio is busy. Try again in a moment.")
        async with speech_lock:
            try:
                spoken = await run_in_threadpool(
                    client.synthesize, engine="shanghainese" if recorded else "edge",
                    voice="shtooka-congcong" if recorded else SPEECH_VOICES[value.language],
                    text=text, role="sentence",
                )
            except ExternalCallError as exc:
                if recorded and exc.status_code == 422:
                    raise HTTPException(404, "A recording is unavailable for this phrase.") from None
                if exc.status_code == 429:
                    raise HTTPException(429, "Audio is busy. Try again in a moment.") from None
                raise HTTPException(503, "Audio is unavailable. Try again in a moment.") from None
        return Response(spoken.audio, media_type="audio/mpeg")

    @app.get("/api/activity/challenge")
    async def activity_challenge() -> Any:
        if not activity:
            return JSONResponse({"detail": "Activity mode is disabled."}, status_code=404)
        return activity.challenge()

    @app.post("/api/activity/token")
    async def activity_token(value: AuthorizationInput) -> Any:
        if not activity:
            return JSONResponse({"detail": "Activity mode is disabled."}, status_code=404)
        result = await activity.authenticate(value.code, value.challenge, value.state)
        if connected_decks and activity_collections:
            try:
                state = (await connected_decks.read(result["access_token"], access_only=True))["state"]
            except HTTPException as error:
                if error.status_code != 503:
                    raise
                state = "unavailable"
            return {**result, "read_only": state != "ready", "link_state": state}
        if activity_collections:
            return {**result, "read_only": True, "link_state": "unavailable"}
        return {**result, "read_only": read_only}

    @app.get("/api/pathway")
    async def pathway(call: CollectionCall) -> Any:
        return await call(LocalCollection.pathway)

    @app.post("/api/pathway/{module_id}/study")
    async def study_lesson(call: CollectionCall, module_id: str, value: LessonInput) -> Any:
        return await call(LocalCollection.study_lesson, module_id, value.language, value.cumulative)

    @app.post("/api/pathway/{module_id}/prepare")
    async def prepare_lesson(call: CollectionCall, module_id: str, value: LessonInput) -> Any:
        return await call(LocalCollection.prepare_lesson, module_id, value.language, value.cumulative)

    @app.get("/api/language-sets")
    async def language_sets(call: CollectionCall) -> Any:
        return await call(LocalCollection.language_sets)

    @app.post("/api/language-sets")
    async def create_language_set(call: CollectionCall, value: LanguageSetInput) -> Any:
        return await call(LocalCollection.create_language_set, value.name, value.sample, value.languages)

    @app.post("/api/language-sets/{group_id}/comprehension")
    async def upgrade_language_set(call: CollectionCall, group_id: str) -> Any:
        return await call(LocalCollection.upgrade_language_set, group_id)

    @app.post("/api/language-sets/{group_id}/languages")
    async def add_set_language(call: CollectionCall, group_id: str, value: LanguageInput) -> Any:
        return await call(LocalCollection.add_set_language, group_id, value.language)

    @app.get("/api/workspace")
    async def workspace(call: CollectionCall) -> Any:
        return await call(LocalCollection.workspace)

    @app.get("/api/decks")
    async def decks(call: CollectionCall) -> Any:
        return await call(LocalCollection.decks)

    @app.post("/api/decks")
    async def create_deck(call: CollectionCall, value: DeckInput) -> Any:
        return await call(LocalCollection.create_deck, value.name)

    @app.get("/api/review/{deck_id}")
    async def next_card(call: CollectionCall, deck_id: str,
                        lesson: str = Query(default="", max_length=128)) -> Any:
        return await call(LocalCollection.next_card, deck_id, lesson)

    @app.post("/api/reveal")
    async def reveal(call: CollectionCall, value: ReviewInput) -> Any:
        return await call(LocalCollection.reveal, value.token)

    @app.post("/api/answer")
    async def answer(call: CollectionCall, value: AnswerInput) -> Any:
        return await call(LocalCollection.answer, value.token, value.rating)

    @app.get("/api/media")
    async def card_media(call: CollectionCall, name: str = Query(min_length=1, max_length=255)) -> FileResponse:
        asset = await call(LocalCollection.media_file, name)
        if asset is None:
            raise HTTPException(404, "This card media is unavailable.")
        path, media_type = asset
        return FileResponse(path, media_type=media_type, headers={"Content-Disposition": "attachment"})

    @app.get("/api/cards")
    async def browse(call: CollectionCall, deck: str = "", q: str = Query(default="", max_length=5000),
                     state: str = "all", sort: str = "front", page: int = Query(default=1, ge=1),
                     lesson: str = Query(default="", max_length=128)) -> Any:
        return await call(LocalCollection.browse, deck, q, state, sort, page, lesson)

    @app.get("/api/cards/{card_id}")
    async def card_detail(call: CollectionCall, card_id: str) -> Any:
        return await call(LocalCollection.card_detail, card_id)

    @app.post("/api/cards/{card_id}/edit")
    async def save_note(call: CollectionCall, card_id: str, value: EditInput) -> Any:
        return await call(LocalCollection.save_note, card_id, value.token, value.fields, value.tags)

    @app.post("/api/cards/{card_id}/preview")
    async def preview_note(call: CollectionCall, card_id: str, value: EditInput) -> Any:
        return await call(LocalCollection.preview_note, card_id, value.token, value.fields, value.tags)

    @app.post("/api/move")
    async def move_cards(call: CollectionCall, value: SelectionInput) -> Any:
        return await call(LocalCollection.move_cards, value.selected, value.deck_id)

    @app.post("/api/delete-preview")
    async def deletion_preview(call: CollectionCall, value: SelectionInput) -> Any:
        return await call(LocalCollection.deletion_preview, value.selected)

    @app.post("/api/delete")
    async def delete_notes(call: CollectionCall, value: SelectionInput) -> Any:
        return await call(LocalCollection.delete_notes, value.selected, value.confirmed_note_ids)

    @app.post("/api/suspend")
    async def suspend_cards(call: CollectionCall, value: SelectionInput) -> Any:
        return await call(LocalCollection.suspend_cards, value.selected, value.suspended)

    @app.get("/api/undo")
    async def undo_status(call: CollectionCall) -> Any:
        return await call(LocalCollection.undo_status)

    @app.post("/api/undo")
    async def undo(call: CollectionCall, value: UndoInput) -> Any:
        return await call(LocalCollection.undo, value.step)

    @app.get("/api/progress")
    async def progress(call: CollectionCall, deck: str = "", days: int = 30) -> Any:
        return await call(LocalCollection.progress, deck, days)

    @app.get("/api/note-types")
    async def note_types(call: CollectionCall) -> Any:
        return await call(LocalCollection.note_types)

    @app.post("/api/notes")
    async def add_note(call: CollectionCall, value: AddInput) -> Any:
        return await call(LocalCollection.add_note, value.deck_id, value.note_type, value.fields, value.tags)

    @app.post("/api/demo")
    async def add_demo(call: CollectionCall) -> Any:
        return await call(LocalCollection.add_demo)

    @app.get("/api/deck-options/{deck_id}")
    async def deck_options(call: CollectionCall, deck_id: str) -> Any:
        return await call(LocalCollection.deck_options, deck_id)

    @app.post("/api/deck-options/{deck_id}")
    async def save_deck_options(call: CollectionCall, deck_id: str, value: OptionsInput) -> Any:
        return await call(LocalCollection.save_deck_options, deck_id, value.token,
                         value.new_per_day, value.reviews_per_day)

    return app
