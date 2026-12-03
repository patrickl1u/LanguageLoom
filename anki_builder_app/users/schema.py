"""Canonical multi-user SQLite schema definitions."""

from __future__ import annotations

import hashlib
import sqlite3

from anki_builder_app.persistence.sqlite import Migration

from .account_access_modes import add_account_access_modes
from .auto_split_mutation_schema import create_auto_split_mutation_schema
from .retired_account_schema import create_retired_account_schema
from .account_profile_names import add_account_profile_names
from .audit_schema import create_audit_event_schema
from .audio_refresh_schema import create_audio_refresh_tables
from .audio_refresh_recovery import restore_archived_history
from .legacy_accounts import migrate_legacy_accounts
from .legacy_profiles import migrate_legacy_profiles
from .legacy_registration import migrate_legacy_registration_sessions
from .legacy_sync_queue import migrate_legacy_sync_queue
from .legacy_web_projections import retire_legacy_web_projections
from .mirror_snapshot_schema import create_mirror_snapshot_schema
from .onboarding_schema import create_onboarding_schema
from .operator_session_schema import (
    add_operator_session_csrf_tokens,
    create_operator_session_schema,
    remove_operator_session_actor_identity,
)
from .registration_instance_lifecycle import add_registration_instance_lifecycle
from .sync_queue_leases import add_sync_queue_leases
from .sync_queue_work_kinds import add_sync_queue_work_kinds
from .mutation_outcome_schema import create_mutation_outcome_schema
from .mutation_postcondition_schema import add_mutation_postconditions
from .mutation_intent_schema import add_mutation_intent_fence
from .server_download_recovery_schema import (
    create_server_download_recovery_schema,
    migrate_server_download_recovery_to_destination,
    reserve_active_server_download_recovery_destinations,
    use_configured_server_download_recovery_destination,
)


def _create_audio_refresh_schema(connection: sqlite3.Connection) -> None:
    """Compose the additive feature migration with cancelled archive recovery."""
    create_audio_refresh_tables(connection)
    restore_archived_history(connection)


