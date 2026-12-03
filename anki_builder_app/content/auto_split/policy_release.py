"""Source-controlled identity of the initial Auto-Split safety policy."""

from __future__ import annotations

from dataclasses import dataclass

from .models import AutoSplitGateCode


@dataclass(frozen=True, slots=True)
class AutoSplitPolicyRelease:
    policy_version: str
    prompt_version: str
    deterministic_policy_version: str
    ranking_policy_version: str
    sentence_quality_version: str
    semantic_critic_version: str
    metamorphic_policy_version: str
    cache_schema_version: str
    source_ids: tuple[str, ...]
    max_results_per_source: int
    maximum_review_candidates_per_sense: int
    maximum_manual_review_candidates_per_sense: int
    definition_affinity_weight: float
    minimum_reviewed_senses: int
    maximum_reviewed_senses: int
    maximum_definition_characters: int
    model_name: str
    model_digest: str
    reviewer_context_size: int
    critic_context_size: int
    reviewer_b_seed: int
    first_critic_seed: int
    reviewer_a_seed: int
    metamorphic_seed: int
    consensus_critic_seed: int
    reviewer_options: tuple[tuple[str, float | int], ...]
    critic_options: tuple[tuple[str, float | int], ...]
    required_gates: tuple[AutoSplitGateCode, ...]
    hanlp_analyzer_identity: str
    hanlp_artifact_sha256: str
    hanlp_primary_artifact_sha256: str
    hanlp_electra_archive_sha256: str
    hanlp_electra_artifact_sha256: str
    hanlp_character_table_archive_sha256: str
    hanlp_character_table_sha256: str
    corpus_release_id: str
    family_deadline_seconds: float
    ollama_unload_reserve_seconds: float
    evidence_digests: tuple[str, ...]
    attested: bool


INITIAL_AUTO_SPLIT_POLICY_RELEASE = AutoSplitPolicyRelease(
    policy_version="auto-split-v5-reviewable-15",
    prompt_version=(
        "auto-split-review-v9-full-rank-isolation-translation-independent"
    ),
    deterministic_policy_version=(
        "auto-split-deterministic-v2-translation-independent"
    ),
    ranking_policy_version=(
        "auto-split-ranking-v3-profile-readability-and-sense-fallback"
    ),
    sentence_quality_version="auto-split-sentence-quality-v3-translation-optional",
    semantic_critic_version=(
        "auto-split-semantic-critic-v4-batched-translation-independent"
    ),
    metamorphic_policy_version=(
        "auto-split-metamorphic-v3-translation-independent"
    ),
    cache_schema_version="auto-split-cache-v5-example-provenance",
    source_ids=("general", "literary", "zhwiki", "mnbvc", "wmt"),
    max_results_per_source=25,
    maximum_review_candidates_per_sense=2,
    maximum_manual_review_candidates_per_sense=5,
    definition_affinity_weight=10.0,
    minimum_reviewed_senses=2,
    maximum_reviewed_senses=3,
    maximum_definition_characters=160,
    model_name="qwen3:14b",
    model_digest=("bdbd181c33f2ed1b31c972991882db3cf4d192569092138a7d29e973cd9debe8"),
    reviewer_context_size=12_288,
    critic_context_size=12_288,
    reviewer_b_seed=503,
    first_critic_seed=7,
    reviewer_a_seed=401,
    metamorphic_seed=763,
    consensus_critic_seed=1_016,
    reviewer_options=(
        ("temperature", 0.1),
        ("top_p", 0.2),
        ("top_k", 1),
        ("num_predict", 1_024),
    ),
    critic_options=(("temperature", 0), ("num_predict", 768)),
    required_gates=tuple(AutoSplitGateCode),
    hanlp_analyzer_identity=("hanlp-2.1.3-open-electra-small-zh-20201223-bundle-v1"),
    hanlp_artifact_sha256=(
        "9a24ff39372898ae03eba69585453637e9ebf7fb591f0ce0d7dfb8f5a15bd51a"
    ),
    hanlp_primary_artifact_sha256=(
        "6277c48325bc2a1b3ec2789194408e28594213f41a4307cb983cf351d26f1de4"
    ),
    hanlp_electra_archive_sha256=(
        "0ba4fef7aaa3354986fe7a6865c85875e4dad6dd5b2de32f94a4c9553dc7c617"
    ),
    hanlp_electra_artifact_sha256=(
        "fa2027c90fa8e319372fb27844d0d710b78bf7835b2a6e15b2b5f16d1faf0fff"
    ),
    hanlp_character_table_archive_sha256=(
        "59162ff12934a7a68e30d0583ed4a7be6577f13f088ed9f3ce5f17a1022d633f"
    ),
    hanlp_character_table_sha256=(
        "dc4d833861f1ed3639cad72554bd294bd28a655e933dd9b82943ce80f41a4181"
    ),
    corpus_release_id=(
        "50acfc5f166dabcb6c9abda49d3f39844ccdf7bdd22485e8f0b58f721c12c04f"
    ),
    family_deadline_seconds=65.0,
    ollama_unload_reserve_seconds=2.0,
    evidence_digests=(
        "841d0c78ca6e99999056ffa0f909920f5119a28a9f6a76382f6d4a7fc160eb0c",
        "a340265efc68cb0c70f6b216e0e3088ba0e6f66f8b65a0fdf58c1ac49180f36a",
        "f7fc272a25379cacf5935685970aea3fa706d8194abd0a50ef6dfa8c0643ffde",
    ),
    attested=True,
)
