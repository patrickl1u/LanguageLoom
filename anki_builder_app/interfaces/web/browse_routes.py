"""Deck browsing routes for the web interface."""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from anki_builder_app.deck_content.workflows.browse_notes import (
    PAGE_SIZE_OPTIONS,
    BrowseNoteSort,
    BrowseNotesPage,
    BrowseNotesQuery,
    BrowseNotesWorkflow,
)
from anki_builder_app.libs.anki_connect.repository import AnkiNoteRepository
from anki_builder_app.study_profiles.defaults import default_study_profile
from anki_builder_app.study_profiles.models import StudyProfile

from .dependencies import WebRequestDependencies, web_dependencies
from .note_presentation import audio_previews
from .page_context import available_profiles, page_context
from .profile_resolution import resolve_target_profile, workflow_scope
from .session import active_profile, web_user_id
from .templating import templates

router = APIRouter()


@router.get("/browse", response_class=HTMLResponse)
def browse_page(
    request: Request,
    deck: str = "",
    study_target: str = "",
    q: str = "",
    sort: str = BrowseNoteSort.NEWEST.value,
    page: int = 1,
    page_size: int = 25,
    error: str = "",
) -> HTMLResponse:
    """Render a searchable note page for the selected study target."""

    dependencies = web_dependencies(request)
    return templates.TemplateResponse(
        request,
        "browse.html",
        _browse_context(
            request,
            dependencies,
            selected_deck=deck,
            selected_target_id=study_target,
            search=q,
            sort=sort,
            page=page,
            page_size=page_size,
            error=error,
        ),
    )


def _browse_context(
    request: Request,
    dependencies: WebRequestDependencies,
    selected_deck: str = "",
    selected_target_id: str = "",
    search: str = "",
    sort: str = BrowseNoteSort.NEWEST.value,
    page: int = 1,
    page_size: int = 25,
    **extra: object,
) -> dict[str, object]:
    deck_browser = _deck_browser(
        request,
        dependencies,
        selected_deck,
        selected_target_id,
        search,
        sort,
        page,
        page_size,
    )
    return {
        **page_context(
            request,
            dependencies,
            selected_target_id=deck_browser["selected_target_id"],
        ),
        "deck_browser": deck_browser,
        **extra,
    }


def _deck_browser(
    request: Request,
    dependencies: WebRequestDependencies,
    selected_deck: str = "",
    selected_target_id: str = "",
    search: str = "",
    sort: str = BrowseNoteSort.NEWEST.value,
    page: int = 1,
    page_size: int = 25,
) -> dict[str, object]:
    profile = _target_profile_for_deck(
        request,
        dependencies,
        selected_deck,
        selected_target_id,
    )
    deck_name = selected_deck.strip() or profile.deck_name
    query_values = {
        "search": search.strip(),
        "sort": sort,
        "page_size": page_size,
    }
    try:
        query = BrowseNotesQuery(
            search=search,
            sort=BrowseNoteSort(sort),
            page=page,
            page_size=page_size,
        )
        with workflow_scope(
            request,
            dependencies,
            profile_id=profile.profile_id,
        ) as container:
            repository = container.get(AnkiNoteRepository)
            workflow = container.get(BrowseNotesWorkflow)
            deck_names = repository.deck_names()
            deck_names = _non_empty_deck_names(
                deck_names,
                repository.deck_stats(deck_names),
                required_deck=profile.deck_name,
            )
            deck_name = _selected_browse_deck(
                deck_name,
                profile.deck_name,
                deck_names,
            )
            model_names = repository.model_names()
            stats = repository.deck_stats([deck_name]) if deck_name else []
            note_page = workflow.browse(deck_name, query)
            notes = _browse_note_rows(
                note_page,
                workflow,
                profile.profile_id,
                deck_name,
                dependencies,
            )
            pagination = _pagination_context(
                note_page,
                deck_name=deck_name,
                profile_id=profile.profile_id,
                query=query,
            )
    except Exception as exc:
        return {
            "deck_names": [],
            "model_names": [],
            "selected_deck": deck_name,
            "selected_target_id": profile.profile_id,
            "stats": [],
            "notes": [],
            "query": query_values,
            "page_size_options": PAGE_SIZE_OPTIONS,
            "pagination": None,
            "error": str(exc),
        }
    return {
        "deck_names": deck_names,
        "model_names": model_names,
        "selected_deck": deck_name,
        "selected_target_id": profile.profile_id,
        "stats": stats,
        "notes": notes,
        "query": {
            "search": query.search,
            "sort": query.sort.value,
            "page_size": query.page_size,
        },
        "page_size_options": PAGE_SIZE_OPTIONS,
        "pagination": pagination,
        "error": "",
    }


