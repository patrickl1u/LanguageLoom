"""HTTP presentation of the same owned profile settings used by Discord."""

from dataclasses import asdict, dataclass
from collections.abc import Callable
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from anki_builder_app.audio.voices import CHINESE_VOICES
from anki_builder_app.study_profiles.models import StudyProfileContext
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.study_profiles.settings import (
    ProfileSettings, ProfileSettingsService, StaleProfileSettingsError,
)


class SettingsSnapshot(BaseModel):
    profile_id: str
    voice_id: str
    example_difficulty: Literal['beginner', 'advanced']
    chinese_display: Literal['both', 'simplified', 'traditional']
    revision: int = Field(ge=0)


class SettingsChange(BaseModel):
    expected: SettingsSnapshot
    voice_id: str
    example_difficulty: Literal['beginner', 'advanced']
    chinese_display: Literal['both', 'simplified', 'traditional']


@dataclass(frozen=True)
class ProfileSettingsBinding:
    service: ProfileSettingsService
    profiles: StudyProfileRepository
    # Identity comes only from the host, never from request JSON or a profile ID.
    user_id: Callable[[Request], int]
    scope_label: str


def settings_router(binding: ProfileSettingsBinding | None) -> APIRouter:
    router = APIRouter(prefix='/api/profile-settings')

    def require_binding() -> ProfileSettingsBinding:
        if binding is None:
            raise HTTPException(503, 'Connect a profile settings account before saving.')
        return binding

    def context(request: Request, profile_id: str) -> StudyProfileContext:
        return StudyProfileContext(user_id=require_binding().user_id(request), profile_id=profile_id)

    def read(request: Request, profile_id: str) -> dict:
        try:
            profile, settings = require_binding().service.for_owner(context(request, profile_id))
            return {'profile': {'id': profile.profile_id, 'name': profile.display_name, 'deck': profile.deck_name},
                    'settings': asdict(settings)}
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get('')
    def overview(request: Request) -> dict:
        if binding is None:
            return {'available': False, 'scope': 'No profile settings account connected.', 'profiles': []}
        owner = binding.user_id(request)
        profiles = []
        for profile in binding.profiles.profiles_for_user_language(owner, 'chinese'):
            if profile.owner_user_id == owner:
                # Reuse service checks for disabled accounts/targets and availability.
                profiles.append(read(request, profile.profile_id)['profile'])
        return {'available': True, 'scope': binding.scope_label, 'profiles': profiles,
                'voices': [{'id': voice.preset_id, 'label': voice.label, 'description': voice.description}
                           for voice in CHINESE_VOICES]}

    @router.get('/{profile_id}')
    def get_settings(request: Request, profile_id: str) -> dict:
        return read(request, profile_id)

    @router.post('/{profile_id}')
    def save_settings(request: Request, profile_id: str, value: SettingsChange) -> dict:
        if value.expected.profile_id != profile_id:
            raise HTTPException(409, 'The opened profile changed. Refresh settings before saving.')
        try:
            saved = require_binding().service.save(
                context(request, profile_id), expected=ProfileSettings(**value.expected.model_dump()),
                voice_id=value.voice_id, example_difficulty=value.example_difficulty,
                chinese_display=value.chinese_display,
            )
        except StaleProfileSettingsError as exc:
            raise HTTPException(409, str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {'settings': asdict(saved)}

    return router
