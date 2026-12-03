"""Translation and pronunciation routes for the web interface."""

from __future__ import annotations

import mimetypes
import hashlib
import json
import secrets
import logging

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse

from anki_builder_app.content.translation import (
    TranslationAudioService,
    TranslationResult,
    TranslationWorkflow,
    TranslationLanguageRegistry,
)
from anki_builder_app.content.translation.workflow import TranslationInputError
from anki_builder_app.deck_content.formatting import render_summary
from anki_builder_app.deck_content.workflows.add_cards import AddCardsWorkflow
from anki_builder_app.study_profiles.defaults import default_study_profile
from anki_builder_app.study_profiles.language import effective_profile_language

from .csrf import csrf_token, require_csrf_token
from .dependencies import WebRequestDependencies, web_dependencies
from .page_context import available_profiles, page_context, target_language
from .profile_resolution import (
    resolve_profile_for_language,
    resolve_translation_profile,
    workflow_scope,
)
from .session import active_profile, selected_profile_id, web_user_id, web_session_id
from .templating import templates

router = APIRouter()
LOGGER = logging.getLogger(__name__)


@router.get("/translate", response_class=HTMLResponse)
def translate_page(request: Request, message: str = "", error: str = "") -> HTMLResponse:
    """Render the web translator."""

    dependencies = web_dependencies(request)
    context = page_context(
        request, dependencies, message=message, error=error,
        selected_language=_active_translation_language(request, dependencies),
    )
    context["translator_context"] = hashlib.sha256(json.dumps([
        web_session_id(request, dependencies.web_config), web_user_id(request),
        context["selected_profile_id"], csrf_token(request),
    ], separators=(",", ":")).encode()).hexdigest()
    return templates.TemplateResponse(
        request,
        "translate.html",
        context,
    )


@router.post("/translate", response_class=HTMLResponse, dependencies=[Depends(require_csrf_token)])
def translate_submit(
    request: Request,
    message_text: str = Form(...),
    study_target: str = Form(""),
    target_language: str = Form(""),
) -> HTMLResponse:
    """Translate one chat message for the selected study target."""

    text = message_text.strip()
    if not text:
        return _render_translator_action(request, "Message cannot be empty.", "error", status_code=400)
    dependencies = web_dependencies(request)
    try:
        language = dependencies.application_container.get(TranslationLanguageRegistry).study(
            target_language.strip()
            or _active_translation_language(request, dependencies)
        ).info.code
        profile = resolve_profile_for_language(
            request,
            dependencies,
            language,
            study_target,
        )
        workflow = dependencies.application_container.get(TranslationWorkflow)
        result = workflow.translate_message(text, language)
    except Exception as exc:
        return _render_translator_action(request, f"Translation failed: {exc}", "error", status_code=400)
    if result is None:
        return _render_translator_action(
            request,
            "No supported translation direction was detected for the selected language.",
            "warning",
            status_code=400,
        )

    return _render_translation_turn(request, text, result, profile.profile_id)


@router.post("/translate/correct", response_class=HTMLResponse, dependencies=[Depends(require_csrf_token)])
def correct_translation_spelling(
    request: Request,
    original_text: str = Form(...),
    corrected_text: str = Form(...),
    card_language_code: str = Form("ja"),
    study_target: str = Form(""),
) -> HTMLResponse:
    """Verify the selected spelling and caller's profile before translating it."""
    dependencies = web_dependencies(request)
    try:
        language = dependencies.application_container.get(TranslationLanguageRegistry).study(card_language_code).info
    except ValueError:
        return _render_translator_action(request, "Choose a supported translation language.", "warning", status_code=400)
    try:
        profile = resolve_profile_for_language(request, dependencies, language.code, study_target)
    except (LookupError, PermissionError):
        return _render_translator_action(
            request, f"Select an available {language.name} study target and translate the original text again.",
            "warning", status_code=400,
        )
    try:
        workflow = dependencies.application_container.get(TranslationWorkflow)
        result = workflow.correct_spelling(original_text, corrected_text, language.code)
    except TranslationInputError as exc:
        return _render_translator_action(request, str(exc), "warning", status_code=400)
    except Exception as exc:
        LOGGER.warning("Spelling correction failed (%s)", type(exc).__name__)
        return _render_translator_action(request, "Translation is unavailable right now. Please try again shortly.", "error", status_code=400)
    return _render_translation_turn(
        request, result.source_text_for_anki, result, profile.profile_id,
        correction_notice=f"Using your selected {language.name} spelling.",
    )


def _render_translation_turn(
    request: Request, text: str, result: TranslationResult, profile_id: str,
    *, correction_notice: str = "",
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "_translator_turn.html",
        {
            "request": request,
            "turn_id": secrets.token_urlsafe(8),
            "message_text": text,
            "correction_notice": correction_notice,
            "result": result,
            "direction_label": _direction_label(result),
            "card_language_label": result.study_language.name,
            "study_target_id": profile_id,
            "web_csrf_token": csrf_token(request),
        },
    )


