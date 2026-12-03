"""Read and atomically save the settings of one canonical Chinese target."""

from dataclasses import dataclass


from anki_builder_app.audio.voices import (
    CHINESE_DEFAULT_VOICE,
    VoicePreset,
    voice_preset,
)
from anki_builder_app.persistence.unit_of_work import (
    CanonicalUnitOfWorkFactory,
    ProfileSettingsReader,
    ProfileSettingsReadScope,
)
from anki_builder_app.study_profiles.models import StudyProfile, StudyProfileContext
from anki_builder_app.study_profiles.preferences import (
    ChineseDisplayMode,
    ProfilePreferences,
)
from anki_builder_app.study_profiles.projection import profile_from_target
from anki_builder_app.study_profiles.lifecycle import (
    require_profile_metadata_write_ready,
)
from anki_builder_app.study_profiles.resolution import can_use_profile
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER


@dataclass(frozen=True, slots=True)
class ProfileSettings:
    profile_id: str
    voice_id: str
    example_difficulty: str
    chinese_display: ChineseDisplayMode
    revision: int

    @property
    def voice(self) -> VoicePreset:
        return voice_preset(self.voice_id, "zh")


class StaleProfileSettingsError(ValueError):
    """The caller must refresh and review another writer's settings."""


@dataclass(frozen=True, slots=True)
class ProfileSettingsService:
    unit_of_work: CanonicalUnitOfWorkFactory
    reader: ProfileSettingsReader

    def read(self, profile: StudyProfile) -> ProfileSettings:
        with self.reader.open() as work:
            target = work.targets.target_by_id(profile.profile_id)
            if target is None and profile.owner_user_id is None:
                return ProfileSettings(
                    profile.profile_id,
                    CHINESE_DEFAULT_VOICE.preset_id,
                    profile.example_difficulty,
                    "both",
                    0,
                )
            if target is None or not target.enabled:
                raise LookupError("This profile is no longer available.")
            if target.language_pack_id != "chinese":
                raise ValueError(
                    "These preferences currently support Chinese profiles only."
                )
            return self._read(
                work, target.target_id, target.app_user_id, target.example_difficulty
            )

    def for_owner(
        self, context: StudyProfileContext
    ) -> tuple[StudyProfile, ProfileSettings]:
        with self.reader.open() as work:
            profile = self._owned(work, context)
            target = work.targets.target_by_id(profile.profile_id)
            assert target is not None
            return profile, self._read(
                work, profile.profile_id, target.app_user_id, target.example_difficulty
            )

    def save(
        self,
        context: StudyProfileContext,
        *,
        expected: ProfileSettings,
        voice_id: str,
        example_difficulty: str,
        chinese_display: ChineseDisplayMode,
    ) -> ProfileSettings:
        voice_preset(voice_id, "zh")
        if example_difficulty not in {"beginner", "advanced"}:
            raise ValueError("Unsupported example difficulty.")
        if chinese_display not in {"both", "simplified", "traditional"}:
            raise ValueError("Unsupported Chinese display mode.")
        with self.unit_of_work.open() as work:
            profile = self._owned(work, context)
            target = work.targets.target_by_id(profile.profile_id)
            assert target is not None and target.app_user_id is not None
            require_profile_metadata_write_ready(work.accounts, target.app_user_id)
            current = self._read(
                work, profile.profile_id, target.app_user_id, target.example_difficulty
            )
            if current != expected:
                raise StaleProfileSettingsError(
                    "Settings changed in another panel. Review the refreshed values before saving."
                )
            if current.voice_id != voice_id:
                work.audio_refresh.cancel_for_profile(
                    profile.profile_id,
                    app_user_id=target.app_user_id,
                    reason_code="voice_changed",
                )
            work.targets.set_example_difficulty(profile.profile_id, example_difficulty)
            work.profile_preferences.save(
                profile.profile_id,
                ProfilePreferences(
                    voice_id,
                    chinese_display,
                    current.revision + 1,
                ),
            )
            return ProfileSettings(
                profile.profile_id,
                voice_id,
                example_difficulty,
                chinese_display,
                current.revision + 1,
            )

    def _owned(
        self, work: ProfileSettingsReadScope, context: StudyProfileContext
    ) -> StudyProfile:
        target = work.targets.target_by_id(context.profile_id or "")
        if target is None or not target.enabled:
            raise LookupError(
                "No personal profile is available. Use /setup to connect a deck."
            )
        user = work.identities.user_for_identity(
            DISCORD_IDENTITY_PROVIDER, str(context.user_id)
        )
        if user is None or target.app_user_id != user.id or user.status != "active":
            raise PermissionError(
                "Open /profile settings for your own personal profile. Use /setup to connect a deck."
            )
        profile = profile_from_target(
            target, identities=work.identities, accounts=work.accounts
        )
        if not can_use_profile(profile, context):
            raise PermissionError("This profile is unavailable in this context.")
        if profile.language_pack_id != "chinese":
            raise ValueError(
                "These preferences currently support Chinese profiles only."
            )
        return profile

    def _read(
        self,
        work: ProfileSettingsReadScope,
        target_id: str,
        app_user_id: int | None,
        difficulty: str,
    ) -> ProfileSettings:
        saved = work.profile_preferences.get(target_id)
        if saved is None:
            seed = (
                work.voice_seeds.get(app_user_id, "zh")
                if app_user_id is not None
                else None
            )
            saved = ProfilePreferences(seed or CHINESE_DEFAULT_VOICE.preset_id)
        return ProfileSettings(
            target_id, saved.voice_id, difficulty, saved.chinese_display, saved.revision
        )
