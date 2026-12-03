"""Tests for generic corpus example retrieval contracts."""

from __future__ import annotations

import unittest

from anki_builder_app.content.corpora.example_retrieval import (
    LATENCY_BATCH_BACKGROUND,
    LATENCY_SYNC,
    CompositeCorpusExampleLookupProvider,
    CorpusExampleCandidate,
    CorpusExampleLookupResult,
    CorpusExampleQuery,
    CorpusExampleSourceRegistry,
    CorpusSourcePolicy,
)


class CorpusExampleSourceRegistryTests(unittest.TestCase):
    def test_source_registry_splits_add_card_auto_from_edit_picker_sources(self) -> None:
        registry = CorpusExampleSourceRegistry(
            (
                CorpusSourcePolicy(
                    source_id="general",
                    display_label="General corpora",
                    source_type="sqlite_index",
                    latency_class=LATENCY_SYNC,
                    allowed_in_add_card_auto=True,
                    allowed_in_edit_picker=True,
                    requires_review_before_auto_apply=False,
                ),
                CorpusSourcePolicy(
                    source_id="mnbvc",
                    display_label="MNBVC",
                    source_type="local_mnbvc_index",
                    latency_class=LATENCY_BATCH_BACKGROUND,
                    allowed_in_add_card_auto=False,
                    allowed_in_edit_picker=True,
                    requires_review_before_auto_apply=True,
                ),
                CorpusSourcePolicy(
                    source_id="wmt",
                    display_label="WMT",
                    source_type="local_wmt_index",
                    latency_class=LATENCY_BATCH_BACKGROUND,
                    allowed_in_add_card_auto=False,
                    allowed_in_edit_picker=True,
                    requires_review_before_auto_apply=True,
                ),
            )
        )

        self.assertEqual(registry.source_ids_for_add_card_auto(), frozenset({"general"}))
        self.assertEqual(registry.source_ids_for_edit_filter("all"), frozenset({"general", "mnbvc", "wmt"}))
        self.assertEqual(registry.source_ids_for_edit_filter("mnbvc"), frozenset({"mnbvc"}))
        self.assertEqual(registry.source_ids_for_edit_filter("wmt"), frozenset({"wmt"}))
        self.assertEqual(
            [(option.source_id, option.label) for option in registry.edit_source_options()],
            [("all", "All sources"), ("general", "General corpora"), ("mnbvc", "MNBVC"), ("wmt", "WMT")],
        )


class CorpusExampleQueryTests(unittest.TestCase):
    def test_query_rejects_invalid_new_v2_options(self) -> None:
        with self.assertRaisesRegex(ValueError, "validation mode"):
            CorpusExampleQuery(
                terms=("term",),
                pos="Noun",
                validation_mode="invalid",  # type: ignore[arg-type]
            )
        for cap in (0, 101):
            with (
                self.subTest(cap=cap),
                self.assertRaisesRegex(ValueError, "max_results_per_source"),
            ):
                CorpusExampleQuery(
                    terms=("term",),
                    pos="Noun",
                    max_results_per_source=cap,
                )


class CompositeCorpusExampleLookupProviderTests(unittest.TestCase):
    def test_composite_provider_dedupes_candidates_and_policies(self) -> None:
        first = _FakeProvider(
            policies=(_policy("general"),),
            candidates=(
                _candidate("shared", "general"),
                _candidate("first-only", "general"),
            ),
        )
        second = _FakeProvider(
            policies=(
                _policy("general"),
                _policy("mnbvc"),
            ),
            candidates=(
                _candidate("shared", "mnbvc"),
                _candidate("second-only", "mnbvc"),
            ),
        )

        provider = CompositeCorpusExampleLookupProvider((first, second))
        result = provider.lookup(CorpusExampleQuery(terms=("term",), pos="Verb", max_results=3))

        self.assertEqual([policy.source_id for policy in provider.source_policies()], ["general", "mnbvc"])
        self.assertEqual([candidate.text for candidate in result.candidates], ["shared", "first-only", "second-only"])

    def test_composite_preserves_one_release_identity_and_ignores_empty_providers(self) -> None:
        provider = CompositeCorpusExampleLookupProvider(
            (
                _FakeProvider(policies=(), candidates=(), release_id="release-a"),
                _FakeProvider(policies=(), candidates=()),
                _FakeProvider(policies=(), candidates=(), release_id="release-a"),
            )
        )

        result = provider.lookup(CorpusExampleQuery(terms=("term",), pos="Verb"))

        self.assertEqual(result.release_id, "release-a")

    def test_composite_rejects_conflicting_release_identities(self) -> None:
        provider = CompositeCorpusExampleLookupProvider(
            (
                _FakeProvider(policies=(), candidates=(), release_id="release-a"),
                _FakeProvider(policies=(), candidates=(), release_id="release-b"),
            )
        )

        with self.assertRaisesRegex(ValueError, "conflicting release identities"):
            provider.lookup(CorpusExampleQuery(terms=("term",), pos="Verb"))


class _FakeProvider:
    def __init__(
        self,
        *,
        policies: tuple[CorpusSourcePolicy, ...],
        candidates: tuple[CorpusExampleCandidate, ...],
        release_id: str = "",
    ) -> None:
        self._policies = policies
        self._candidates = candidates
        self._release_id = release_id

    def source_policies(self) -> tuple[CorpusSourcePolicy, ...]:
        return self._policies

    def lookup(self, query: CorpusExampleQuery) -> CorpusExampleLookupResult:
        del query
        return CorpusExampleLookupResult(self._candidates, (), self._release_id)


def _policy(source_id: str) -> CorpusSourcePolicy:
    return CorpusSourcePolicy(
        source_id=source_id,
        display_label=source_id,
        source_type="sqlite_index",
        latency_class=LATENCY_SYNC,
        allowed_in_add_card_auto=True,
        allowed_in_edit_picker=True,
        requires_review_before_auto_apply=False,
    )


def _candidate(text: str, source_id: str) -> CorpusExampleCandidate:
    return CorpusExampleCandidate(
        text=text,
        translation="",
        source=source_id,
        source_id=source_id,
        lookup_term="term",
        example_source="corpus",
        example_flag=source_id,
        source_type="sqlite_index",
        latency_class=LATENCY_SYNC,
    )


if __name__ == "__main__":
    unittest.main()
