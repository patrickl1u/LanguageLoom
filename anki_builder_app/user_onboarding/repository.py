"""SQLite persistence for approved Discord-to-Anki onboarding."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import closing
from typing import TYPE_CHECKING, Protocol

from anki_builder_app.user_sync.models import AnkiUserSyncQueueJob
from anki_builder_app.users import (
    DISCORD_IDENTITY_PROVIDER,
    AnkiAccount,
)
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.ankiweb_identity import registration_sync_state
from anki_builder_app.users.profile_names import new_anki_account_profile_name
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    UserIdentityRepository,
)
from anki_builder_app.users.sqlite_rows import account_from_row

from .account_envelope import onboarding_account_envelope
from .models import OnboardingBrowserSession, OnboardingRequest

if TYPE_CHECKING:
    from anki_builder_app.study_targets.defaults import LanguageProfileDefaults


class OnboardingSyncQueueWriter(Protocol):
    """Transaction-scoped queue write used by the SQLite onboarding adapter."""

    def enqueue_in_transaction(
        self,
        connection: sqlite3.Connection,
        *,
        app_user_id: int,
        profile_count: int = 0,
        max_attempts: int = 3,
    ) -> AnkiUserSyncQueueJob: ...


class OnboardingRepository:
    """Persist onboarding approval, capability, and setup state."""

    def __init__(
        self,
        database: RuntimeDatabase,
        identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
        sync_queue: OnboardingSyncQueueWriter,
        connection: sqlite3.Connection | None = None,
    ) -> None:
        self.database = database
        self.identities = identities
        self.accounts = accounts
        self.sync_queue = sync_queue
        self._transaction_connection = connection

    def request_access(
        self,
        *,
        discord_user_id: int,
        display_name: str,
    ) -> OnboardingRequest:
        user = self.identities.ensure_user_for_identity(
            DISCORD_IDENTITY_PROVIDER,
            str(int(discord_user_id)),
            display_name.strip() or f"Discord User {int(discord_user_id)}",
        )
        if display_name.strip() and user.display_name != display_name.strip():
            user = self.identities.update_user(user.id, display_name.strip())
        with closing(self.database.connect()) as connection:
            connection.execute(
                """
                INSERT INTO user_onboarding_requests (app_user_id, status)
                VALUES (?, 'requested')
                ON CONFLICT(app_user_id) DO UPDATE SET
                    updated_at = CURRENT_TIMESTAMP
                """,
                (user.id,),
            )
            connection.commit()
        return self.request_by_app_user_id(user.id)

    def list_requests(self) -> tuple[OnboardingRequest, ...]:
        self.refresh_completed()
        with closing(self.database.connect()) as connection:
            rows = connection.execute(_REQUEST_QUERY + " ORDER BY r.created_at").fetchall()
        return tuple(_request_from_row(row) for row in rows)

    def admission_paused(self) -> bool:
        connection = self._transaction_connection or self.database.connect()
        owns_connection = self._transaction_connection is None
        try:
            row = connection.execute(
                "SELECT paused FROM onboarding_admission_control WHERE singleton = 1"
            ).fetchone()
        finally:
            if owns_connection:
                connection.close()
        if row is None:
            raise RuntimeError("onboarding admission control is missing")
        return bool(row["paused"])

    def set_admission_paused(self, paused: bool) -> bool:
        connection = self._transaction_connection or self.database.connect()
        owns_connection = self._transaction_connection is None
        try:
            cursor = connection.execute(
                """
                UPDATE onboarding_admission_control
                SET paused = ?, updated_at = CURRENT_TIMESTAMP
                WHERE singleton = 1
                """,
                (int(bool(paused)),),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("onboarding admission control is missing")
            if owns_connection:
                connection.commit()
        except Exception:
            if owns_connection:
                connection.rollback()
            raise
        finally:
            if owns_connection:
                connection.close()
        return bool(paused)

    def request_by_app_user_id(self, app_user_id: int) -> OnboardingRequest:
        if self._transaction_connection is None:
            self.refresh_completed(app_user_id=app_user_id)
        connection = self._transaction_connection or self.database.connect()
        owns_connection = self._transaction_connection is None
        try:
            row = connection.execute(
                _REQUEST_QUERY + " WHERE r.app_user_id = ?",
                (int(app_user_id),),
            ).fetchone()
        finally:
            if owns_connection:
                connection.close()
        if row is None:
            raise LookupError(f"onboarding request not found: {app_user_id}")
        return _request_from_row(row)

    def request_for_discord_user(
        self,
        discord_user_id: int,
    ) -> OnboardingRequest | None:
        user = self.identities.user_for_identity(
            DISCORD_IDENTITY_PROVIDER,
            str(int(discord_user_id)),
        )
        if user is None:
            return None
        try:
            return self.request_by_app_user_id(user.id)
        except LookupError:
            return None

    def approve(
        self,
        *,
        app_user_id: int,
        approved_by_app_user_id: int | None,
    ) -> OnboardingRequest:
        if self.accounts.account_for_user(app_user_id) is not None:
            raise ValueError(
                "onboarding cannot replace an existing Anki account"
            )
        connection = self._transaction_connection or self.database.connect()
        owns_connection = self._transaction_connection is None
        try:
            cursor = connection.execute(
                """
                UPDATE user_onboarding_requests
                SET status = 'approved',
                    approved_by_app_user_id = ?,
                    approved_at = CURRENT_TIMESTAMP,
                    claim_token_hash = '',
                    claim_expires_at = 0,
                    browser_session_hash = '',
                    browser_session_expires_at = 0,
                    csrf_token_hash = '',
                    updated_at = CURRENT_TIMESTAMP
                WHERE app_user_id = ?
                  AND status IN ('requested', 'denied')
                """,
                (approved_by_app_user_id, int(app_user_id)),
            )
            row = connection.execute(
                _REQUEST_QUERY + " WHERE r.app_user_id = ?",
                (int(app_user_id),),
            ).fetchone()
            if owns_connection:
                connection.commit()
        finally:
            if owns_connection:
                connection.close()
        if cursor.rowcount != 1:
            raise ValueError("onboarding request is not awaiting approval")
        if row is None:
            raise LookupError(f"onboarding request not found: {app_user_id}")
        return _request_from_row(row)

    def approve_self_service(self, *, app_user_id: int) -> OnboardingRequest:
        """Idempotently approve only a still-requested self-service signup."""

        if self.accounts.account_for_user(app_user_id) is not None:
            raise ValueError("onboarding cannot replace an existing Anki account")
        connection = self._transaction_connection or self.database.connect()
        owns_connection = self._transaction_connection is None
        try:
            connection.execute(
                """
                UPDATE user_onboarding_requests
                SET status = 'approved',
                    approved_by_app_user_id = NULL,
                    approved_at = CURRENT_TIMESTAMP,
                    claim_token_hash = '',
                    claim_expires_at = 0,
                    browser_session_hash = '',
                    browser_session_expires_at = 0,
                    csrf_token_hash = '',
                    updated_at = CURRENT_TIMESTAMP
                WHERE app_user_id = ? AND status = 'requested'
                """,
                (int(app_user_id),),
            )
            row = connection.execute(
                _REQUEST_QUERY + " WHERE r.app_user_id = ?",
                (int(app_user_id),),
            ).fetchone()
            if row is None:
                raise LookupError(
                    f"onboarding request not found: {app_user_id}"
                )
            request = _request_from_row(row)
            if request.status != "approved":
                raise ValueError("onboarding request is not eligible for self-service")
            if owns_connection:
                connection.commit()
        except Exception:
            if owns_connection:
                connection.rollback()
            raise
        finally:
            if owns_connection:
                connection.close()
        return request

    def deny(
        self,
        *,
        app_user_id: int,
        approved_by_app_user_id: int | None,
    ) -> OnboardingRequest:
        connection = self._transaction_connection or self.database.connect()
        owns_connection = self._transaction_connection is None
        try:
            cursor = connection.execute(
                """
                UPDATE user_onboarding_requests
                SET status = 'denied',
                    approved_by_app_user_id = ?,
                    approved_at = CURRENT_TIMESTAMP,
                    claim_token_hash = '',
                    claim_expires_at = 0,
                    browser_session_hash = '',
                    browser_session_expires_at = 0,
                    csrf_token_hash = '',
                    updated_at = CURRENT_TIMESTAMP
                WHERE app_user_id = ?
                  AND status IN ('requested', 'approved')
                """,
                (approved_by_app_user_id, int(app_user_id)),
            )
            row = connection.execute(
                _REQUEST_QUERY + " WHERE r.app_user_id = ?",
                (int(app_user_id),),
            ).fetchone()
            if owns_connection:
                connection.commit()
        finally:
            if owns_connection:
                connection.close()
        if cursor.rowcount != 1:
            raise ValueError("onboarding request can no longer be denied")
        if row is None:
            raise LookupError(f"onboarding request not found: {app_user_id}")
        return _request_from_row(row)

    def issue_claim(
        self,
        *,
        app_user_id: int,
        ttl_seconds: int,
    ) -> str:
        secret = secrets.token_urlsafe(32)
        with closing(self.database.connect()) as connection:
            cursor = connection.execute(
                """
                UPDATE user_onboarding_requests
                SET claim_token_hash = ?,
                    claim_expires_at = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE app_user_id = ?
                  AND status IN ('approved', 'configuring')
                """,
                (
                    _hash_secret(secret),
                    int(time.time()) + max(60, int(ttl_seconds)),
                    int(app_user_id),
                ),
            )
            connection.commit()
        if cursor.rowcount != 1:
            raise ValueError("onboarding request is not approved for a claim link")
        return f"{int(app_user_id)}.{secret}"

    def redeem_claim(
        self,
        token: str,
        *,
        session_ttl_seconds: int,
    ) -> OnboardingBrowserSession:
        app_user_id, secret = _parse_token(token)
        browser_secret = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        now = int(time.time())
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT claim_token_hash, claim_expires_at, status
                FROM user_onboarding_requests
                WHERE app_user_id = ?
                """,
                (app_user_id,),
            ).fetchone()
            if (
                row is None
                or str(row["status"]) not in {"approved", "configuring"}
                or int(row["claim_expires_at"]) < now
                or not _matches(secret, str(row["claim_token_hash"]))
            ):
                connection.rollback()
                raise PermissionError("onboarding claim link is invalid or expired")
            connection.execute(
                """
                UPDATE user_onboarding_requests
                SET claim_token_hash = '',
                    claim_expires_at = 0,
                    browser_session_hash = ?,
                    browser_session_expires_at = ?,
                    csrf_token_hash = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE app_user_id = ?
                """,
                (
                    _hash_secret(browser_secret),
                    now + max(300, int(session_ttl_seconds)),
                    _hash_secret(csrf_token),
                    app_user_id,
                ),
            )
            connection.commit()
        return OnboardingBrowserSession(
            request=self.request_by_app_user_id(app_user_id),
            cookie_value=f"{app_user_id}.{browser_secret}",
            csrf_token=csrf_token,
            max_age_seconds=max(300, int(session_ttl_seconds)),
        )

    def resolve_browser_session(
        self,
        cookie_value: str,
    ) -> OnboardingRequest | None:
        try:
            app_user_id, secret = _parse_token(cookie_value)
        except ValueError:
            return None
        with closing(self.database.connect()) as connection:
            row = connection.execute(
                """
                SELECT browser_session_hash, browser_session_expires_at
                FROM user_onboarding_requests
                WHERE app_user_id = ?
                """,
                (app_user_id,),
            ).fetchone()
        if (
            row is None
            or int(row["browser_session_expires_at"]) < int(time.time())
            or not _matches(secret, str(row["browser_session_hash"]))
        ):
            return None
        return self.request_by_app_user_id(app_user_id)

    def validate_csrf(self, app_user_id: int, csrf_token: str) -> bool:
        with closing(self.database.connect()) as connection:
            row = connection.execute(
                """
                SELECT csrf_token_hash, browser_session_expires_at
                FROM user_onboarding_requests
                WHERE app_user_id = ?
                """,
                (int(app_user_id),),
            ).fetchone()
        return bool(
            row is not None
            and int(row["browser_session_expires_at"]) >= int(time.time())
            and _matches(csrf_token, str(row["csrf_token_hash"]))
        )

    def select_language(
        self,
        *,
        app_user_id: int,
        defaults: LanguageProfileDefaults,
        deck_name: str,
        anki_runtime_id: str,
    ) -> OnboardingRequest:
        cleaned_deck = deck_name.strip() or defaults.deck_name
        connection = self._transaction_connection or self.database.connect()
        owns_connection = self._transaction_connection is None
        try:
            if owns_connection:
                connection.execute("BEGIN IMMEDIATE")
            request = connection.execute(
                """
                SELECT r.status,
                       r.selected_language_pack_id,
                       r.target_id,
                       i.provider_subject AS discord_user_id,
                       u.display_name
                FROM user_onboarding_requests r
                JOIN app_users u ON u.id = r.app_user_id
                JOIN external_identities i
                  ON i.app_user_id = r.app_user_id
                 AND i.provider = ?
                WHERE r.app_user_id = ?
                """,
                (DISCORD_IDENTITY_PROVIDER, int(app_user_id)),
            ).fetchone()
            if request is None or str(request["status"]) not in {
                "approved",
                "configuring",
            }:
                raise PermissionError("onboarding is not approved for configuration")
            discord_user_id = int(request["discord_user_id"])
            envelope = onboarding_account_envelope(
                app_user_id=app_user_id,
                discord_user_id=discord_user_id,
                display_label=str(request["display_name"]),
                anki_runtime_id=anki_runtime_id,
            )
            account = connection.execute(
                "SELECT * FROM anki_accounts WHERE app_user_id = ?",
                (int(app_user_id),),
            ).fetchone()
            if str(request["status"]) == "approved":
                if account is not None:
                    raise PermissionError(
                        "onboarding cannot replace an existing Anki account"
                    )
                if str(request["selected_language_pack_id"]) or str(
                    request["target_id"]
                ):
                    raise PermissionError(
                        "approved onboarding request contains stale configuration"
                    )
                connection.execute(
                    """
                    INSERT INTO anki_accounts (
                        account_id, app_user_id, display_label,
                        anki_runtime_id, anki_profile_name,
                        registration_status, sync_status
                    ) VALUES (?, ?, ?, ?, ?, 'unregistered', 'idle')
                    """,
                    (
                        envelope.account_id,
                        int(app_user_id),
                        envelope.display_label,
                        envelope.anki_runtime_id,
                        envelope.anki_profile_name,
                    ),
                )
            else:
                current_account = (
                    account_from_row(account) if account is not None else None
                )
                if not envelope.matches(current_account):
                    raise PermissionError(
                        "onboarding account changed or was replaced"
                    )
            account_id = envelope.account_id
            target_id = (
                f"onboard-{int(discord_user_id)}-"
                f"{defaults.language_pack_id}"
            )
            target = connection.execute(
                """
                SELECT * FROM study_targets
                WHERE target_id = ?
                """,
                (target_id,),
            ).fetchone()
            if target is None:
                if (
                    str(request["status"]) == "configuring"
                    and str(request["target_id"]) == target_id
                ):
                    raise LookupError("onboarding target is missing")
                connection.execute(
                    """
                    INSERT INTO study_targets (
                        target_id, app_user_id, anki_account_id, display_name,
                        source_language, target_language, language_pack_id,
                        card_template_id, deck_name, lookup_deck_name,
                        model_name, enabled, default_for_language
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, 0, 0)
                    """,
                    (
                        target_id,
                        int(app_user_id),
                        account_id,
                        defaults.display_name,
                        defaults.source_language,
                        defaults.target_language,
                        defaults.language_pack_id,
                        defaults.card_template_id,
                        cleaned_deck,
                        defaults.model_name,
                    ),
                )
            else:
                if (
                    target["app_user_id"] != int(app_user_id)
                    or str(target["anki_account_id"]) != account_id
                    or str(target["language_pack_id"])
                    != defaults.language_pack_id
                    or bool(target["enabled"])
                    or bool(target["default_for_language"])
                ):
                    raise PermissionError(
                        "onboarding target changed or belongs to another account"
                    )
            connection.execute(
                """
                UPDATE user_onboarding_requests
                SET status = 'configuring',
                    selected_language_pack_id = ?,
                    target_id = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE app_user_id = ?
                """,
                (defaults.language_pack_id, target_id, int(app_user_id)),
            )
            if owns_connection:
                connection.commit()
        except Exception:
            if owns_connection:
                connection.rollback()
            raise
        finally:
            if owns_connection:
                connection.close()
        return self.request_by_app_user_id(app_user_id)

    def complete_registration_and_enqueue(
        self,
        *,
        app_user_id: int,
        registration_payload: object,
    ) -> tuple[AnkiAccount, AnkiUserSyncQueueJob]:
        """Atomically activate the initial target and queue its first sync."""

        registration_payload = registration_sync_state(registration_payload)
        payload_json = json.dumps(
            registration_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        connection = self._transaction_connection or self.database.connect()
        owns_connection = self._transaction_connection is None
        try:
            if owns_connection:
                connection.execute("BEGIN IMMEDIATE")
            request = connection.execute(
                """
                SELECT r.status, r.target_id, r.selected_language_pack_id,
                       i.provider_subject AS discord_user_id,
                       u.display_name
                FROM user_onboarding_requests r
                JOIN app_users u ON u.id = r.app_user_id
                JOIN external_identities i
                  ON i.app_user_id = r.app_user_id
                 AND i.provider = ?
                WHERE r.app_user_id = ?
                """,
                (DISCORD_IDENTITY_PROVIDER, int(app_user_id)),
            ).fetchone()
            if (
                request is None
                or str(request["status"]) != "configuring"
                or not str(request["target_id"])
            ):
                raise PermissionError("onboarding target is not ready for registration")
            account_row = connection.execute(
                "SELECT * FROM anki_accounts WHERE app_user_id = ?",
                (int(app_user_id),),
            ).fetchone()
            account = (
                account_from_row(account_row)
                if account_row is not None
                else None
            )
            if account is None:
                raise LookupError("onboarding account is missing")
            envelope = onboarding_account_envelope(
                app_user_id=app_user_id,
                discord_user_id=int(request["discord_user_id"]),
                display_label=str(request["display_name"]),
                anki_runtime_id=account.anki_runtime_id,
            )
            if not envelope.matches(account):
                raise PermissionError(
                    "onboarding account changed or was replaced"
                )
            target = connection.execute(
                "SELECT * FROM study_targets WHERE target_id = ?",
                (str(request["target_id"]),),
            ).fetchone()
            if target is None:
                raise LookupError("onboarding target is missing")
            if (
                target["app_user_id"] != int(app_user_id)
                or str(target["anki_account_id"]) != envelope.account_id
                or str(target["language_pack_id"])
                != str(request["selected_language_pack_id"])
                or bool(target["enabled"])
                or bool(target["default_for_language"])
            ):
                raise PermissionError(
                    "onboarding target changed or was replaced"
                )
            selection = connection.execute(
                """
                SELECT 1 FROM study_target_selections
                WHERE app_user_id = ?
                """,
                (int(app_user_id),),
            ).fetchone()
            if selection is not None:
                raise PermissionError(
                    "onboarding cannot replace an existing target selection"
                )
            account_cursor = connection.execute(
                """
                UPDATE anki_accounts
                SET registration_status = 'syncing',
                    sync_status = 'idle',
                    last_sync_error = '',
                    registration_payload_json = ?,
                    anki_profile_name = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE app_user_id = ?
                  AND account_id = ?
                  AND registration_status = 'unregistered'
                  AND sync_status = 'idle'
                  AND last_sync_at = ''
                  AND last_sync_error = ''
                  AND registration_payload_json = '{}'
                  AND created_at = updated_at
                """,
                (
                    payload_json,
                    new_anki_account_profile_name(int(app_user_id)),
                    int(app_user_id),
                    envelope.account_id,
                ),
            )
            if account_cursor.rowcount != 1:
                raise PermissionError(
                    "onboarding account changed before registration publication"
                )
            connection.execute(
                """
                UPDATE study_targets
                SET default_for_language = 0,
                    updated_at = CURRENT_TIMESTAMP
                WHERE app_user_id = ?
                  AND language_pack_id = ?
                  AND target_id <> ?
                """,
                (
                    int(app_user_id),
                    str(request["selected_language_pack_id"]),
                    str(request["target_id"]),
                ),
            )
            target_cursor = connection.execute(
                """
                UPDATE study_targets
                SET enabled = 1,
                    default_for_language = 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE target_id = ? AND app_user_id = ?
                """,
                (str(request["target_id"]), int(app_user_id)),
            )
            if target_cursor.rowcount != 1:
                raise LookupError("onboarding target is missing")
            connection.execute(
                """
                INSERT INTO study_target_selections (app_user_id, target_id)
                VALUES (?, ?)
                ON CONFLICT(app_user_id) DO UPDATE SET
                    target_id = excluded.target_id,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (int(app_user_id), str(request["target_id"])),
            )
            request_cursor = connection.execute(
                """
                UPDATE user_onboarding_requests
                SET status = 'syncing', updated_at = CURRENT_TIMESTAMP
                WHERE app_user_id = ?
                  AND status = 'configuring'
                  AND target_id = ?
                  AND selected_language_pack_id = ?
                """,
                (
                    int(app_user_id),
                    str(request["target_id"]),
                    str(request["selected_language_pack_id"]),
                ),
            )
            if request_cursor.rowcount != 1:
                raise PermissionError(
                    "onboarding request changed before registration publication"
                )
            job = self.sync_queue.enqueue_in_transaction(
                connection,
                app_user_id=app_user_id,
                profile_count=1,
            )
            if owns_connection:
                connection.commit()
        except Exception:
            if owns_connection:
                connection.rollback()
            raise
        finally:
            if owns_connection:
                connection.close()
        account = self.accounts.account_for_user(app_user_id)
        if account is None:
            raise RuntimeError("registered onboarding account was not persisted")
        return account, job

    def refresh_completed(self, *, app_user_id: int | None = None) -> None:
        where = "AND r.app_user_id = ?" if app_user_id is not None else ""
        params = (int(app_user_id),) if app_user_id is not None else ()
        with closing(self.database.connect()) as connection:
            connection.execute(
                f"""
                UPDATE user_onboarding_requests AS r
                SET status = 'completed', updated_at = CURRENT_TIMESTAMP
                WHERE r.status = 'syncing'
                  {where}
                  AND EXISTS (
                      SELECT 1 FROM anki_accounts a
                      WHERE a.app_user_id = r.app_user_id
                        AND a.registration_status = 'registered'
                        AND a.sync_status = 'succeeded'
                  )
                  AND EXISTS (
                      SELECT 1 FROM study_targets t
                      WHERE t.target_id = r.target_id
                        AND t.app_user_id = r.app_user_id
                        AND t.enabled = 1
                  )
                """,
                params,
            )
            connection.commit()


_REQUEST_QUERY = """
SELECT r.app_user_id,
       i.provider_subject AS discord_user_id,
       u.display_name,
       r.status,
       r.selected_language_pack_id,
       r.target_id,
       COALESCE(a.sync_status, '') AS sync_status,
       COALESCE(a.last_sync_error, '') AS sync_error
FROM user_onboarding_requests r
JOIN app_users u ON u.id = r.app_user_id
JOIN external_identities i
  ON i.app_user_id = r.app_user_id
 AND i.provider = 'discord'
LEFT JOIN anki_accounts a ON a.app_user_id = r.app_user_id
"""


def _request_from_row(row: sqlite3.Row) -> OnboardingRequest:
    return OnboardingRequest(
        app_user_id=int(row["app_user_id"]),
        discord_user_id=int(row["discord_user_id"]),
        display_name=str(row["display_name"]),
        status=str(row["status"]),
        selected_language_pack_id=str(row["selected_language_pack_id"]),
        target_id=str(row["target_id"]),
        sync_status=str(row["sync_status"]),
        sync_error=str(row["sync_error"]),
    )


def _hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _matches(secret: str, expected_hash: str) -> bool:
    return bool(expected_hash) and secrets.compare_digest(
        _hash_secret(secret),
        expected_hash,
    )


def _parse_token(value: str) -> tuple[int, str]:
    subject, separator, secret = value.strip().partition(".")
    if not separator or not subject.isdecimal() or not secret:
        raise ValueError("invalid onboarding token")
    return int(subject), secret
