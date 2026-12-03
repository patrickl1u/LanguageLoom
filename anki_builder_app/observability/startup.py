"""Bounded, content-free evidence for failures before the Discord gateway."""

from __future__ import annotations

from contextlib import contextmanager, suppress
import json
from pathlib import Path
import re
import sys
from typing import Iterator


PHASES = frozenset({"configuration", "composition", "content_preparation",
                    "learning_corpora", "command_registration", "cleanup"})
SCHEMA = "anki-builder-startup-failure-v1"
SOURCE_ROOT = Path(__file__).resolve().parents[2]


class StartupDiagnostics:
    """Publish only code identity, never exception messages or frame locals."""

    def __init__(self, source_sha: str, *, path: Path | None = None) -> None:
        self.source_sha = source_sha
        self.path = path
        self.failure: dict[str, object] | None = None

    @contextmanager
    def phase(self, phase: str) -> Iterator[None]:
        if phase not in PHASES:
            raise ValueError("unknown startup phase")
        try:
            yield
        except BaseException as error:
            # Diagnostics must never mask the original startup exception.
            with suppress(Exception):
                self.record(phase, error)
            raise

    def record(self, phase: str, error: BaseException) -> None:
        if self.failure is not None:
            return
        location = "external"
        frame = error.__traceback__
        while frame is not None:
            code = frame.tb_frame.f_code
            try:
                relative = Path(code.co_filename).resolve().relative_to(SOURCE_ROOT)
            except ValueError:
                pass
            else:
                if relative.parts[0] in {"anki_builder_app", "scripts"}:
                    location = f"{relative.as_posix()}:{code.co_name}:{frame.tb_lineno}"
            frame = frame.tb_next
        exception_class = type(error).__name__
        self.failure = {
            "schema": SCHEMA,
            "phase": phase,
            "exception_class": exception_class if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,95}", exception_class) else "Exception",
            "source_sha": self.source_sha if re.fullmatch(r"[0-9a-f]{40}", self.source_sha) else "unknown",
            "location": location,
        }
        payload = json.dumps(self.failure, sort_keys=True, ensure_ascii=True)
        print(payload, file=sys.stderr, flush=True)
        if self.path is not None:
            self.path.write_text(payload, encoding="ascii")