def _create_canonical_user_schema(connection: sqlite3.Connection) -> None:
    statements = (
        """
        CREATE TABLE app_users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            display_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'disabled')),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE external_identities (
            app_user_id INTEGER NOT NULL,
            provider TEXT NOT NULL,
            provider_subject TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(provider, provider_subject),
            UNIQUE(app_user_id, provider),
            FOREIGN KEY(app_user_id) REFERENCES app_users(id) ON DELETE CASCADE
        )
        """,
        """
        CREATE TABLE anki_accounts (
            account_id TEXT PRIMARY KEY,
            app_user_id INTEGER UNIQUE,
            display_label TEXT NOT NULL DEFAULT '',
            anki_connect_url TEXT NOT NULL,
            registration_status TEXT NOT NULL DEFAULT 'unregistered',
            sync_status TEXT NOT NULL DEFAULT 'idle',
            last_sync_at TEXT NOT NULL DEFAULT '',
            last_sync_error TEXT NOT NULL DEFAULT '',
            registration_payload_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(app_user_id) REFERENCES app_users(id) ON DELETE CASCADE
        )
        """,
        """
        CREATE TABLE study_targets (
            target_id TEXT PRIMARY KEY,
            app_user_id INTEGER,
            anki_account_id TEXT NOT NULL,
            display_name TEXT NOT NULL,
            source_language TEXT NOT NULL,
            target_language TEXT NOT NULL,
            language_pack_id TEXT NOT NULL,
            card_template_id TEXT NOT NULL,
            deck_name TEXT NOT NULL,
            lookup_deck_name TEXT NOT NULL DEFAULT '',
            model_name TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0, 1)),
            default_for_language INTEGER NOT NULL DEFAULT 0 CHECK(default_for_language IN (0, 1)),
            guild_id TEXT,
            channel_id TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(app_user_id) REFERENCES app_users(id) ON DELETE CASCADE,
            FOREIGN KEY(anki_account_id) REFERENCES anki_accounts(account_id) ON DELETE RESTRICT
        )
        """,
        """
        CREATE UNIQUE INDEX uq_study_targets_user_language_default
        ON study_targets(app_user_id, language_pack_id)
        WHERE app_user_id IS NOT NULL AND enabled = 1 AND default_for_language = 1
        """,
        """
        CREATE UNIQUE INDEX uq_study_targets_system_language_default
        ON study_targets(language_pack_id)
        WHERE app_user_id IS NULL AND enabled = 1 AND default_for_language = 1
        """,
        """
        CREATE INDEX idx_study_targets_user_language
        ON study_targets(app_user_id, language_pack_id, enabled)
        """,
        """
        CREATE TABLE study_target_selections (
            app_user_id INTEGER PRIMARY KEY,
            target_id TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(app_user_id) REFERENCES app_users(id) ON DELETE CASCADE,
            FOREIGN KEY(target_id) REFERENCES study_targets(target_id) ON DELETE CASCADE
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS anki_user_sync_queue (
            id TEXT PRIMARY KEY,
            app_user_id INTEGER NOT NULL,
            status TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 3,
            error_text TEXT NOT NULL DEFAULT '',
            profile_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            started_at TEXT NOT NULL DEFAULT '',
            finished_at TEXT NOT NULL DEFAULT '',
            FOREIGN KEY(app_user_id) REFERENCES app_users(id) ON DELETE CASCADE
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_anki_user_sync_queue_ready
        ON anki_user_sync_queue(status, created_at)
        """,
        """
        CREATE TABLE IF NOT EXISTS web_registration_instances (
            id TEXT PRIMARY KEY,
            anki_connect_url TEXT NOT NULL,
            vnc_host TEXT NOT NULL,
            vnc_port INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS web_registration_sessions (
            id TEXT PRIMARY KEY,
            web_session_id TEXT NOT NULL,
            app_user_id INTEGER NOT NULL,
            instance_id TEXT NOT NULL,
            token_hash TEXT NOT NULL,
            status TEXT NOT NULL,
            started_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            ended_at TEXT NOT NULL DEFAULT '',
            FOREIGN KEY(app_user_id) REFERENCES app_users(id) ON DELETE CASCADE,
            FOREIGN KEY(instance_id) REFERENCES web_registration_instances(id)
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_web_registration_sessions_active
        ON web_registration_sessions(status, instance_id, started_at)
        """,
    )
    for statement in statements:
        connection.execute(statement)
    create_operator_session_schema(connection)


