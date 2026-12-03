"""Read-only administration pages and presentation projections."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict
from collections.abc import Sequence
from heapq import merge

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from anki_builder_app.configuration.runtime import BotConfig
from anki_builder_app.study_profiles.defaults import default_study_profile
from anki_builder_app.study_profiles.models import (
    DEFAULT_STUDY_PROFILE_ID,
    StudyProfile,
)
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER, AnkiAccount, AnkiRuntime

from ..account_operations import (
    discord_user_id_for_app_user,
)
from ..dependencies import WebRequestDependencies, web_dependencies
from ..page_context import (
    admin_page_context,
    available_profiles_from_inventory,
    user_display_name,
)
from ..session import selected_web_user_id
from ..templating import templates

router = APIRouter()


@router.get("/admin")
@router.get("/admin/")
def admin_index() -> RedirectResponse:
    """Redirect to the current web admin overview."""

    return RedirectResponse("/admin/users", status_code=303)


@router.get("/admin/users", response_class=HTMLResponse)
def admin_users_page(
    request: Request,
    message: str = "",
    error: str = "",
) -> HTMLResponse:
    """Render current web users, profiles, and acting-user controls."""

    dependencies = web_dependencies(request)
    profile_inventory = tuple(dependencies.profiles.list_profiles())
    runtime_inventory = tuple(dependencies.runtimes.list_runtimes(include_disabled=True))
    return templates.TemplateResponse(
        request,
        "admin_users.html",
        admin_page_context(
            request,
            dependencies,
            profile_inventory=profile_inventory,
            runtime_inventory=runtime_inventory,
            message=message,
            error=error,
            users=admin_user_rows(
                request,
                dependencies,
                profile_inventory=profile_inventory,
                runtime_inventory=runtime_inventory,
            ),
            onboarding_requests=(dependencies.onboarding_requests.list_requests()),
            onboarding_admission_paused=(
                dependencies.onboarding_service.admission_paused()
            ),
        ),
    )


@router.get("/admin/sync-queue", response_class=HTMLResponse)
def sync_queue_page(
    request: Request,
    message: str = "",
    error: str = "",
) -> HTMLResponse:
    """Render recent web sync queue jobs."""

    dependencies = web_dependencies(request)
    return templates.TemplateResponse(
        request,
        "sync_queue.html",
        admin_page_context(
            request,
            dependencies,
            message=message,
            error=error,
            jobs=sync_queue_rows(dependencies),
        ),
    )


def admin_user_rows(
    request: Request,
    dependencies: WebRequestDependencies,
    *,
    profile_inventory: Sequence[StudyProfile] | None = None,
    runtime_inventory: Sequence[AnkiRuntime] | None = None,
) -> list[dict[str, object]]:
    """Build the trusted administrator user overview."""

    identities = dependencies.identities
    accounts = dependencies.accounts
    profile_inventory_values = tuple(
        profile_inventory
        if profile_inventory is not None
        else dependencies.profiles.list_profiles()
    )
    runtimes = tuple(
        runtime_inventory
        if runtime_inventory is not None
        else dependencies.runtimes.list_runtimes(include_disabled=True)
    )
    profiles_by_owner: dict[int, list[tuple[int, StudyProfile]]] = defaultdict(list)
    shared_profiles: list[tuple[int, StudyProfile]] = []
    for position, profile in enumerate(profile_inventory_values):
        owner_user_id = profile.owner_user_id
        if owner_user_id is None:
            shared_profiles.append((position, profile))
        else:
            profiles_by_owner[owner_user_id].append((position, profile))
    runtimes_by_id = {runtime.runtime_id: runtime for runtime in runtimes}
    queue_jobs = dependencies.sync_queue.list_jobs(limit=100)
    known_accounts = accounts.list_accounts(registered_only=False)
    known_users = identities.list_users()
    app_user_ids = {user.id for user in known_users}
    app_user_ids.update(account.app_user_id for account in known_accounts if account.app_user_id is not None)
    app_user_ids.update(job.app_user_id for job in queue_jobs)
    discord_ids = {
        app_user_id: int(identity.provider_subject)
        for app_user_id in sorted(app_user_ids)
        if (identity := identities.identity_for_user(app_user_id, DISCORD_IDENTITY_PROVIDER)) is not None
    }
    accounts_by_user_id = {
        discord_ids[account.app_user_id]: account for account in known_accounts
        if account.app_user_id in discord_ids
    }
    app_users_by_user_id = {
        discord_ids[user.id]: user for user in known_users if user.id in discord_ids
    }
    shared_accounts = [
        account for account in known_accounts if account.app_user_id is None
    ]
    selected_user_id = selected_web_user_id(request)
    user_ids: set[int] = set()
    if selected_user_id is not None:
        user_ids.add(selected_user_id)
    user_ids.update(profiles_by_owner)
    jobs_by_user = defaultdict(list)
    for job in queue_jobs:
        if (job_user_id := discord_ids.get(job.app_user_id)) is not None:
            jobs_by_user[job_user_id].append(job)
    user_ids.update(jobs_by_user)
    user_ids.update(accounts_by_user_id)
    user_ids.update(app_users_by_user_id)

    rows: list[dict[str, object]] = []
    for user_id in sorted(user_ids):
        user_profiles = available_profiles_from_inventory(
            tuple(
                profile
                for _, profile in merge(
                    shared_profiles,
                    profiles_by_owner.get(user_id, ()),
                    key=lambda entry: entry[0],
                )
            ),
            user_id,
            dependencies.bot_config,
        )
        app_user = app_users_by_user_id.get(user_id)
        selected_target = dependencies.targets.selected_target(app_user.id) if app_user else None
        selected_profile_id = DEFAULT_STUDY_PROFILE_ID
        if selected_target is not None and selected_target.enabled:
            selected_profile_id = next(
                (profile.profile_id for profile in user_profiles
                 if profile.profile_id == selected_target.target_id),
                DEFAULT_STUDY_PROFILE_ID,
            )
        account = accounts_by_user_id.get(user_id)
        rows.append(
            {
                "user_id": user_id,
                "display_name": (
                    app_user.display_name
                    if app_user is not None
                    else user_display_name(user_id, user_profiles)
                ),
                "status": app_user.status if app_user is not None else "active",
                "is_effective": user_id == selected_user_id,
                "profiles": user_profiles,
                "endpoints": admin_endpoint_rows(
                    account,
                    shared_accounts,
                    runtimes_by_id,
                    dependencies.bot_config,
                ),
                "targets": user_profiles,
                "registered_account": account,
                "selected_profile_id": selected_profile_id,
                "jobs": jobs_by_user.get(user_id, []),
            }
        )
    return rows


def admin_endpoint_rows(
    account: AnkiAccount | None,
    shared_accounts: list[AnkiAccount],
    runtimes_by_id: dict[str, AnkiRuntime],
    bot_config: BotConfig,
) -> list[dict[str, str]]:
    """Build configured Anki endpoint rows."""

    accounts = [*shared_accounts, *([account] if account is not None else [])]
    rows = [
        {
            "account_id": candidate.account_id,
            "display_label": candidate.display_label,
            "anki_runtime_id": candidate.anki_runtime_id,
            "anki_connect_url": (
                runtime.anki_connect_url
                if (runtime := runtimes_by_id.get(candidate.anki_runtime_id))
                is not None
                else ""
            ),
            "registration_status": candidate.registration_status,
        }
        for candidate in accounts
    ]
    fallback = default_study_profile(bot_config)
    fallback_runtime = runtimes_by_id.get(fallback.anki_runtime_id)
    if fallback_runtime is not None and all(
        row["anki_runtime_id"] != fallback.anki_runtime_id for row in rows
    ):
        rows.insert(
            0,
            {
                "account_id": "configured-runtime",
                "display_label": f"{fallback.display_name} Anki",
                "anki_runtime_id": fallback.anki_runtime_id,
                "anki_connect_url": fallback_runtime.anki_connect_url,
                "registration_status": "configured",
            },
        )
    return rows


def sync_queue_rows(
    dependencies: WebRequestDependencies,
) -> list[dict[str, object]]:
    """Build recent sync queue rows."""

    rows: list[dict[str, object]] = []
    for job in dependencies.sync_queue.list_jobs():
        row: dict[str, object] = asdict(job)
        row["discord_user_id"] = discord_user_id_for_app_user(
            dependencies.identities,
            job.app_user_id,
        )
        rows.append(row)
    return rows