@router.post("/translate/add", response_class=HTMLResponse, dependencies=[Depends(require_csrf_token)])
def add_translation_to_anki(
    request: Request,
    source_text_for_anki: str = Form(...),
    card_language_code: str = Form(""),
    study_target: str = Form(""),
) -> HTMLResponse:
    """Add translated target-language text to the selected study target."""

    text = source_text_for_anki.strip()
    if not text:
        return _render_translator_action(request, "No translated text is available to add.", "error", status_code=400)
    dependencies = web_dependencies(request)
    try:
        profile = resolve_translation_profile(
            request,
            dependencies,
            study_target,
            card_language_code,
        )
        if (
            card_language_code
            and dependencies.application_container.get(TranslationLanguageRegistry).study(card_language_code).info.code
            != effective_profile_language(profile)
        ):
            return _render_translator_action(
                request,
                "Select a matching study target before adding this translation.",
                "error",
                status_code=400,
            )
        language = dependencies.application_container.get(TranslationLanguageRegistry).study(card_language_code or effective_profile_language(profile)).info
        if not language.supports_cards:
            raise ValueError(f"Adding cards is unavailable for {language.name}.")
        with workflow_scope(
            request,
            dependencies,
            profile_id=profile.profile_id,
        ) as container:
            summary = container.get(AddCardsWorkflow).upsert(
                text,
                web_user_id(request),
                None,
            )
    except Exception as exc:
        return _render_translator_action(request, f"Add failed: {exc}", "error", status_code=400)
    return _render_translator_action(request, render_summary(summary).strip() or "Added to Anki.", "success")


@router.post("/translate/pronunciation", response_class=HTMLResponse, dependencies=[Depends(require_csrf_token)])
def translation_pronunciation(
    request: Request,
    source_text_for_anki: str = Form(...),
    card_language_code: str = Form(""),
    study_target: str = Form(""),
) -> HTMLResponse:
    """Generate a pronunciation preview for translated target-language text."""

    text = source_text_for_anki.strip()
    if not text:
        return _render_translator_action(
            request,
            "No translated text is available for pronunciation.",
            "error",
            status_code=400,
        )
    dependencies = web_dependencies(request)
    try:
        profile = resolve_translation_profile(
            request,
            dependencies,
            study_target,
            card_language_code,
        )
        if (
            card_language_code
            and dependencies.application_container.get(TranslationLanguageRegistry).study(card_language_code).info.code
            != effective_profile_language(profile)
        ):
            return _render_translator_action(
                request,
                "Select a matching study target before generating pronunciation.",
                "error",
                status_code=400,
            )
        with workflow_scope(
            request,
            dependencies,
            profile_id=profile.profile_id,
        ) as container:
            _audio_field, audio_path = container.get(TranslationAudioService).synthesize_pronunciation(
                text,
                card_language_code or effective_profile_language(profile),
            )
    except Exception as exc:
        return _render_translator_action(request, f"Pronunciation failed: {exc}", "error", status_code=400)
    if not audio_path or not audio_path.exists():
        return _render_translator_action(request, "Pronunciation produced no audio.", "error", status_code=400)
    token = dependencies.media_tokens.register_preview(audio_path)
    return templates.TemplateResponse(
        request,
        "_translator_pronunciation.html",
        {
            "request": request,
            "source_text": text,
            "preview_url": f"/preview-media/{token}",
        },
    )


@router.get("/preview-media/{token}")
def preview_media(request: Request, token: str) -> FileResponse:
    """Return generated preview media by opaque token."""

    path = web_dependencies(request).media_tokens.preview_path(token)
    if path is None or not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail="preview media not found")
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media_type)


def _render_translator_action(
    request: Request,
    message: str,
    kind: str,
    *,
    status_code: int = 200,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "_translator_action_message.html",
        {
            "request": request,
            "label": "Anki",
            "message": message.strip(),
            "message_kind": kind,
        },
        status_code=status_code,
    )


def _active_translation_language(
    request: Request,
    dependencies: WebRequestDependencies,
) -> str:
    config = dependencies.web_config
    user_id = web_user_id(request)
    selected = selected_profile_id(request, config)
    targets = available_profiles(
        dependencies.profiles,
        user_id,
        dependencies.bot_config,
    )
    for target in targets:
        if selected and target.profile_id == selected:
            return target_language(target)

    profile = active_profile(
        request,
        config,
        dependencies.profiles,
        default_study_profile(dependencies.bot_config),
    )
    return effective_profile_language(profile)


def _direction_label(result: TranslationResult) -> str:
    return f"{result.source_language.name} to {result.target_language.name}"