def _assign_accounts_to_anki_runtimes(connection: sqlite3.Connection) -> None:
    """Move endpoint ownership out of accounts and into stable runtime records."""

    connection.execute(
        """
        CREATE TABLE anki_runtimes (
            runtime_id TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            anki_connect_url TEXT NOT NULL UNIQUE,
            enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0, 1)),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    urls = [
        str(row[0]).strip()
        for row in connection.execute(
            """
            SELECT DISTINCT anki_connect_url
            FROM anki_accounts
            WHERE TRIM(anki_connect_url) <> ''
            ORDER BY anki_connect_url
            """
        )
    ]
    runtime_ids: dict[str, str] = {}
    for index, url in enumerate(urls):
        runtime_id = (
            "primary"
            if len(urls) == 1
            else f"runtime-{hashlib.sha256(url.encode('utf-8')).hexdigest()[:12]}"
        )
        runtime_ids[url] = runtime_id
        connection.execute(
            """
            INSERT INTO anki_runtimes (
                runtime_id, display_name, anki_connect_url, enabled
            ) VALUES (?, ?, ?, 1)
            """,
            (runtime_id, f"Anki Runtime {index + 1}", url),
        )

    connection.execute(
        """
        ALTER TABLE anki_accounts
        ADD COLUMN anki_runtime_id TEXT
        REFERENCES anki_runtimes(runtime_id) ON DELETE RESTRICT
        """
    )
    for url, runtime_id in runtime_ids.items():
        connection.execute(
            """
            UPDATE anki_accounts
            SET anki_runtime_id = ?
            WHERE anki_connect_url = ?
            """,
            (runtime_id, url),
        )

    empty_accounts = connection.execute(
        """
        SELECT COUNT(*)
        FROM anki_accounts
        WHERE anki_runtime_id IS NULL
        """
    ).fetchone()
    if empty_accounts is not None and int(empty_accounts[0]) > 0:
        default_url = "http://127.0.0.1:8765"
        runtime_id = "primary"
        connection.execute(
            """
            INSERT OR IGNORE INTO anki_runtimes (
                runtime_id, display_name, anki_connect_url, enabled
            ) VALUES (?, 'Primary Anki Runtime', ?, 1)
            """,
            (runtime_id, default_url),
        )
        connection.execute(
            """
            UPDATE anki_accounts
            SET anki_runtime_id = ?
            WHERE anki_runtime_id IS NULL
            """,
            (runtime_id,),
        )

    connection.execute(
        """
        INSERT OR IGNORE INTO anki_runtimes (
            runtime_id, display_name, anki_connect_url, enabled
        ) VALUES (
            'primary', 'Primary Anki Runtime', 'http://127.0.0.1:8765', 1
        )
        """
    )
    connection.execute(
        """
        CREATE TRIGGER anki_accounts_require_runtime_insert
        BEFORE INSERT ON anki_accounts
        WHEN NEW.anki_runtime_id IS NULL OR TRIM(NEW.anki_runtime_id) = ''
        BEGIN
            SELECT RAISE(ABORT, 'anki_runtime_id is required');
        END
        """
    )
    connection.execute(
        """
        CREATE TRIGGER anki_accounts_require_runtime_update
        BEFORE UPDATE OF anki_runtime_id ON anki_accounts
        WHEN NEW.anki_runtime_id IS NULL OR TRIM(NEW.anki_runtime_id) = ''
        BEGIN
            SELECT RAISE(ABORT, 'anki_runtime_id is required');
        END
        """
    )
    connection.execute("ALTER TABLE anki_accounts DROP COLUMN anki_connect_url")
    connection.execute(
        "CREATE INDEX idx_anki_accounts_runtime ON anki_accounts(anki_runtime_id)"
    )


def _normalize_retired_deck_defaults(connection: sqlite3.Connection) -> None:
    """Replace exact retired defaults without affecting user-chosen deck names."""

    replacements = (
        ("chinese", "Chinese::Discord Additions", "Chinese"),
        ("japanese", "Japanese::Discord Additions", "Japanese"),
    )
    for language_pack_id, retired_name, current_name in replacements:
        connection.execute(
            """
            UPDATE study_targets
            SET deck_name = ?, updated_at = CURRENT_TIMESTAMP
            WHERE language_pack_id = ? AND deck_name = ?
            """,
            (current_name, language_pack_id, retired_name),
        )
        connection.execute(
            """
            UPDATE study_targets
            SET lookup_deck_name = ?, updated_at = CURRENT_TIMESTAMP
            WHERE language_pack_id = ? AND lookup_deck_name = ?
            """,
            (current_name, language_pack_id, retired_name),
        )


def _add_last_successful_sync(connection: sqlite3.Connection) -> None:
    # Historical last_sync_at also records failures and scheduling. Do not
    # manufacture success evidence from it, even for currently ready accounts.
    connection.execute(
        "ALTER TABLE anki_accounts ADD COLUMN last_successful_sync_at "
        "TEXT NOT NULL DEFAULT ''"
    )


def _create_registration_connections(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE web_registration_connections (
            session_id TEXT PRIMARY KEY REFERENCES web_registration_sessions(id) ON DELETE CASCADE,
            connection_id TEXT NOT NULL UNIQUE,
            app_user_id INTEGER NOT NULL UNIQUE REFERENCES app_users(id) ON DELETE CASCADE,
            token_hash TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE web_registration_resets (
            instance_id TEXT PRIMARY KEY REFERENCES web_registration_instances(id),
            deployment_uid TEXT NOT NULL,
            pod_name TEXT NOT NULL,
            pod_uid TEXT NOT NULL
        )
        """
    )
    connection.execute(
        "ALTER TABLE web_registration_instances "
        "ADD COLUMN completed_reset_token TEXT NOT NULL DEFAULT ''"
    )
    connection.execute(
        """
        UPDATE web_registration_instances
        SET lifecycle_status = 'cleanup_required',
            cleanup_error = 'Full desktop replacement required after upgrade'
        WHERE lifecycle_status = 'available'
        """
    )


