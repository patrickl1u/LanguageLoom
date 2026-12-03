"""Fail-closed content-model preparation before Discord connects."""

from __future__ import annotations

import time
from dataclasses import dataclass

from anki_builder_app.configuration.runtime import AppConfig
from anki_builder_app.content.auto_split.models import AutoSplitLinguisticAnalysis
from anki_builder_app.content.auto_split.policy_release import AutoSplitPolicyRelease
from anki_builder_app.content.auto_split.ports import (
    AutoSplitCandidateReviewer,
    AutoSplitCorpusReleaseIdentity,
    AutoSplitLinguisticAnalyzer,
)
from anki_builder_app.content.examples.hanlp_tatoeba import TatoebaExampleSource
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer


CONTENT_PREWARM_TIMEOUT_SECONDS = 240.0
CONTENT_PREWARM_PROBE = "\u6211\u5728\u94f6\u884c\u5de5\u4f5c\u3002"


@dataclass(frozen=True, slots=True)
class DiscordContentPrewarmResult:
    """Content-free identities and timing from one startup preparation."""

    enabled: bool
    elapsed_ms: int
    analyzer_identity: str = ""
    corpus_release_id: str = ""


def prewarm_discord_content(
    container: DiscordAppContainer,
    config: AppConfig,
) -> DiscordContentPrewarmResult:
    """Prepare the actual long-lived canary dependencies before login."""

    if not config.sense_auto_split.enabled:
        return DiscordContentPrewarmResult(enabled=False, elapsed_ms=0)

    started = time.monotonic()
    deadline = started + CONTENT_PREWARM_TIMEOUT_SECONDS
    release = container.get(AutoSplitPolicyRelease)
    analyzer = container.get(AutoSplitLinguisticAnalyzer)
    analysis = analyzer.analyze(
        CONTENT_PREWARM_PROBE,
        deadline_monotonic=deadline,
    )
    _verify_analysis(analysis, release)

    tatoeba_source = container.get(TatoebaExampleSource)
    tatoeba_source.prewarm_hanlp(CONTENT_PREWARM_PROBE)
    _require_deadline(deadline)

    corpus_identity = container.get(AutoSplitCorpusReleaseIdentity)
    corpus_release_id = corpus_identity.current_release_id(
        deadline_monotonic=deadline
    )
    if corpus_release_id != release.corpus_release_id:
        raise RuntimeError("startup corpus release does not match Auto-Split policy")

    reviewer = container.get(AutoSplitCandidateReviewer)
    reviewer.verify_model(deadline_monotonic=deadline)
    reviewer.preload_model(deadline_monotonic=deadline)
    _require_deadline(deadline)

    result = DiscordContentPrewarmResult(
        enabled=True,
        elapsed_ms=int((time.monotonic() - started) * 1_000),
        analyzer_identity=analysis.analyzer_identity,
        corpus_release_id=corpus_release_id,
    )
    print(
        "Discord content prewarm complete: "
        f"analyzer={result.analyzer_identity} "
        f"corpus_release={result.corpus_release_id} "
        f"elapsed_ms={result.elapsed_ms}"
    )
    return result


def _verify_analysis(
    analysis: AutoSplitLinguisticAnalysis,
    release: AutoSplitPolicyRelease,
) -> None:
    if analysis.analyzer_identity != release.hanlp_analyzer_identity:
        raise RuntimeError("startup HanLP identity does not match Auto-Split policy")
    if not analysis.tokens:
        raise RuntimeError("startup HanLP probe returned no tokens")


def _require_deadline(deadline_monotonic: float) -> None:
    if time.monotonic() >= deadline_monotonic:
        raise TimeoutError("Discord content prewarm exceeded its startup deadline")
