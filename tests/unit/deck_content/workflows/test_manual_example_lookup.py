"""Sparse Beginner choices recover standard corpus hits without displacing choices."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from anki_builder_app.content.examples.readability import ChineseReadabilityRanker
from anki_builder_app.deck_content.workflows.add_card_examples import (
    IndexedCorpusAddCardExampleProvider,
)
from anki_builder_app.deck_content.workflows.unsplit_examples import language_example
from anki_builder_app.languages.chinese.script import to_simplified
from tests.helpers.beginner_forms import FormDictionaryFixture
from tests.helpers.language_packs import japanese_language_pack
from tests.helpers.manual_examples import Corpus, candidate, lookup, preview


class ManualExampleLookupTests(unittest.TestCase):
    def test_same_index_and_pos_evidence_admit_reported_word_under_both_policies(self):
        from anki_builder_app.content.corpora.example_retrieval import (
            CorpusExampleQuery,
        )
        from anki_builder_app.content.corpora.hanlp_filter import (
            sentence_has_valid_term,
        )
        from anki_builder_app.content.corpora.index import CorpusSearchSettings
        from anki_builder_app.content.corpora.indexed_examples import (
            DefaultIndexedCorpusExampleProvider,
            IndexedCorpusSource,
        )
        from tests.helpers.beginner_corpus import corpus_index

        text = "医生正在为心动过速的病人安排进一步的检查。"

        def validate(sentence, term, *, card_pos):
            before, _, after = sentence.partition(term)
            return sentence_has_valid_term(
                sentence,
                term,
                card_pos=card_pos,
                tagger=lambda _: [(before, "VV"), (term, "NN"), (after, "NN")],
            )

        with TemporaryDirectory() as directory:
            path = corpus_index(
                Path(directory),
                {
                    "fixture": [
                        (
                            text,
                            "The doctor is arranging further tests for the patient with tachycardia.",
                        )
                    ]
                },
            )
            provider = DefaultIndexedCorpusExampleProvider(
                (IndexedCorpusSource("general", path),),
                CorpusSearchSettings(200, 0, 1, False),
                validate_term=validate,
            )
            for policy in ("standard", "chinese_beginner_v1"):
                with self.subTest(policy=policy):
                    query = CorpusExampleQuery(
                        ("心動過速", "心动过速"),
                        "Noun",
                        max_results=20,
                        selection_policy=policy,
                    )
                    result = provider.lookup(query)
                    self.assertEqual([row.text for row in result.candidates], [text])
                    wrong_pos = provider.lookup(replace(query, pos="Verb"))
                    self.assertEqual(wrong_pos.candidates, ())

    def test_recovers_standard_add_to_anki_hit_for_empty_beginner_choosers(self):
        # Authored response-pair regression, not a captured production incident.
        row = candidate("醫生正在為心動過速的病人安排進一步的檢查。")
        corpus = Corpus(supplemental=(row,))
        owner = lookup(corpus)
        card = preview()
        self.assertEqual(
            owner.sense_lookup.fetch_examples(card, (card.options[0].option_id,)),
            {card.options[0].option_id: ()},
        )
        automatic = IndexedCorpusAddCardExampleProvider(
            corpus,
            owner.source_registry,
            difficulty="beginner",
            readability_ranker=ChineseReadabilityRanker(owner.ranker.frequencies),
        ).find(
            term=card.term,
            primary=card.primary,
            secondary=card.secondary,
            pos_label="Noun",
            definitions=("tachycardia",),
            language_pack=owner.language_pack,
        )
        for method in (
            lambda: owner.fetch_examples(card, (card.options[0].option_id,)),
            lambda: owner.fetch_unsplit(card),
        ):
            corpus.queries.clear()
            result = next(iter(method().values()))
            self.assertEqual(len(result), 1)
            self.assertEqual(language_example(result[0]), automatic)
            first, supplement = corpus.queries
            self.assertEqual(first.terms, supplement.terms)
            self.assertEqual(first.pos, supplement.pos)
            self.assertEqual(supplement.selection_policy, "standard")
            self.assertEqual(supplement.validation_mode, "standard")
            self.assertEqual(supplement.max_results, 20)
            self.assertEqual(supplement.enabled_source_ids, frozenset({"general"}))

    def test_fills_to_twelve_preserving_original_choices_and_source_records(self):
        original = (candidate("他有心動過速。"), candidate("醫生說這是心動過速。"))
        extras = tuple(candidate(f"第{i}位病人有心動過速。") for i in range(20))
        corpus = Corpus(
            primary=original,
            supplemental=(
                replace(original[0], text=to_simplified(original[0].text)),
                candidate("忽略。", review=True),
                candidate("忽略另一來源。", source="review"),
                *extras,
            ),
        )
        owner, card = lookup(corpus), preview()
        key = card.options[0].option_id
        before = owner.sense_lookup.fetch_examples(card, (key,))[key]
        result = owner.fetch_examples(card, (key,))[key]
        self.assertEqual(result[: len(before)], before)
        self.assertEqual(len(result), 12)
        self.assertEqual(len({to_simplified(c.text) for c in result}), 12)
        self.assertEqual(len({c.option_id for c in result}), 12)
        self.assertTrue(all(c.source_filter == "general" for c in result))
        expected = {c.text: c for c in extras}
        for row in result[len(before) :]:
            source = expected[row.text]
            self.assertEqual(
                (row.translation, row.example_source, row.example_flag),
                (source.translation, source.example_source, source.example_flag),
            )

    def test_full_beginner_pool_and_advanced_or_japanese_make_no_supplemental_requests(
        self,
    ):
        rows = tuple(candidate(f"第{i}位病人有心動過速。") for i in range(12))
        for language, difficulty in (
            (None, "beginner"),
            (None, "advanced"),
            (japanese_language_pack(), "beginner"),
        ):
            with self.subTest(language=language, difficulty=difficulty):
                corpus = Corpus(primary=rows, supplemental=rows)
                owner, card = (
                    lookup(corpus, language=language, difficulty=difficulty),
                    preview(),
                )
                for mode in ("whole", "sense"):
                    corpus.queries.clear()
                    result = (
                        owner.fetch_unsplit(card)
                        if mode == "whole"
                        else owner.fetch_examples(card, (card.options[0].option_id,))
                    )
                    self.assertEqual(len(next(iter(result.values()))), 12)
                    self.assertEqual(len(corpus.queries), 1)

    def test_form_filter_is_per_target_and_shared_pos_search_is_not_repeated(self):
        card = preview()
        bundles = tuple(
            replace(
                card.bundles[0],
                definitions=(definition,),
                entries=({"word": word, "senses": [{"glosses": [definition]}]},),
            )
            for word, definition in (("丑", "earthly branch"), ("醜", "ugly"))
        )
        card = replace(
            card,
            term="丑",
            primary="丑",
            secondary="醜",
            bundles=bundles,
            options=tuple(
                replace(
                    card.options[0],
                    option_id=f"sense{i}",
                    bundle_index=i,
                    definition=b.definitions[0],
                )
                for i, b in enumerate(bundles)
            ),
            unsplit_target_identities=((0, "branch", "Noun"), (1, "ugly", "Noun")),
        )
        corpus = Corpus(supplemental=(candidate("這把椅子很醜。"),))
        owner = lookup(
            corpus,
            dictionary=FormDictionaryFixture(
                {"丑": [{"trad": t, "simp": "丑", "glosses": []} for t in ("丑", "醜")]}
            ),
        )
        for fetch, keys in (
            (lambda: owner.fetch_unsplit(card), ("branch", "ugly")),
            (
                lambda: owner.fetch_examples(card, ("sense0", "sense1")),
                ("sense0", "sense1"),
            ),
        ):
            corpus.queries.clear()
            result = fetch()
            self.assertEqual(result[keys[0]], ())
            self.assertEqual([c.text for c in result[keys[1]]], ["這把椅子很醜。"])
            self.assertEqual(len(corpus.queries), 2)

    def test_budget_is_shared_and_bounded_even_after_primary_budget_is_exhausted(self):
        card = preview()
        card = replace(
            card,
            options=(
                card.options[0],
                replace(card.options[0], option_id="other", pos_label="Verb"),
            ),
        )
        for timeout in (3.0, 0.75, 9.0):
            with self.subTest(timeout=timeout):
                corpus = Corpus(supplemental=(candidate("這是心動過速。"),))
                owner = lookup(corpus, timeout=timeout)
                clock = [100.0]
                deadlines = []

                def consume(query, clock=clock, deadlines=deadlines):
                    if query.selection_policy == "standard":
                        deadlines.append(query.deadline_monotonic)
                    clock[0] = query.deadline_monotonic

                corpus.on_lookup = consume
                with patch("time.monotonic", side_effect=lambda clock=clock: clock[0]):
                    result = owner.fetch_examples(
                        card, (card.options[0].option_id, "other")
                    )
                self.assertEqual(deadlines, [120.0 + min(timeout, 3.0)])
                self.assertEqual(len(result[card.options[0].option_id]), 1)
                self.assertEqual(result["other"], ())
                self.assertEqual(owner.ranker.frequencies.deadlines, [])

    def test_empty_targets_take_priority_over_short_lists(self):
        original = candidate("他有心動過速。")

        class UnevenCorpus(Corpus):
            def lookup(self, query):
                self.primary = (original,) if query.pos == "Noun" else ()
                return super().lookup(query)

        corpus = UnevenCorpus(supplemental=(candidate("醫生說這是心動過速。"),))
        owner, card = lookup(corpus), preview()
        card = replace(
            card,
            options=(
                card.options[0],
                replace(card.options[0], option_id="other", pos_label="Verb"),
            ),
        )
        clock = [100.0]

        def consume(query):
            if query.selection_policy == "standard":
                clock[0] = query.deadline_monotonic

        corpus.on_lookup = consume
        with patch("time.monotonic", side_effect=lambda: clock[0]):
            result = owner.fetch_examples(card, (card.options[0].option_id, "other"))
        self.assertEqual(
            [q.pos for q in corpus.queries if q.selection_policy == "standard"],
            ["Verb"],
        )
        self.assertEqual(result[card.options[0].option_id][0].text, original.text)
        self.assertEqual(len(result["other"]), 1)

    def test_failure_or_unavailable_frequency_preserves_choices(self):
        original = candidate("他有心動過速。")
        extra = candidate("醫生說這是心動過速。")
        for error in (None, TimeoutError("deadline"), RuntimeError("unavailable")):
            with self.subTest(error=error):
                corpus = Corpus(primary=(original,), supplemental=(extra,))
                corpus.failure = error
                owner, card = lookup(corpus), preview()
                owner.ranker.frequencies.unavailable = "unavailable"
                choices = owner.fetch_unsplit(card)["whole"]
                self.assertEqual(choices[0].text, original.text)
                self.assertEqual(len(choices), 1 if error else 2)

    def test_supplemental_duplicates_and_all_misses_do_not_force_twelve_choices(self):
        for rows in ((), (candidate("他有心動過速。"), candidate("他有心动过速。"))):
            corpus = Corpus(supplemental=rows)
            owner = lookup(corpus)
            choices = owner.fetch_unsplit(preview())["whole"]
            self.assertEqual(len(choices), 1 if rows else 0)


if __name__ == "__main__":
    unittest.main()