def _create_registration_admission_queue(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE web_registration_admissions (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            id TEXT NOT NULL UNIQUE,
            app_user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
            web_session_id TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN (
                'waiting', 'turn_ready', 'signing_in',
                'completed', 'canceled', 'expired', 'failed'
            )),
            instance_id TEXT NOT NULL DEFAULT '',
            session_id TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            offered_at TEXT NOT NULL DEFAULT '',
            accepted_at TEXT NOT NULL DEFAULT '',
            ended_at TEXT NOT NULL DEFAULT '',
            failure_code TEXT NOT NULL DEFAULT ''
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE web_registration_publications (
            session_id TEXT PRIMARY KEY REFERENCES web_registration_sessions(id),
            app_user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
            sync_job_id TEXT NOT NULL REFERENCES anki_user_sync_queue(id),
            published_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE onboarding_admission_control (
            singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
            paused INTEGER NOT NULL CHECK(paused IN (0, 1)),
            updated_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        "INSERT INTO onboarding_admission_control(singleton, paused, updated_at) "
        "VALUES (1, 0, CURRENT_TIMESTAMP)"
    )
    connection.execute(
        """
        CREATE UNIQUE INDEX uq_web_registration_admissions_user_outstanding
        ON web_registration_admissions(app_user_id)
        WHERE status IN ('waiting', 'turn_ready', 'signing_in')
        """
    )
    connection.execute(
        """
        CREATE UNIQUE INDEX uq_web_registration_admissions_instance_outstanding
        ON web_registration_admissions(instance_id)
        WHERE status IN ('turn_ready', 'signing_in')
        """
    )
    connection.execute(
        """
        CREATE INDEX idx_web_registration_admissions_fifo
        ON web_registration_admissions(status, sequence)
        """
    )
    connection.execute(
        """
        UPDATE web_registration_instances
        SET lifecycle_status = 'cleanup_required',
            cleanup_error = 'conflicting registration sessions quarantined during queue upgrade'
        WHERE reserved_session_id IN (
            SELECT id FROM web_registration_sessions
            WHERE status IN ('active', 'finishing')
              AND (
                  app_user_id IN (
                      SELECT app_user_id FROM web_registration_sessions
                      WHERE status IN ('active', 'finishing')
                      GROUP BY app_user_id HAVING COUNT(*) > 1
                  )
                  OR instance_id IN (
                      SELECT instance_id FROM web_registration_sessions
                      WHERE status IN ('active', 'finishing')
                      GROUP BY instance_id HAVING COUNT(*) > 1
                  )
              )
        )
        """
    )
    connection.execute(
        """
        UPDATE web_registration_sessions
        SET status = 'expired', ended_at = CURRENT_TIMESTAMP,
            last_seen_at = CURRENT_TIMESTAMP
        WHERE status IN ('active', 'finishing')
          AND (
              app_user_id IN (
                  SELECT app_user_id FROM web_registration_sessions
                  WHERE status IN ('active', 'finishing')
                  GROUP BY app_user_id HAVING COUNT(*) > 1
              )
              OR instance_id IN (
                  SELECT instance_id FROM web_registration_sessions
                  WHERE status IN ('active', 'finishing')
                  GROUP BY instance_id HAVING COUNT(*) > 1
              )
          )
        """
    )
    connection.execute(
        """
        INSERT INTO web_registration_admissions (
            id, app_user_id, web_session_id, status, instance_id, session_id,
            created_at, last_seen_at, accepted_at
        )
        SELECT 'legacy-' || s.id, s.app_user_id, s.web_session_id, 'signing_in',
               s.instance_id, s.id, s.started_at, s.last_seen_at, s.started_at
        FROM web_registration_sessions s
        WHERE s.status IN ('active', 'finishing')
        ORDER BY s.started_at, s.id
        """
    )


def _create_discord_server_routing(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE discord_server_routes (
            guild_id TEXT NOT NULL,
            route_kind TEXT NOT NULL CHECK(route_kind IN (
                'auto_add', 'auto_translate'
            )),
            channel_id TEXT NOT NULL,
            configured_by_discord_user_id TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(guild_id, route_kind, channel_id)
        )
        """
    )
    connection.execute(
        """
        CREATE INDEX idx_discord_server_routes_channel
        ON discord_server_routes(guild_id, channel_id, route_kind)
        """
    )
    connection.execute(
        """
        CREATE TABLE discord_server_routing_migrations (
            guild_id TEXT PRIMARY KEY,
            migrated_at TEXT NOT NULL
        )
        """
    )


def _preserve_profile_channel_routes(connection: sqlite3.Connection) -> None:
    """Snapshot only pre-upgrade bindings; new targets never opt a server in."""

    # Older routing rows did not retain explicit disables. Do not infer consent
    # from a missing row in an already-initialized guild during an upgrade.
    connection.execute(
        "ALTER TABLE discord_server_routing_migrations ADD COLUMN "
        "profile_import_blocked INTEGER NOT NULL DEFAULT 0"
    )
    connection.execute(
        "UPDATE discord_server_routing_migrations SET profile_import_blocked = 1"
    )
    connection.execute("""
        CREATE TABLE discord_legacy_auto_add_routes (
            target_id TEXT PRIMARY KEY REFERENCES study_targets(target_id) ON DELETE CASCADE,
            app_user_id INTEGER REFERENCES app_users(id) ON DELETE CASCADE,
            anki_account_id TEXT NOT NULL,
            source_guild_id TEXT,
            channel_id TEXT NOT NULL,
            resolved_guild_id TEXT NOT NULL DEFAULT ''
        )
    """)
    connection.execute("""
        INSERT INTO discord_legacy_auto_add_routes (
            target_id, app_user_id, anki_account_id, source_guild_id, channel_id
        )
        SELECT target_id, app_user_id, anki_account_id, guild_id, channel_id
        FROM study_targets
        WHERE enabled = 1 AND channel_id IS NOT NULL AND channel_id != ''
    """)


def _create_voice_preferences(connection: sqlite3.Connection) -> None:
    """Preserve existing users once; later users get the catalog's new default."""

    connection.execute("""
        CREATE TABLE user_voice_preferences (
            app_user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
            language_id TEXT NOT NULL,
            preset_id TEXT NOT NULL,
            PRIMARY KEY (app_user_id, language_id)
        )
    """)
    connection.execute("""
        INSERT INTO user_voice_preferences (app_user_id, language_id, preset_id)
        SELECT id, 'zh', 'zh-index-current' FROM app_users
    """)


def _add_example_difficulty(connection: sqlite3.Connection) -> None:
    """Keep every existing target advanced; creation sets new Chinese targets beginner."""

    connection.execute(
        "ALTER TABLE study_targets ADD COLUMN example_difficulty TEXT NOT NULL "
        "DEFAULT 'advanced' CHECK(example_difficulty IN ('beginner', 'advanced'))"
    )


def _create_profile_preferences(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE profile_preferences (
            target_id TEXT PRIMARY KEY REFERENCES study_targets(target_id) ON DELETE CASCADE,
            voice_id TEXT NOT NULL,
            chinese_display TEXT NOT NULL DEFAULT 'both'
                CHECK(chinese_display IN ('both', 'simplified', 'traditional')),
            revision INTEGER NOT NULL DEFAULT 0
        )
    """)
    connection.execute("""
        INSERT INTO profile_preferences (target_id, voice_id)
        SELECT t.target_id, COALESCE(v.preset_id, 'zh-edge-yunjhe')
        FROM study_targets t LEFT JOIN user_voice_preferences v
        ON v.app_user_id = t.app_user_id AND v.language_id = 'zh'
        WHERE t.language_pack_id = 'chinese'
    """)


def _index_sync_queue_history(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE INDEX idx_anki_user_sync_queue_user_kind_status "
        "ON anki_user_sync_queue(app_user_id, work_kind, status)"
    )
    connection.execute(
        "CREATE INDEX idx_anki_user_sync_queue_created "
        "ON anki_user_sync_queue(created_at DESC)"
    )


USER_MIGRATIONS = (
    Migration(1, "create canonical multi-user schema", _create_canonical_user_schema),
    Migration(2, "migrate legacy study profiles", migrate_legacy_profiles),
    Migration(3, "migrate registered Anki accounts", migrate_legacy_accounts),
    Migration(4, "migrate sync queue ownership", migrate_legacy_sync_queue),
    Migration(5, "migrate registration session ownership", migrate_legacy_registration_sessions),
    Migration(6, "retire legacy web projections", retire_legacy_web_projections),
    Migration(7, "create operator session audit storage", create_operator_session_schema),
    Migration(8, "add operator session csrf tokens", add_operator_session_csrf_tokens),
    Migration(9, "assign accounts to stable Anki runtimes", _assign_accounts_to_anki_runtimes),
    Migration(10, "add sync queue claim leases", add_sync_queue_leases),
    Migration(11, "bind accounts to Anki profile names", add_account_profile_names),
    Migration(12, "create approved onboarding state", create_onboarding_schema),
    Migration(13, "normalize retired deck defaults", _normalize_retired_deck_defaults),
    Migration(14, "create canonical audit events", create_audit_event_schema),
    Migration(
        15,
        "add registration instance cleanup lifecycle",
        add_registration_instance_lifecycle,
    ),
    Migration(
        16,
        "remove operator session actor identity",
        remove_operator_session_actor_identity,
    ),
    Migration(17, "add Anki account access modes", add_account_access_modes),
    Migration(18, "create Anki mirror snapshots", create_mirror_snapshot_schema),
    Migration(19, "add Anki sync queue work kinds", add_sync_queue_work_kinds),
    Migration(20, "create Anki mutation outcomes", create_mutation_outcome_schema),
    Migration(
        21,
        "create Auto-Split family mutation journal",
        create_auto_split_mutation_schema,
    ),
    Migration(
        22,
        "enforce one unresolved Anki mutation intent per user",
        add_mutation_intent_fence,
    ),
    Migration(
        23,
        "add durable Anki mutation postconditions",
        add_mutation_postconditions,
    ),
    Migration(
        24,
        "create durable server-download recoveries",
        create_server_download_recovery_schema,
    ),
    Migration(
        25,
        "migrate profile recovery to a dedicated destination",
        migrate_server_download_recovery_to_destination,
    ),
    Migration(
        26,
        "reserve active server-download recovery destinations",
        reserve_active_server_download_recovery_destinations,
    ),
    Migration(27, "retain replaced Anki account bindings", create_retired_account_schema),
    Migration(28, "record successful collection sync separately", _add_last_successful_sync),
    Migration(29, "fence registration VNC connections", _create_registration_connections),
    Migration(30, "create durable registration admission queue", _create_registration_admission_queue),
    Migration(31, "create explicit Discord server routing", _create_discord_server_routing),
    Migration(32, "preserve legacy profile channel routing", _preserve_profile_channel_routes),
    Migration(33, "preserve existing users' Chinese voice preferences", _create_voice_preferences),
    Migration(34, "preserve existing Chinese example ranking", _add_example_difficulty),
    Migration(35, "initialize independent Chinese profile preferences", _create_profile_preferences),
    Migration(36, "index sync queue reconciliation and history", _index_sync_queue_history),
    Migration(37, "create durable owner-scoped audio refresh", _create_audio_refresh_schema),
    Migration(
        38,
        "use the configured profile recovery destination",
        use_configured_server_download_recovery_destination,
    ),
)
