"""Deterministic mixed-load capacity contract for the 20-user target."""

from __future__ import annotations

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
import unittest

from anki_builder_app.concurrency.blocking import BoundedThreadPoolExecutor
from anki_builder_app.concurrency.config import (
    LookupWorkConfig,
    MutationWorkConfig,
    ProviderWorkConfig,
)
from anki_builder_app.concurrency.execution import MutationExecutor, ProviderExecutor
from anki_builder_app.concurrency.lookup import LookupExecutor
from anki_builder_app.discord_routing import (
    AUTO_ADD_ROUTE,
    DiscordServerRoutingService,
    SqliteDiscordServerRoutingRepository,
)
from anki_builder_app.registration.config import RegistrationInstanceConfig
from anki_builder_app.registration.sqlite_repository import SqliteRegistrationRepository
from tests.helpers.canonical_users import canonical_user_adapters


class TwentyUserCapacityTests(unittest.IsolatedAsyncioTestCase):
    async def test_mixed_activity_preserves_progress_and_bounded_ownership(self) -> None:
        with TemporaryDirectory() as directory:
            adapters = canonical_user_adapters(Path(directory) / "profiles.sqlite3")
            users = [adapters.identities.create_user(f"User {index}") for index in range(20)]
            routing = DiscordServerRoutingService(
                SqliteDiscordServerRoutingRepository(adapters.database)
            )
            guild_ids = (101, 102, 103)
            for guild_id in guild_ids:
                routing.configure(
                    guild_id=guild_id,
                    route_kind=AUTO_ADD_ROUTE,
                    channel_id=guild_id + 1000,
                    enabled=True,
                    actor_discord_user_id=999,
                    actor_can_manage_guild=True,
                )
            for index, _user in enumerate(users):
                guild_id = guild_ids[index % len(guild_ids)]
                self.assertTrue(
                    routing.status(guild_id=guild_id).allows(
                        AUTO_ADD_ROUTE,
                        guild_id + 1000,
                    )
                )

            registration = SqliteRegistrationRepository(
                adapters.database,
                session_ttl_seconds=300,
                waiting_capacity=20,
            )
            registration.seed_instances(tuple(
                RegistrationInstanceConfig(
                    id=f"registration-{index}",
                    anki_connect_url=f"http://registration-{index}:8765",
                    vnc_host=f"registration-{index}",
                    vnc_port=5900,
                    deployment_name=f"registration-{index}",
                )
                for index in range(1, 3)
            ))
            with adapters.database.connect() as connection:
                connection.execute(
                    """
                    UPDATE web_registration_instances
                    SET lifecycle_status = 'available', cleanup_error = ''
                    """
                )
            admissions = [
                registration.request_session(
                    app_user_id=user.id,
                    web_session_id=f"browser-{user.id}",
                )
                for user in users
            ]
            self.assertEqual(
                sum(result.state == "turn_ready" for result in admissions),
                2,
            )
            self.assertEqual(
                sum(result.state == "waiting" for result in admissions),
                18,
            )
            active = [
                registration.accept_session(
                    app_user_id=user.id,
                    web_session_id=f"browser-{user.id}",
                )
                for user, admission in zip(users, admissions, strict=True)
                if admission.state == "turn_ready"
            ]
            self.assertTrue(all(result.started for result in active))
            self.assertEqual(len(registration.active_sessions()), 2)

            await self._exercise_execution_lanes(tuple(user.id for user in users))

    async def _exercise_execution_lanes(self, user_ids: tuple[int, ...]) -> None:
        mutation = MutationExecutor(MutationWorkConfig(4, 16, 1, 1))
        lookup = LookupExecutor(LookupWorkConfig(8, 32, 4, 4))
        provider = ProviderExecutor(ProviderWorkConfig(4, 16, 2, 2))
        control = BoundedThreadPoolExecutor(
            max_workers=4,
            max_pending=16,
            thread_name_prefix="capacity-control",
        )
        sync = BoundedThreadPoolExecutor(
            max_workers=2,
            max_pending=2,
            thread_name_prefix="capacity-sync",
        )
        loop = asyncio.get_running_loop()
        release = Event()
        all_workers_blocked = Event()
        lock = Lock()
        started = 0
        writes: list[int] = []

        def add_card(user_id: int) -> int:
            nonlocal started
            with lock:
                started += 1
                if started == 4:
                    all_workers_blocked.set()
            if user_id in user_ids[:4] and not release.wait(5):
                raise TimeoutError("test did not release blocked Anki work")
            with lock:
                writes.append(user_id)
            return user_id

        additions = [
            asyncio.create_task(mutation.run(user_id, add_card, user_id))
            for user_id in user_ids
        ]
        try:
            self.assertTrue(await asyncio.to_thread(all_workers_blocked.wait, 2))

            lookup_results, provider_results, control_result, sync_results = (
                await asyncio.gather(
                    asyncio.gather(*(
                        lookup.run(user_id, lambda value=user_id: value)
                        for user_id in user_ids
                    )),
                    asyncio.gather(*(
                        provider.run(user_id, lambda value=user_id: value)
                        for user_id in user_ids
                    )),
                    loop.run_in_executor(control, lambda: "control-ready"),
                    asyncio.gather(*(
                        loop.run_in_executor(sync, lambda value=index: value)
                        for index in range(2)
                    )),
                )
            )
            self.assertEqual(lookup_results, list(user_ids))
            self.assertEqual(provider_results, list(user_ids))
            self.assertEqual(control_result, "control-ready")
            self.assertEqual(sync_results, [0, 1])
        finally:
            release.set()
            addition_results = await asyncio.gather(*additions)
            await mutation.aclose()
            await lookup.aclose()
            await provider.aclose()
            control.shutdown(wait=True, cancel_futures=True)
            sync.shutdown(wait=True, cancel_futures=True)

        self.assertEqual(addition_results, list(user_ids))
        self.assertCountEqual(writes, user_ids)
        self.assertEqual(len(writes), len(set(writes)))


if __name__ == "__main__":
    unittest.main()
