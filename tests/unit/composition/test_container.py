"""Tests for Dishka container construction."""

from __future__ import annotations

from contextlib import redirect_stderr
from io import StringIO
import importlib.util
import json
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.concurrency.config import BlockingWorkConfig
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.interfaces.web.config import WebConfig
from anki_builder_app.registration.config import RegistrationConfig
from anki_builder_app.user_onboarding.config import OnboardingConfig


class ContainerTests(unittest.TestCase):
    """Verify the production provider graph can be validated."""

    def test_app_container_requires_explicit_application_config(self) -> None:
        if importlib.util.find_spec("dishka") is None:
            self.skipTest("dishka is not installed in this interpreter")

        from anki_builder_app import composition

        with self.assertRaises(TypeError):
            composition.create_app_container()  # type: ignore[call-arg]
        self.assertFalse(hasattr(composition, "create_test_container"))

    def test_app_container_validates_when_dishka_is_installed(self) -> None:
        if importlib.util.find_spec("dishka") is None:
            self.skipTest("dishka is not installed in this interpreter")

        from anki_builder_app.composition import create_app_container

        config = load_app_config(values={})
        container = create_app_container(config)
        try:
            self.assertIs(
                container.get(BlockingWorkConfig),
                config.blocking_work,
            )
            self.assertIs(
                container.get(RegistrationConfig),
                config.registration,
            )
            self.assertIs(container.get(WebConfig), config.web)
            self.assertIs(
                container.get(OnboardingConfig),
                config.onboarding,
            )
            from anki_builder_app.content.dictionaries.sound_search import MandarinSoundSearch

            sounds = container.get(MandarinSoundSearch)
            self.assertIs(sounds, container.get(MandarinSoundSearch))
        finally:
            close = getattr(container, "close", None)
            if callable(close):
                close()

    def test_app_container_resolves_the_study_target_clone_service(self) -> None:
        if importlib.util.find_spec("dishka") is None:
            self.skipTest("dishka is not installed in this interpreter")

        from anki_builder_app.administration.study_target_clone import (
            StudyTargetCloneService,
        )
        from anki_builder_app.composition import create_app_container

        with TemporaryDirectory() as temp_dir:
            container = create_app_container(
                load_app_config(
                    values={"ANKI_BUILDER_RUNTIME_DIR": temp_dir},
                )
            )
            try:
                service = container.get(StudyTargetCloneService)
                self.assertIsInstance(service, StudyTargetCloneService)
                self.assertEqual(service.session_batch_size, 250)
                self.assertIsNotNone(service.progress)
                output = StringIO()
                with redirect_stderr(output):
                    assert service.progress is not None
                    service.progress("source_media", 25, 100)
                payload = json.loads(output.getvalue())
                self.assertEqual(
                    payload["clone_progress"]["phase"],
                    "source_media",
                )
                self.assertEqual(payload["clone_progress"]["completed"], 25)
                self.assertEqual(payload["clone_progress"]["total"], 100)
            finally:
                container.close()

    def test_sync_worker_and_operator_recovery_resolve_as_separate_services(
        self,
    ) -> None:
        if importlib.util.find_spec("dishka") is None:
            self.skipTest("dishka is not installed in this interpreter")

        from anki_builder_app.administration.profile_recovery import (
            ProfileRecoveryService,
        )
        from anki_builder_app.composition import create_app_container
        from anki_builder_app.user_sync.worker import AnkiUserSyncWorkerService

        with TemporaryDirectory() as temp_dir:
            container = create_app_container(
                load_app_config(
                    values={"ANKI_BUILDER_RUNTIME_DIR": temp_dir},
                )
            )
            try:
                worker = container.get(AnkiUserSyncWorkerService)
                recovery = container.get(ProfileRecoveryService)

                self.assertIsInstance(worker, AnkiUserSyncWorkerService)
                self.assertIsInstance(recovery, ProfileRecoveryService)
                self.assertFalse(hasattr(worker, "server_download_recovery"))
                self.assertFalse(hasattr(recovery, "execute_claimed"))
            finally:
                container.close()


if __name__ == "__main__":
    unittest.main()
