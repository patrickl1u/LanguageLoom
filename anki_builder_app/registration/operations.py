"""Anki operation contexts for isolated registration runtimes."""

from __future__ import annotations

from anki_builder_app.anki_runtime import AnkiOperationContext, registration_runtime_id
from anki_builder_app.anki_runtime.client import new_operation_id


def registration_operation(
    *,
    instance_id: str,
    app_user_id: int | None,
    actor_user_id: int | None,
    operation_name: str,
) -> AnkiOperationContext:
    """Return an account-less operation for an isolated registration runtime."""

    return AnkiOperationContext(
        operation_id=new_operation_id(),
        operation_name=operation_name,
        runtime_id=registration_runtime_id(instance_id),
        profile_name=None,
        account_id=None,
        app_user_id=app_user_id,
        actor_user_id=actor_user_id,
        profile_id=None,
        unload_on_close=False,
    )
