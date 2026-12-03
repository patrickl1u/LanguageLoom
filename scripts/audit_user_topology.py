"""Inspect canonical user ownership without exposing user or profile identifiers."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import sqlite3
import stat
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence


FORMAT_VERSION = "anki-builder-user-topology-v1"
_REQUIRED_TABLES = frozenset(
    {
        "app_users",
        "external_identities",
        "anki_runtimes",
        "anki_accounts",
        "study_targets",
        "study_target_selections",
    }
)


@dataclass(frozen=True, slots=True)
class UserTopologyInspection:
    """Private leaves and their safe aggregate projection."""

    counts: dict[str, int]
    identity_set_sha256: str
    topology_sha256: str
    routing_sha256: str
    target_sha256: str
    leaves: dict[str, str]

    def public_document(self) -> dict[str, object]:
        """Return the content-free document safe for logs and receipts."""

        return {
            "format_version": FORMAT_VERSION,
            "counts": dict(sorted(self.counts.items())),
            "identity_set_sha256": self.identity_set_sha256,
            "routing_sha256": self.routing_sha256,
            "target_sha256": self.target_sha256,
            "topology_sha256": self.topology_sha256,
        }


def inspect_user_topology(
    database_path: str | Path,
    *,
    key: bytes,
) -> UserTopologyInspection:
    """Return a keyed, content-free ownership inspection for one database."""

    database = Path(database_path).resolve()
    if not database.is_file():
        raise FileNotFoundError(f"runtime database not found: {database}")
    secret = _validated_key(key)
    with closing(
        sqlite3.connect(
            f"{database.as_uri()}?mode=ro",
            uri=True,
            timeout=30.0,
        )
    ) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("BEGIN")
        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        missing = _REQUIRED_TABLES - tables
        if missing:
            raise RuntimeError(
                f"runtime database is missing canonical tables: {sorted(missing)}"
            )
        quick_check = [
            str(row[0]) for row in connection.execute("PRAGMA quick_check")
        ]
        if quick_check != ["ok"]:
            raise RuntimeError("runtime database failed SQLite quick_check")
        foreign_key_violations = sum(
            1 for _row in connection.execute("PRAGMA foreign_key_check")
        )
        if foreign_key_violations:
            raise RuntimeError(
                "runtime database contains foreign-key violations: "
                f"{foreign_key_violations}"
            )
        return _inspect_connection(connection, secret)


def compare_user_topologies(
    before_path: str | Path,
    after_path: str | Path,
    *,
    key: bytes,
) -> dict[str, object]:
    """Compare two databases without returning the identities that changed."""

    before = inspect_user_topology(before_path, key=key)
    after = inspect_user_topology(after_path, key=key)
    before_tokens = set(before.leaves)
    after_tokens = set(after.leaves)
    shared = before_tokens & after_tokens
    unchanged = sum(
        before.leaves[token] == after.leaves[token] for token in shared
    )
    return {
        "format_version": FORMAT_VERSION,
        "routing_unchanged": before.routing_sha256 == after.routing_sha256,
        "target_unchanged": before.target_sha256 == after.target_sha256,
        "topology_unchanged": before.topology_sha256 == after.topology_sha256,
        "counts": {
            "added_users": len(after_tokens - before_tokens),
            "changed_users": len(shared) - unchanged,
            "removed_users": len(before_tokens - after_tokens),
            "unchanged_users": unchanged,
        },
        "before": before.public_document(),
        "after": after.public_document(),
    }


def _inspect_connection(
    connection: sqlite3.Connection,
    key: bytes,
) -> UserTopologyInspection:
    users = connection.execute(
        "SELECT id, status FROM app_users ORDER BY id"
    ).fetchall()
    identities = connection.execute(
        """
        SELECT app_user_id, provider, provider_subject
        FROM external_identities
        ORDER BY app_user_id, provider, provider_subject
        """
    ).fetchall()
    runtimes = connection.execute(
        """
        SELECT runtime_id, display_name, anki_connect_url, enabled
        FROM anki_runtimes
        ORDER BY runtime_id
        """
    ).fetchall()
    accounts = connection.execute(
        """
        SELECT app_user_id, anki_runtime_id, anki_profile_name,
               registration_status, sync_status, registration_payload_json,
               display_label, access_mode, account_id
        FROM anki_accounts
        ORDER BY app_user_id, account_id
        """
    ).fetchall()
    targets = connection.execute(
        """
        SELECT app_user_id, target_id, anki_account_id, display_name,
               source_language, target_language, language_pack_id,
               card_template_id, deck_name, lookup_deck_name, model_name,
               enabled, default_for_language, guild_id, channel_id
        FROM study_targets
        ORDER BY app_user_id, target_id
        """
    ).fetchall()
    selections = connection.execute(
        """
        SELECT app_user_id, target_id
        FROM study_target_selections
        ORDER BY app_user_id
        """
    ).fetchall()

    identities_by_user = _group_owned_rows(identities, "app_user_id")
    accounts_by_user = _group_owned_rows(accounts, "app_user_id")
    targets_by_user = _group_owned_rows(targets, "app_user_id")
    selections_by_user = _group_rows(selections, "app_user_id")
    unowned_accounts = [row for row in accounts if row["app_user_id"] is None]
    system_targets = [row for row in targets if row["app_user_id"] is None]
    leaves: dict[str, str] = {}
    routing_parts: list[str] = []
    target_parts: list[str] = []
    identity_tokens: list[str] = []
    runtime_graph = [_runtime_graph(row) for row in runtimes]
    routing_parts.append(_digest(key, {"runtimes": runtime_graph}))

    for user in users:
        app_user_id = int(user["id"])
        user_identities = [
            [str(row["provider"]), str(row["provider_subject"])]
            for row in identities_by_user.get(app_user_id, ())
        ]
        identity_basis: object = (
            user_identities
            if user_identities
            else {"orphan_app_user_id": app_user_id}
        )
        token = _digest(key, {"identity": identity_basis})
        if token in leaves:
            raise RuntimeError("canonical user identities are not unique")

        user_accounts = [
            _account_graph(row, key=key)
            for row in accounts_by_user.get(app_user_id, ())
        ]
        user_targets = [
            _target_graph(row) for row in targets_by_user.get(app_user_id, ())
        ]
        user_selections = [
            str(row["target_id"])
            for row in selections_by_user.get(app_user_id, ())
        ]
        graph = {
            "account": user_accounts,
            "identities": user_identities,
            "selections": user_selections,
            "status": str(user["status"]),
            "targets": user_targets,
        }
        leaves[token] = _digest(key, graph)
        identity_tokens.append(token)
        routing_parts.append(
            _digest(key, {"identity": token, "account": user_accounts})
        )
        target_parts.append(
            _digest(
                key,
                {
                    "identity": token,
                    "selections": user_selections,
                    "targets": user_targets,
                },
            )
        )

    account_owners = {
        str(row["account_id"]): (
            int(row["app_user_id"])
            if row["app_user_id"] is not None
            else None
        )
        for row in accounts
    }
    target_owners = {
        str(row["target_id"]): (
            int(row["app_user_id"])
            if row["app_user_id"] is not None
            else None
        )
        for row in targets
    }
    unowned_account_graph = [
        _account_graph(row, key=key) for row in unowned_accounts
    ]
    system_target_graph = [_target_graph(row) for row in system_targets]
    target_account_owner_mismatches = sum(
        account_owners[str(row["anki_account_id"])]
        != (
            int(row["app_user_id"])
            if row["app_user_id"] is not None
            else None
        )
        for row in targets
    )
    selection_target_owner_mismatches = sum(
        target_owners[str(row["target_id"])]
        not in {None, int(row["app_user_id"])}
        for row in selections
    )
    if unowned_account_graph:
        routing_parts.append(
            _digest(key, {"unowned_accounts": unowned_account_graph})
        )
    if system_target_graph:
        target_parts.append(_digest(key, {"system_targets": system_target_graph}))
    counts = {
        "accounts": len(accounts),
        "accounts_without_user": len(unowned_accounts),
        "enabled_targets": sum(bool(row["enabled"]) for row in targets),
        "external_identities": len(identities),
        "identityless_users": sum(
            not identities_by_user.get(int(row["id"])) for row in users
        ),
        "enabled_runtimes": sum(bool(row["enabled"]) for row in runtimes),
        "runtimes": len(runtimes),
        "selections": len(selections),
        "selection_target_owner_mismatches": selection_target_owner_mismatches,
        "system_targets": len(system_targets),
        "targets": len(targets),
        "target_account_owner_mismatches": target_account_owner_mismatches,
        "users": len(users),
        "users_without_accounts": sum(
            not accounts_by_user.get(int(row["id"])) for row in users
        ),
    }
    return UserTopologyInspection(
        counts=counts,
        identity_set_sha256=_digest(key, sorted(identity_tokens)),
        topology_sha256=_digest(
            key,
            {
                "runtimes": runtime_graph,
                "system_targets": system_target_graph,
                "unowned_accounts": unowned_account_graph,
                "users": [[token, leaves[token]] for token in sorted(leaves)],
            },
        ),
        routing_sha256=_digest(key, sorted(routing_parts)),
        target_sha256=_digest(key, sorted(target_parts)),
        leaves=leaves,
    )


def _runtime_graph(row: sqlite3.Row) -> dict[str, object]:
    return {
        "anki_connect_url": str(row["anki_connect_url"]),
        "display_name": str(row["display_name"]),
        "enabled": bool(row["enabled"]),
        "runtime_id": str(row["runtime_id"]),
    }


def _account_graph(row: sqlite3.Row, *, key: bytes) -> dict[str, object]:
    return {
        "access_mode": str(row["access_mode"]),
        "account_id": str(row["account_id"]),
        "display_label": str(row["display_label"]),
        "profile_name": str(row["anki_profile_name"]),
        "registration_payload_hmac": _digest(
            key,
            {"registration_payload_json": str(row["registration_payload_json"])},
        ),
        "registration_status": str(row["registration_status"]),
        "runtime_id": str(row["anki_runtime_id"]),
        "sync_status": str(row["sync_status"]),
    }


def _target_graph(row: sqlite3.Row) -> dict[str, object]:
    return {
        "account_id": str(row["anki_account_id"]),
        "card_template_id": str(row["card_template_id"]),
        "channel_id": _optional_text(row["channel_id"]),
        "deck_name": str(row["deck_name"]),
        "default_for_language": bool(row["default_for_language"]),
        "display_name": str(row["display_name"]),
        "enabled": bool(row["enabled"]),
        "guild_id": _optional_text(row["guild_id"]),
        "language_pack_id": str(row["language_pack_id"]),
        "lookup_deck_name": str(row["lookup_deck_name"]),
        "model_name": str(row["model_name"]),
        "source_language": str(row["source_language"]),
        "target_id": str(row["target_id"]),
        "target_language": str(row["target_language"]),
    }


def _optional_text(value: object) -> str | None:
    return None if value is None else str(value)


def _group_rows(
    rows: Sequence[sqlite3.Row],
    key: str,
) -> dict[int, list[sqlite3.Row]]:
    grouped: dict[int, list[sqlite3.Row]] = {}
    for row in rows:
        grouped.setdefault(int(row[key]), []).append(row)
    return grouped


def _group_owned_rows(
    rows: Sequence[sqlite3.Row],
    key: str,
) -> dict[int, list[sqlite3.Row]]:
    return _group_rows([row for row in rows if row[key] is not None], key)


def _digest(key: bytes, value: object) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("ascii")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def _validated_key(value: bytes) -> bytes:
    key = bytes(value)
    if len(key) < 32 or len(key) > 4096:
        raise ValueError("topology HMAC key must contain between 32 and 4096 bytes")
    return key


def _read_key(path: Path) -> bytes:
    key_path = path.resolve()
    if path.is_symlink() or not key_path.is_file():
        raise ValueError("topology key must be a non-symlink regular file")
    mode = stat.S_IMODE(key_path.stat().st_mode)
    if os.name != "nt" and mode & 0o077:
        raise PermissionError("topology key must not be accessible by group or others")
    return _validated_key(key_path.read_bytes())


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    inspect_parser = subparsers.add_parser("inspect")
    inspect_parser.add_argument("--database", type=Path, required=True)
    inspect_parser.add_argument("--key-file", type=Path, required=True)
    compare_parser = subparsers.add_parser("compare")
    compare_parser.add_argument("--before", type=Path, required=True)
    compare_parser.add_argument("--after", type=Path, required=True)
    compare_parser.add_argument("--key-file", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run a content-free topology inspection or comparison."""

    args = _parser().parse_args(argv)
    key = _read_key(args.key_file)
    if args.command == "inspect":
        document = inspect_user_topology(args.database, key=key).public_document()
    else:
        document = compare_user_topologies(args.before, args.after, key=key)
    print(json.dumps(document, ensure_ascii=True, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
