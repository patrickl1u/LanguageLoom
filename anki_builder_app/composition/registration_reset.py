"""Composition boundary for disposable registration desktop reset workers."""

from __future__ import annotations

from pathlib import Path

from anki_builder_app.registration.cluster_http import RegistrationClusterHttp
from anki_builder_app.registration.config import RegistrationConfig
from anki_builder_app.registration.kubernetes import KubernetesRegistrationPods
from anki_builder_app.registration.reset import (
    RegistrationResetService,
    RegistrationResetWorker,
)
from anki_builder_app.registration.sqlite_repository import (
    SqliteRegistrationRepository,
)
from anki_builder_app.users.database import RuntimeDatabase


def build_registration_reset_worker(
    config: RegistrationConfig,
    database: RuntimeDatabase,
) -> RegistrationResetWorker | None:
    """Build the reset worker only for a configured in-cluster runtime."""

    if not config.reset_namespace:
        return None
    if not 1 <= len(config.instances) <= 3:
        raise ValueError(
            "registration reset requires one to three configured desktops"
        )
    registration = SqliteRegistrationRepository(
        database,
        session_ttl_seconds=config.session_ttl_seconds,
        waiting_capacity=config.waiting_capacity,
        waiting_presence_seconds=config.waiting_presence_seconds,
        turn_offer_seconds=config.turn_offer_seconds,
        max_new_entries_per_hour=config.max_new_entries_per_hour,
    )
    pods = KubernetesRegistrationPods(
        RegistrationClusterHttp(
            token_path=Path("/var/run/secrets/registration-reset/token"),
            ca_path=Path("/var/run/secrets/registration-reset/ca.crt"),
        ),
        namespace=config.reset_namespace,
        deployments={item.id: item.deployment_name for item in config.instances},
    )
    registration.seed_instances(config.instances)
    return RegistrationResetWorker(
        registration,
        RegistrationResetService(registration, pods),
    )
