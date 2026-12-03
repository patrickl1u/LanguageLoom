"""Explicit isolated profile settings composition for local UX rehearsal."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import requests

from anki_builder_app.configuration.local_ui import activity_tts_credentials
from anki_builder_app.external.requests_http import RequestsHttpClient
from anki_builder_app.libs.tts.service import TtsServiceClient, TtsServiceSettings

from anki_builder_app.persistence.unit_of_work import SqliteCanonicalUnitOfWorkFactory, SqliteProfileSettingsReader
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_profiles.repository import CanonicalStudyProfileRepository
from anki_builder_app.study_profiles.settings import ProfileSettingsService
from anki_builder_app.study_targets.repository import SqliteStudyTargetRepository
from anki_builder_app.users.account_repository import SqliteAnkiAccountRepository
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.identity_repository import SqliteUserIdentityRepository

from anki_builder_app.interfaces.web.profile_settings_api import ProfileSettingsBinding


def demo_settings(directory: Path) -> ProfileSettingsBinding:
    """Own a separate canonical database; never discover or open a real account DB."""
    directory.mkdir(parents=True, exist_ok=True)
    database = RuntimeDatabase.initialize(directory / 'profile-settings.sqlite3')
    work = SqliteCanonicalUnitOfWorkFactory(database)
    profiles = CanonicalStudyProfileRepository(
        SqliteUserIdentityRepository(database), SqliteAnkiAccountRepository(database),
        SqliteStudyTargetRepository(database), work,
    )
    if profiles.profile_by_id('local-demo-chinese') is None:
        profiles.upsert_profile(StudyProfile(
            'local-demo-chinese', 'Chinese demo', 'primary', 'Local profile demo',
            'Chinese JSON Vocab+++', owner_user_id=1, example_difficulty='beginner',
        ))
    return ProfileSettingsBinding(
        ProfileSettingsService(work, SqliteProfileSettingsReader(database)), profiles,
        lambda request: 1,
        'Isolated local profile · uses the same settings service as Discord. Changes stay in this demo account.',
    )


@contextmanager
def activity_speech(config_path: Path) -> Iterator[TtsServiceClient]:
    """Own the transport while the Activity serves one speech request at a time."""
    url, key = activity_tts_credentials(config_path)
    settings = TtsServiceSettings(url, key, timeout_seconds=25.0)
    with requests.Session() as session:
        yield TtsServiceClient(settings, RequestsHttpClient(session))
