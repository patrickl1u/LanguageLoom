"""Content-free command boundary for exact retained-runtime schema projection."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .audio_refresh_recovery import project_schema_37_to_36
from .schema import USER_MIGRATIONS


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--operation-id", required=True)
    parser.add_argument("--retained-source-sha", required=True)
    parser.add_argument("--retained-runtime-digest", required=True)
    parser.add_argument("--receipt-file", type=Path)
    arguments = parser.parse_args()
    receipt = project_schema_37_to_36(
        arguments.database,
        operation_id=arguments.operation_id,
        required_migrations=USER_MIGRATIONS[:37],
        retained_source_sha=arguments.retained_source_sha,
        retained_runtime_digest=arguments.retained_runtime_digest,
    )
    rendered = json.dumps(receipt, sort_keys=True)
    if arguments.receipt_file:
        arguments.receipt_file.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Container output must never contain SQL, owner records, paths or
        # exception messages. The operational runner publishes this bounded code.
        print(
            json.dumps(
                {
                    "schema_version": 1,
                    "phase": "schema_rollback",
                    "exception_class": type(error).__name__,
                    "code": "schema_rollback_failed",
                }
            ),
            file=sys.stderr,
        )
        raise SystemExit(1) from None
