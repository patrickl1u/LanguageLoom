"""Explicit runtime-database bootstrap used by deployment init containers."""

from __future__ import annotations

from anki_builder_app.anki_runtime.models import registration_runtime_id
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.users import AnkiRuntime
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.runtime_repository import (
    SqliteAnkiRuntimeRepository,
)


def initialize_runtime_database() -> RuntimeDatabase:
    """Apply canonical migrations and seed the configured primary runtime."""

    config = load_app_config()
    database = RuntimeDatabase.initialize(
        config.paths.runtime_root / "profiles.sqlite3"
    )
    runtimes = SqliteAnkiRuntimeRepository(database)
    runtimes.configure_runtime(
        AnkiRuntime(
            runtime_id=config.bot.anki_runtime_id,
            display_name="Primary Anki Runtime",
            anki_connect_url=config.bot.anki_connect_url,
            enabled=True,
            created_at="",
            updated_at="",
        )
    )
    for runtime in config.bot.additional_anki_runtimes:
        runtimes.configure_runtime(
            AnkiRuntime(
                runtime_id=runtime.runtime_id,
                display_name=runtime.display_name,
                anki_connect_url=runtime.anki_connect_url,
                enabled=runtime.enabled,
                created_at="",
                updated_at="",
            )
        )
    for instance in config.registration.instances:
        runtimes.configure_runtime(
            AnkiRuntime(
                runtime_id=registration_runtime_id(instance.id),
                display_name=f"Registration Runtime {instance.id}",
                anki_connect_url=instance.anki_connect_url,
                enabled=True,
                created_at="",
                updated_at="",
            )
        )
    return database


def main() -> None:
    """Initialize runtime persistence and exit."""

    initialize_runtime_database()


if __name__ == "__main__":
    main()
