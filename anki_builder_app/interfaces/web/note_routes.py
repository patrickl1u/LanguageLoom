"""Note editing and media routes for the web interface."""

from __future__ import annotations

import asyncio
import hashlib
import mimetypes
import re
from typing import Annotated
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from anki_builder_app.anki_runtime.errors import AnkiConflictError
from anki_builder_app.deck_content.formatting import render_edit_mutation_result
from anki_builder_app.deck_content.mutation_results import (
    EditMutationRecoveryRequiredError,
    EditMutationResult,
    MutationIdentity,
    no_change_mutation,
)
from anki_builder_app.deck_content.workflows.browse_notes import BrowseNotesWorkflow
from anki_builder_app.deck_content.workflows.editing.note_mutation import (
    EditNoteMutationService,
)
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.deck_content.workflows.editing.rebuild import (
    EditRebuildRecoveryRequiredError,
    EditRebuildService,
)
from anki_builder_app.deck_content.workflows.editing.sentence_audio import (
    EditSentenceAudioService,
)
from anki_builder_app.deck_content.workflows.editing.word_audio import (
    EditWordAudioService,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState, strip_html
from anki_builder_app.deck_content.workflows.rebuild import RebuildPreview
from anki_builder_app.libs.anki_connect.repository import AnkiNoteRepository
from anki_builder_app.libs.anki_connect.media import (
    MAX_SYNCABLE_MEDIA_BYTES,
    require_syncable_media_size,
)

from .csrf import require_csrf_token
from .dependencies import web_dependencies
from .note_presentation import audio_previews
from .page_context import page_context
from .profile_resolution import resolve_target_profile, workflow_scope
from .responses import redirect
from .session import web_session_id
from .templating import templates

router = APIRouter()


@router.get("/anki-media/{token}")
def anki_media(request: Request, token: str) -> Response:
    """Return one Anki media file by opaque preview token."""

    dependencies = web_dependencies(request)
    media = dependencies.media_tokens.anki_reference(token)
    if media is None:
        raise HTTPException(status_code=404, detail="Anki media not found")
    try:
        profile = resolve_target_profile(request, dependencies, media.profile_id)
        with workflow_scope(
            request,
            dependencies,
            profile_id=profile.profile_id,
        ) as container:
            data = container.get(AnkiNoteRepository).retrieve_media_file(
                media.filename
            )
    except Exception as exc:
        raise HTTPException(
            status_code=404,
            detail=f"Anki media not found: {media.filename}",
        ) from exc
    if not data:
        raise HTTPException(
            status_code=404,
            detail=f"Anki media not found: {media.filename}",
        )
    media_type = mimetypes.guess_type(media.filename)[0] or "application/octet-stream"
    return Response(
        content=data,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=300"},
    )


@router.get("/notes/{note_id}", response_class=HTMLResponse)
def edit_note_page(
    request: Request,
    note_id: int,
    deck: str = "",
    rebuild_token: str = "",
    message: str = "",
    error: str = "",
) -> HTMLResponse:
    """Render a field editor for one note."""

    dependencies = web_dependencies(request)
    try:
        study_target = request.query_params.get("study_target", "")
        profile = resolve_target_profile(request, dependencies, study_target)
        deck_name = deck.strip() or profile.deck_name
        with workflow_scope(
            request,
            dependencies,
            profile_id=profile.profile_id,
        ) as container:
            query = container.get(EditNoteQueryService)
            state = container.get(BrowseNotesWorkflow).note(note_id, deck_name)
            rendered_audio = audio_previews(
                state.fields,
                query.card_template,
                profile.profile_id,
                dependencies.media_tokens,
            )
            rebuild_preview = None
            rebuild_error = ""
            if rebuild_token.strip():
                reference = dependencies.rebuild_previews.resolve(
                    rebuild_token,
                    session_id=web_session_id(request, dependencies.web_config),
                    profile_id=profile.profile_id,
                    deck_name=deck_name,
                    note_id=note_id,
                )
                if reference is None:
                    rebuild_error = "Rebuild preview expired or is not available for this note"
                else:
                    rebuild_preview = _rebuild_preview_context(
                        state,
                        reference.preview,
                        rebuild_token,
                    )
        return templates.TemplateResponse(
            request,
            "edit_note.html",
            page_context(
                request,
                dependencies,
                message=message,
                error=error or rebuild_error,
                state=state,
                template=query.card_template,
                audio_previews=rendered_audio,
                selected_target_id=profile.profile_id,
                selected_deck=deck_name,
                browse_url=_browse_path(profile.profile_id, deck_name),
                rebuild_preview=rebuild_preview,
            ),
        )
    except Exception as exc:
        return templates.TemplateResponse(
            request,
            "edit_note.html",
            page_context(
                request,
                dependencies,
                error=error or str(exc),
                state=None,
                template=None,
                audio_previews=[],
            ),
            status_code=404,
        )


@router.post("/notes/{note_id}", dependencies=[Depends(require_csrf_token)])
async def update_note(request: Request, note_id: int) -> RedirectResponse:
    """Update edited note fields."""

    form = await request.form()
    study_target = str(form.get("study_target") or "")
    deck = str(form.get("deck") or "")
    try:
        profile_id, deck_name, result = await asyncio.to_thread(
            _update_note_fields,
            request,
            note_id,
            study_target,
            deck,
            dict(form),
        )
    except EditMutationRecoveryRequiredError as exc:
        return redirect(
            _note_path(note_id, study_target, deck),
            error=render_edit_mutation_result(exc.result, str(exc)),
        )
    except Exception as exc:
        return redirect(
            _note_path(note_id, study_target, deck),
            error=f"Update failed: {exc}",
        )
    return redirect(
        _note_path(note_id, profile_id, deck_name),
        message=render_edit_mutation_result(result, "Fields updated"),
    )


@router.post("/notes/{note_id}/redo-word-audio", dependencies=[Depends(require_csrf_token)])
def redo_word_audio(
    request: Request,
    note_id: int,
    pronunciation_text: str = Form(""),
    study_target: str = Form(""),
    deck: str = Form(""),
) -> RedirectResponse:
    """Regenerate word audio for one note."""

    dependencies = web_dependencies(request)
    try:
        profile = resolve_target_profile(request, dependencies, study_target)
        deck_name = deck.strip() or profile.deck_name
        with workflow_scope(
            request,
            dependencies,
            profile_id=profile.profile_id,
        ) as container:
            word_audio = container.get(EditWordAudioService)
            state = container.get(BrowseNotesWorkflow).note(note_id, deck_name)
            result = word_audio.regenerate(
                state,
                pronunciation_text,
                mutation_identity=container.get(MutationIdentity),
            )
    except EditMutationRecoveryRequiredError as exc:
        return redirect(
            _note_path(note_id, study_target, deck),
            error=render_edit_mutation_result(exc.result, str(exc)),
        )
    except Exception as exc:
        return redirect(
            _note_path(note_id, study_target, deck),
            error=f"Audio failed: {exc}",
        )
    return redirect(
        _note_path(note_id, profile.profile_id, deck_name),
        message=render_edit_mutation_result(result, "Word audio regenerated"),
    )


@router.post("/notes/{note_id}/redo-sentence-audio", dependencies=[Depends(require_csrf_token)])
def redo_sentence_audio(
    request: Request,
    note_id: int,
    sentence_text: str = Form(""),
    study_target: str = Form(""),
    deck: str = Form(""),
) -> RedirectResponse:
    """Regenerate sentence audio for one note."""

    dependencies = web_dependencies(request)
    try:
        profile = resolve_target_profile(request, dependencies, study_target)
        deck_name = deck.strip() or profile.deck_name
        with workflow_scope(
            request,
            dependencies,
            profile_id=profile.profile_id,
        ) as container:
            sentence_audio = container.get(EditSentenceAudioService)
            state = container.get(BrowseNotesWorkflow).note(note_id, deck_name)
            result = sentence_audio.regenerate(
                state,
                sentence_text,
                mutation_identity=container.get(MutationIdentity),
            )
    except EditMutationRecoveryRequiredError as exc:
        return redirect(
            _note_path(note_id, study_target, deck),
            error=render_edit_mutation_result(exc.result, str(exc)),
        )
    except Exception as exc:
        return redirect(
            _note_path(note_id, study_target, deck),
            error=f"Sentence audio failed: {exc}",
        )
    return redirect(
        _note_path(note_id, profile.profile_id, deck_name),
        message=render_edit_mutation_result(result, "Sentence audio regenerated"),
    )


@router.post("/notes/{note_id}/image", dependencies=[Depends(require_csrf_token)])
async def update_note_image(
    request: Request,
    note_id: int,
    field_name: Annotated[str, Form()],
    image: Annotated[UploadFile, File()],
    study_target: Annotated[str, Form()] = "",
    deck: Annotated[str, Form()] = "",
) -> RedirectResponse:
    """Upload and store an image on one note."""

    try:
        image_bytes = await image.read(MAX_SYNCABLE_MEDIA_BYTES + 1)
        require_syncable_media_size(len(image_bytes))
        filename = _safe_media_filename(image.filename or "image.png", image_bytes)
        profile_id, deck_name, result = await asyncio.to_thread(
            _update_note_image,
            request,
            note_id,
            field_name,
            filename,
            image_bytes,
            study_target,
            deck,
        )
    except EditMutationRecoveryRequiredError as exc:
        return redirect(
            _note_path(note_id, study_target, deck),
            error=render_edit_mutation_result(exc.result, str(exc)),
        )
    except Exception as exc:
        return redirect(
            _note_path(note_id, study_target, deck),
            error=f"Image update failed: {exc}",
        )
    return redirect(
        _note_path(note_id, profile_id, deck_name),
        message=render_edit_mutation_result(result, "Image updated"),
    )


@router.post("/notes/{note_id}/rebuild", dependencies=[Depends(require_csrf_token)])
def rebuild_note(
    request: Request,
    note_id: int,
    study_target: str = Form(""),
    deck: str = Form(""),
) -> RedirectResponse:
    """Generate a rebuild preview without changing the note."""

    dependencies = web_dependencies(request)
    try:
        profile = resolve_target_profile(request, dependencies, study_target)
        deck_name = deck.strip() or profile.deck_name
        with workflow_scope(
            request,
            dependencies,
            profile_id=profile.profile_id,
        ) as container:
            rebuild = container.get(EditRebuildService)
            state = container.get(BrowseNotesWorkflow).note(note_id, deck_name)
            preview = rebuild.create_preview(state)
            try:
                token = dependencies.rebuild_previews.register(
                    session_id=web_session_id(request, dependencies.web_config),
                    profile_id=profile.profile_id,
                    deck_name=deck_name,
                    note_id=note_id,
                    note_revision=state.revision,
                    preview=preview,
                    discard_preview=rebuild.discard_preview,
                )
            except Exception:
                rebuild.discard_preview(preview)
                raise
    except Exception as exc:
        return redirect(
            _note_path(note_id, study_target, deck),
            error=f"Rebuild failed: {exc}",
        )
    return redirect(
        _note_path(note_id, profile.profile_id, deck_name, token),
        message="Rebuild preview ready",
    )


@router.post(
    "/notes/{note_id}/rebuild/confirm",
    dependencies=[Depends(require_csrf_token)],
)
def confirm_rebuild_note(
    request: Request,
    note_id: int,
    rebuild_token: str = Form(...),
    preserve_definition: bool = Form(False),
    study_target: str = Form(""),
    deck: str = Form(""),
) -> RedirectResponse:
    """Persist one current, session-owned rebuild preview."""

    dependencies = web_dependencies(request)
    try:
        profile = resolve_target_profile(request, dependencies, study_target)
        deck_name = deck.strip() or profile.deck_name
        with workflow_scope(
            request,
            dependencies,
            profile_id=profile.profile_id,
        ) as container:
            rebuild = container.get(EditRebuildService)
            state = container.get(BrowseNotesWorkflow).note(note_id, deck_name)
            reference = dependencies.rebuild_previews.consume(
                rebuild_token,
                session_id=web_session_id(request, dependencies.web_config),
                profile_id=profile.profile_id,
                deck_name=deck_name,
                note_id=note_id,
            )
            if reference is None:
                raise ValueError("rebuild preview expired or was already used")
            try:
                if state.revision != reference.note_revision:
                    raise AnkiConflictError(
                        "note changed after this rebuild preview was created; "
                        "create a new preview"
                    )
                result = rebuild.save_preview(
                    state,
                    reference.preview,
                    preserve_definition=preserve_definition,
                    mutation_identity=container.get(MutationIdentity),
                )
            except Exception:
                rebuild.discard_preview(reference.preview)
                raise
    except EditRebuildRecoveryRequiredError as exc:
        return redirect(
            _note_path(note_id, study_target, deck),
            error=render_edit_mutation_result(exc.result, str(exc)),
        )
    except Exception as exc:
        return redirect(
            _note_path(note_id, study_target, deck),
            error=f"Rebuild confirmation failed: {exc}",
        )
    return redirect(
        _note_path(note_id, profile.profile_id, deck_name),
        message=render_edit_mutation_result(result, "Card rebuilt"),
    )


@router.post(
    "/notes/{note_id}/rebuild/cancel",
    dependencies=[Depends(require_csrf_token)],
)
def cancel_rebuild_note(
    request: Request,
    note_id: int,
    rebuild_token: str = Form(...),
    study_target: str = Form(""),
    deck: str = Form(""),
) -> RedirectResponse:
    """Discard one current, session-owned rebuild preview and its generated media."""

    dependencies = web_dependencies(request)
    try:
        profile = resolve_target_profile(request, dependencies, study_target)
        deck_name = deck.strip() or profile.deck_name
        with workflow_scope(
            request,
            dependencies,
            profile_id=profile.profile_id,
        ) as container:
            rebuild = container.get(EditRebuildService)
            container.get(BrowseNotesWorkflow).note(note_id, deck_name)
            reference = dependencies.rebuild_previews.consume(
                rebuild_token,
                session_id=web_session_id(request, dependencies.web_config),
                profile_id=profile.profile_id,
                deck_name=deck_name,
                note_id=note_id,
            )
            if reference is None:
                raise ValueError("rebuild preview expired or was already used")
            rebuild.discard_preview(reference.preview)
    except Exception as exc:
        return redirect(
            _note_path(note_id, study_target, deck),
            error=f"Rebuild cancellation failed: {exc}",
        )
    return redirect(
        _note_path(note_id, profile.profile_id, deck_name),
        message="Rebuild preview discarded",
    )


def _update_note_fields(
    request: Request,
    note_id: int,
    study_target: str,
    deck: str,
    form: dict[str, object],
) -> tuple[str, str, EditMutationResult]:
    dependencies = web_dependencies(request)
    profile = resolve_target_profile(request, dependencies, study_target)
    deck_name = deck.strip() or profile.deck_name
    with workflow_scope(
        request,
        dependencies,
        profile_id=profile.profile_id,
    ) as container:
        query = container.get(EditNoteQueryService)
        mutations = container.get(EditNoteMutationService)
        state = container.get(BrowseNotesWorkflow).note(note_id, deck_name)
        updates = _field_updates(
            form,
            state.fields,
            query.card_template.required_fields,
        )
        if updates:
            result = mutations.update_fields(
                state,
                updates,
                mutation_identity=container.get(MutationIdentity),
            )
        else:
            result = EditMutationResult(
                fields={},
                mutation=no_change_mutation(container.get(MutationIdentity)),
            )
    return profile.profile_id, deck_name, result


def _update_note_image(
    request: Request,
    note_id: int,
    field_name: str,
    filename: str,
    image_bytes: bytes,
    study_target: str,
    deck: str,
) -> tuple[str, str, EditMutationResult]:
    dependencies = web_dependencies(request)
    profile = resolve_target_profile(request, dependencies, study_target)
    deck_name = deck.strip() or profile.deck_name
    with workflow_scope(
        request,
        dependencies,
        profile_id=profile.profile_id,
    ) as container:
        state = container.get(BrowseNotesWorkflow).note(note_id, deck_name)
        result = container.get(EditNoteMutationService).update_image_field(
            state,
            field_name,
            filename,
            image_bytes,
            mutation_identity=container.get(MutationIdentity),
        )
    return profile.profile_id, deck_name, result


def _note_path(
    note_id: int,
    study_target: str = "",
    deck: str = "",
    rebuild_token: str = "",
) -> str:
    params = {
        key: value
        for key, value in {
            "study_target": study_target.strip(),
            "deck": deck.strip(),
            "rebuild_token": rebuild_token.strip(),
        }.items()
        if value
    }
    suffix = f"?{urlencode(params)}" if params else ""
    return f"/notes/{note_id}{suffix}"


def _browse_path(study_target: str, deck: str) -> str:
    return f"/browse?{urlencode({'study_target': study_target, 'deck': deck})}"


def _rebuild_preview_context(
    state: NoteEditState,
    preview: RebuildPreview,
    token: str,
) -> dict[str, object]:
    fields = getattr(state, "fields", {})
    changes = [
        {
            "field_name": field_name,
            "before": strip_html(str(fields.get(field_name, ""))),
            "after": strip_html(value),
        }
        for field_name, value in preview.field_updates
        if value != fields.get(field_name, "")
    ]
    return {
        "token": token,
        "changes": changes,
        "word_audio_ready": preview.word_audio_path is not None,
        "sentence_audio_ready": preview.sentence_audio_path is not None,
        "alt_form_patch_count": len(preview.alt_form_patches),
    }


def _field_updates(
    form: Any,
    current_fields: dict[str, str],
    field_names: tuple[str, ...],
) -> dict[str, str]:
    updates: dict[str, str] = {}
    for field_name in field_names:
        form_name = f"field:{field_name}"
        if form_name not in form:
            continue
        value = str(form.get(form_name) or "")
        if value != current_fields.get(field_name, ""):
            updates[field_name] = value
    return updates


def _safe_media_filename(filename: str, content: bytes) -> str:
    suffix = Path(filename).suffix.lower()
    if re.fullmatch(r"\.[a-z0-9]{1,10}", suffix) is None:
        suffix = ".bin"
    return f"image-{hashlib.sha256(content).hexdigest()}{suffix}"