def _non_empty_deck_names(
    deck_names: list[str],
    stats: list[dict],
    *,
    required_deck: str = "",
) -> list[str]:
    totals = {
        str(stat.get("name") or ""): _deck_total(stat)
        for stat in stats
        if isinstance(stat, dict) and stat.get("name")
    }
    if not totals:
        return deck_names
    retained_deck = required_deck.strip()
    return [
        deck_name
        for deck_name in deck_names
        if deck_name == retained_deck or totals.get(deck_name, 0) > 0
    ]


def _deck_total(stat: dict) -> int:
    try:
        return int(stat.get("total_in_deck") or 0)
    except (TypeError, ValueError):
        return 0


def _selected_browse_deck(
    requested_deck: str,
    profile_deck: str,
    deck_names: list[str],
) -> str:
    for candidate in (requested_deck.strip(), profile_deck.strip()):
        if candidate and candidate in deck_names:
            return candidate
    return deck_names[0] if deck_names else ""


def _browse_note_rows(
    page: BrowseNotesPage,
    workflow: BrowseNotesWorkflow,
    profile_id: str,
    deck_name: str,
    dependencies: WebRequestDependencies,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for note in page.items:
        rows.append(
            {
                "note_id": note.note_id,
                "label": note.label,
                "definition": note.definition,
                "example": note.example,
                "audio_previews": audio_previews(
                    note.state.fields,
                    workflow.card_template,
                    profile_id,
                    dependencies.media_tokens,
                ),
                "edit_url": _note_path(note.note_id, profile_id, deck_name),
            }
        )
    return rows


def _pagination_context(
    page: BrowseNotesPage,
    *,
    deck_name: str,
    profile_id: str,
    query: BrowseNotesQuery,
) -> dict[str, object]:
    return {
        "page": page.page,
        "total_pages": page.total_pages,
        "total_items": page.total_items,
        "first_item": page.first_item,
        "last_item": page.last_item,
        "previous_url": (
            _browse_path(deck_name, profile_id, query, page.page - 1)
            if page.has_previous
            else ""
        ),
        "next_url": (
            _browse_path(deck_name, profile_id, query, page.page + 1)
            if page.has_next
            else ""
        ),
    }


def _browse_path(
    deck_name: str,
    profile_id: str,
    query: BrowseNotesQuery,
    page: int,
) -> str:
    params = {
        "deck": deck_name,
        "study_target": profile_id,
        "q": query.search,
        "sort": query.sort.value,
        "page": page,
        "page_size": query.page_size,
    }
    return f"/browse?{urlencode(params)}"


def _note_path(note_id: int, profile_id: str, deck_name: str) -> str:
    return f"/notes/{note_id}?{urlencode({'study_target': profile_id, 'deck': deck_name})}"


def _target_profile_for_deck(
    request: Request,
    dependencies: WebRequestDependencies,
    deck_name: str = "",
    selected_target_id: str = "",
) -> StudyProfile:
    """Resolve the background study target from a user-facing deck choice."""

    if selected_target_id.strip():
        return resolve_target_profile(request, dependencies, selected_target_id)

    cleaned_deck = deck_name.strip()
    if not cleaned_deck:
        return resolve_target_profile(request, dependencies)

    user_id = web_user_id(request)
    targets = available_profiles(
        dependencies.profiles,
        user_id,
        dependencies.bot_config,
    )
    active = active_profile(
        request,
        dependencies.web_config,
        dependencies.profiles,
        default_study_profile(dependencies.bot_config),
    )
    scored = [
        (_deck_target_score(target, cleaned_deck, active.profile_id), target.profile_id)
        for target in targets
    ]
    scored = [(score, profile_id) for score, profile_id in scored if score > 0]
    if not scored:
        return resolve_target_profile(request, dependencies)

    _score, profile_id = max(scored, key=lambda item: item[0])
    return resolve_target_profile(request, dependencies, profile_id)


def _deck_target_score(target: object, deck_name: str, active_profile_id: str) -> int:
    target_deck = str(getattr(target, "deck_name", "") or "").strip()
    lookup_deck = str(getattr(target, "lookup_deck_name", "") or "").strip()
    profile_id = str(getattr(target, "profile_id", "") or "")
    score = 0
    if target_deck == deck_name:
        score = 100
    elif lookup_deck and lookup_deck == deck_name:
        score = 95
    elif target_deck and _same_deck_family(target_deck, deck_name):
        score = 70
    elif lookup_deck and _same_deck_family(lookup_deck, deck_name):
        score = 65
    if score and profile_id == active_profile_id:
        score += 5
    return score


def _same_deck_family(left: str, right: str) -> bool:
    left_root = left.split("::", 1)[0].strip()
    right_root = right.split("::", 1)[0].strip()
    return bool(left_root and right_root and left_root == right_root)
