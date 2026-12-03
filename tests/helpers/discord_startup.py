"""Deterministic external services for Discord startup integration tests."""

from __future__ import annotations

import json
from pathlib import Path
import time
from typing import NoReturn

from dishka import Provider, Scope, provide

from anki_builder_app.content.auto_split.models import AutoSplitCandidateReviewOutcome, AutoSplitReviewCase
from anki_builder_app.content.auto_split.policy_release import INITIAL_AUTO_SPLIT_POLICY_RELEASE
from anki_builder_app.content.auto_split.ports import AutoSplitCandidateReviewer, AutoSplitCorpusReleaseIdentity
from anki_builder_app.external.http import ExternalHttpClient, ExternalHttpRequest, ExternalHttpResponse


FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "discord_startup.json"


class SyntheticReviewer:
    """Only startup's remote model identity/preload boundary is substituted."""

    def verify_model(self, *, deadline_monotonic: float) -> None:
        if time.monotonic() >= deadline_monotonic:
            raise TimeoutError("startup deadline expired")

    def preload_model(self, *, deadline_monotonic: float) -> None:
        self.verify_model(deadline_monotonic=deadline_monotonic)

    def review_many(self, review_cases: tuple[AutoSplitReviewCase, ...], *, deadline_monotonic: float) -> tuple[AutoSplitCandidateReviewOutcome, ...]:
        raise AssertionError("startup must not review user content")


class SyntheticCorpusIdentity:
    def current_release_id(self, *, deadline_monotonic: float) -> str:
        if time.monotonic() >= deadline_monotonic:
            raise TimeoutError("startup deadline expired")
        return INITIAL_AUTO_SPLIT_POLICY_RELEASE.corpus_release_id


class DenyExternalHttp:
    def execute(self, request: ExternalHttpRequest) -> ExternalHttpResponse:
        raise AssertionError("startup attempted unexpected external HTTP")

    def open_stream(self, request: ExternalHttpRequest) -> NoReturn:
        raise AssertionError("startup attempted unexpected external HTTP")


class StartupExternalServices(Provider):
    @provide(scope=Scope.APP, override=True)
    def reviewer(self) -> AutoSplitCandidateReviewer:
        return SyntheticReviewer()

    @provide(scope=Scope.APP, override=True)
    def corpus_identity(self) -> AutoSplitCorpusReleaseIdentity:
        return SyntheticCorpusIdentity()

    @provide(scope=Scope.APP, override=True)
    def external_http(self) -> ExternalHttpClient:
        return DenyExternalHttp()


def configuration_values(source_sha: str, *, root: Path | None = None) -> dict[str, str]:
    values = json.loads(FIXTURE.read_text(encoding="ascii"))
    values["ANKI_BUILDER_RELEASE_REVISION"] = source_sha
    if root is not None:
        values.update(ANKI_BUILDER_RUNTIME_DIR=str(root), ANKI_BUILDER_DATA_DIR=str(root / "data"),
                      ANKI_BUILDER_BOT_READY_FILE=str(root / "bot-ready"))
    return values
