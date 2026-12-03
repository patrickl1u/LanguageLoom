"""Tests for selective-add preview payload composition."""

from __future__ import annotations

import unittest
from dataclasses import replace

from anki_builder_app.content.definition_lookup import (
    DefinitionLookupResult,
    DefinitionOverride,
)
from anki_builder_app.content.dictionaries.entries import (
    mandarin_pronunciation_option,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    DictionaryMatchConfirmation,
    SelectiveAddPreview,
    SelectiveCardState,
    SelectiveCardStateEntry,
    SelectiveCardStateSnapshot,
    SelectiveSenseOption,
    SplitEligibilityCode,
)
from anki_builder_app.deck_content.sense_split import (
    build_base_note_key,
    build_sense_note_key,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.evidence import (
    MAX_PREVIEW_SOURCE_LINKS,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.preview import (
    dictionary_match_confirmation_payload,
    option_description_with_override,
    selective_preview_payload,
    selective_sense_selection_payload,
    selective_split_add_loading_payload,
    selective_split_write_plan,
    selective_unsplit_add_loading_payload,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.pronunciation import (
    MAX_PRONUNCIATION_PROVENANCE_LINES,
    pronunciation_provenance_label,
)
from anki_builder_app.languages import (
    DictionaryBundle,
    DictionarySenseData,
    DictionarySuggestion,
    PronunciationOption,
    PronunciationProvenance,
)


TERM = "lake"
KAIKKI_URL = "https://kaikki.org/dictionary/Chinese/meaning/l/la/lake.html"


class SelectiveAddPresentationTests(unittest.TestCase):
    def test_preview_action_matrix_distinguishes_add_update_save_and_review(
        self,
    ) -> None:
        conflicting_base = build_base_note_key(
            trad=TERM,
            simp="",
            pos_key="noun",
            pinyin="hu2 po1",
        )
        cases = (
            (
                "add",
                SelectiveCardStateSnapshot(
                    unsplit_cards=(
                        _state_entry("new", SelectiveCardState.NEW),
                    ),
                ),
                "Add",
                "Choose how to add this card.",
            ),
            (
                "update",
                SelectiveCardStateSnapshot(
                    unsplit_cards=(
                        _state_entry(
                            "existing",
                            SelectiveCardState.EXISTING_SUSPENDED,
                        ),
                    ),
                ),
                "Update",
                "Keep as one card lets you choose a sentence and update the existing card",
            ),
            (
                "save-mixed-cardless",
                SelectiveCardStateSnapshot(
                    unsplit_cards=(
                        _state_entry("new", SelectiveCardState.NEW),
                        _state_entry(
                            "existing",
                            SelectiveCardState.EXISTING_NO_CARDS,
                        ),
                    ),
                ),
                "Save",
                (
                    "Save Cards will add 1 new card and recreate cards for 1 "
                    "existing note with no cards."
                ),
            ),
            (
                "recreate",
                SelectiveCardStateSnapshot(
                    unsplit_cards=(
                        _state_entry(
                            "existing",
                            SelectiveCardState.EXISTING_NO_CARDS,
                        ),
                    ),
                ),
                "Recreate",
                "regenerate them without deleting the note",
            ),
            (
                "review",
                SelectiveCardStateSnapshot(
                    split_cards=(
                        _state_entry(
                            build_sense_note_key(conflicting_base, 1),
                            SelectiveCardState.EXISTING_UNSUSPENDED,
                            is_target=False,
                        ),
                    ),
                    unsplit_cards=(
                        _state_entry(
                            conflicting_base,
                            SelectiveCardState.EXISTING_MIXED,
                        ),
                    ),
                ),
                "Review",
                "Neither Add Cards write path is safe.",
            ),
            (
                "review split-only",
                SelectiveCardStateSnapshot(
                    split_cards=(
                        _state_entry(
                            "split",
                            SelectiveCardState.EXISTING_SUSPENDED,
                        ),
                    ),
                    unsplit_cards=(
                        _state_entry("unsplit", SelectiveCardState.NEW),
                    ),
                ),
                "Review",
                "Use Split by meaning to add or update compatible individual senses.",
            ),
        )

        for name, snapshot, action, detail in cases:
            with self.subTest(name=name):
                payload = selective_preview_payload(
                    replace(_preview(), card_state_snapshot=snapshot)
                )

                self.assertEqual(payload.content, f"{action} {TERM}")
                self.assertEqual(
                    payload.embeds[0].title,
                    f"{action} {TERM}",
                )
                self.assertIn(detail, payload.embeds[0].description)

    def test_mixed_write_plan_names_add_update_and_recreate_work(self) -> None:
        base = _preview(source_urls=("", ""))
        first, second = base.options
        third = replace(
            second,
            option_id="b1:s2-copy",
            note_key=f"{second.note_key}-copy",
        )
        options = (
            replace(first, card_state=SelectiveCardState.NEW),
            replace(second, card_state=SelectiveCardState.EXISTING_SUSPENDED),
            replace(third, card_state=SelectiveCardState.EXISTING_NO_CARDS),
        )
        preview = replace(base, options=options)

        plan = selective_split_write_plan(options)
        loading = selective_split_add_loading_payload(
            preview,
            tuple(option.option_id for option in options),
        )

        self.assertEqual(
            plan,
            (
                "Save Split Cards will add 1 new card, update 1 existing card, "
                "and recreate cards for 1 existing note with no cards."
            ),
        )
        self.assertEqual(loading.content, "Saving 3 split cards.")
        self.assertIn(plan, loading.embeds[0].description)

    def test_unsplit_loading_copy_matches_save_and_pure_recreate_actions(
        self,
    ) -> None:
        base = _preview()
        mixed = replace(
            base,
            card_state_snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    _state_entry("new", SelectiveCardState.NEW),
                    _state_entry(
                        "cardless",
                        SelectiveCardState.EXISTING_NO_CARDS,
                    ),
                ),
            ),
        )
        recreate = replace(
            base,
            card_state_snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    _state_entry(
                        "cardless-one",
                        SelectiveCardState.EXISTING_NO_CARDS,
                    ),
                    _state_entry(
                        "cardless-two",
                        SelectiveCardState.EXISTING_NO_CARDS,
                    ),
                ),
            ),
        )

        mixed_loading = selective_unsplit_add_loading_payload(mixed)
        recreate_loading = selective_unsplit_add_loading_payload(recreate)

        self.assertIn("Saving 2 card targets", mixed_loading.content)
        self.assertIn("Save Cards will add 1 new card", mixed_loading.content)
        self.assertIn("Recreating 2 card targets", recreate_loading.content)
        self.assertIn(
            "2 existing notes with no cards",
            recreate_loading.content,
        )

    def test_alternate_patch_can_update_exact_target_but_reviews_orphans(
        self,
    ) -> None:
        exact_target = _state_entry(
            "canonical",
            SelectiveCardState.EXISTING_SUSPENDED,
        )
        base = replace(
            _preview(),
            options=(),
            split_eligibility_code=SplitEligibilityCode.ALTERNATE_FORM_PATCH,
            disabled_reason=(
                "This term resolves as an alternate form. Saving will patch "
                "the canonical card family shown below."
            ),
        )

        exact_payload = selective_preview_payload(
            replace(
                base,
                card_state_snapshot=SelectiveCardStateSnapshot(
                    split_cards=(exact_target,),
                ),
            )
        )

        self.assertEqual(exact_payload.content, f"Update {TERM}")
        self.assertEqual(exact_payload.embeds[0].title, f"Update {TERM}")
        self.assertIn("Saving will patch", exact_payload.embeds[0].description)
        self.assertEqual(
            next(
                field.value
                for field in exact_payload.embeds[0].fields
                if field.name == "Target Card State"
            ),
            "Canonical: Existing · Suspended",
        )

        blocked_payload = selective_preview_payload(
            replace(
                base,
                card_state_snapshot=SelectiveCardStateSnapshot(
                    split_cards=(
                        exact_target,
                        _state_entry(
                            "orphan",
                            SelectiveCardState.EXISTING_UNSUSPENDED,
                            is_target=False,
                            blocks_direct_write=True,
                        ),
                    ),
                ),
            )
        )

        self.assertEqual(blocked_payload.content, f"Review {TERM}")
        self.assertEqual(blocked_payload.embeds[0].title, f"Review {TERM}")
        self.assertIn(
            "Use `/edit` to inspect and repair the card family",
            blocked_payload.embeds[0].description,
        )

    def test_disjoint_mixed_families_route_to_manual_senses(self) -> None:
        base = _preview()
        verb_base = build_base_note_key(
            trad=TERM,
            simp="",
            pos_key="verb",
            pinyin="hu2 po1",
        )
        verb_option = replace(
            base.options[0],
            pos_key="verb",
            pos_label="Verb",
            base_note_key=verb_base,
            note_key=build_sense_note_key(verb_base, 1),
            card_state=SelectiveCardState.EXISTING_SUSPENDED,
        )
        noun_base = build_base_note_key(
            trad=TERM,
            simp="",
            pos_key="noun",
            pinyin="hu2 po1",
        )
        preview = replace(
            base,
            options=(verb_option,),
            card_state_snapshot=SelectiveCardStateSnapshot(
                split_cards=(
                    SelectiveCardStateEntry(
                        note_key=verb_option.note_key,
                        label="Verb sense 1",
                        card_state=SelectiveCardState.EXISTING_SUSPENDED,
                        option_id=verb_option.option_id,
                    ),
                ),
                unsplit_cards=(
                    SelectiveCardStateEntry(
                        note_key=noun_base,
                        label="Noun family",
                        card_state=SelectiveCardState.EXISTING_UNSUSPENDED,
                    ),
                ),
            ),
        )

        payload = selective_preview_payload(preview)

        self.assertEqual(payload.content, f"Review {TERM}")
        self.assertIn(
            "Use Split by meaning to add or update compatible individual senses",
            payload.embeds[0].description,
        )
        self.assertNotIn(
            "Neither Add Cards write path is safe",
            payload.embeds[0].description,
        )

    def test_non_target_unsplit_family_does_not_claim_direct_update(self) -> None:
        base = _preview()
        separate_key = build_base_note_key(
            trad=TERM,
            simp="",
            pos_key="noun",
            pinyin="alternate-reading",
        )
        preview = replace(
            base,
            card_state_snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    SelectiveCardStateEntry(
                        note_key=base.options[0].base_note_key,
                        label="Noun family · hu2 po1 · noun",
                        card_state=SelectiveCardState.NEW,
                    ),
                    SelectiveCardStateEntry(
                        note_key=separate_key,
                        label="Noun family · alternate-reading · noun",
                        card_state=SelectiveCardState.EXISTING_SUSPENDED,
                        is_target=False,
                    ),
                ),
            ),
        )

        payload = selective_preview_payload(preview)

        self.assertEqual(payload.content, f"Add {TERM}")
        self.assertIn(
            "Add Card writes only the Direct Unsplit Targets",
            payload.embeds[0].description,
        )
        self.assertNotIn("to update it without splitting", payload.embeds[0].description)

    def test_enriched_definition_previews_keep_update_action_and_state(
        self,
    ) -> None:
        override = DefinitionOverride(
            definition="A body of inland water.",
            source="custom",
            part_of_speech="Noun",
        )
        lookup = DefinitionLookupResult(
            status="ok",
            decision="review",
            definition_en="A body of inland water.",
            search_cues=("lake",),
        )
        snapshot = SelectiveCardStateSnapshot(
            unsplit_cards=(
                _state_entry(
                    "enriched",
                    SelectiveCardState.EXISTING_NO_CARDS,
                ),
            ),
        )

        for enrichment in (
            {"definition_override": override},
            {"definition_lookup": lookup},
        ):
            with self.subTest(enrichment=tuple(enrichment)):
                payload = selective_preview_payload(
                    replace(
                        _preview(),
                        card_state_snapshot=snapshot,
                        **enrichment,
                    )
                )

                self.assertEqual(payload.content, f"Recreate {TERM}")
                self.assertEqual(payload.embeds[0].title, f"Recreate {TERM}")
                self.assertEqual(
                    next(
                        field.value
                        for field in payload.embeds[0].fields
                        if field.name == "Target Card State"
                    ),
                    "Enriched: Existing · No cards",
                )

    def test_morphology_suggestion_explains_dictionary_identity_change(
        self,
    ) -> None:
        payload = dictionary_match_confirmation_payload(
            DictionaryMatchConfirmation(
                raw_term="\u98df\u3079\u305f",
                requested_term="\u98df\u3079\u305f",
                suggestion=DictionarySuggestion(
                    matched_term="\u98df\u3079\u308b",
                    entries=({"expression": "\u98df\u3079\u308b"},),
                    reason="morphology-normalized",
                ),
            )
        )

        fields = {
            field.name: field.value
            for field in payload.embeds[0].fields
        }
        self.assertEqual(fields["Requested"], "\u98df\u3079\u305f")
        self.assertEqual(fields["Suggested"], "\u98df\u3079\u308b")
        self.assertEqual(
            fields["Difference"],
            "normalized to its Japanese dictionary form",
        )

    def test_preview_maps_distinct_readings_to_dictionary_registers(self) -> None:
        pronunciations = (
            mandarin_pronunciation_option(
                "hu2 po1",
                ("putonghua", "standard"),
            ),
            mandarin_pronunciation_option("hu2 bo2", ("guoyu",)),
            mandarin_pronunciation_option("hu2 po4", ("taiwan-variant",)),
        )
        preview = _preview(pronunciations=pronunciations)

        payload = selective_preview_payload(preview)
        fields = {field.name: field.value for field in payload.embeds[0].fields}

        self.assertEqual(
            fields["Pronunciation by register"],
            (
                "`hu2 po1` \u2014 Putonghua (Mainland standard)\n"
                "`hu2 bo2` \u2014 Guoyu (Taiwan standard)\n"
                "`hu2 po4` \u2014 Taiwan variant"
            ),
        )
        self.assertEqual(
            pronunciation_provenance_label(pronunciations[0]),
            "Putonghua",
        )
        self.assertEqual(
            pronunciation_provenance_label(
                mandarin_pronunciation_option(
                    "hu2 po5",
                    ("mainland-variant",),
                )
            ),
            "Mainland Variant",
        )
        self.assertIn(
            "Pronunciation by register",
            {
                field.name
                for field in selective_sense_selection_payload(
                    preview
                ).embeds[0].fields
            },
        )

    def test_sense_selection_payload_summarizes_selected_definitions(self) -> None:
        preview = _preview(source_urls=("", ""))

        payload = selective_sense_selection_payload(
            preview,
            selected_option_ids=(preview.options[1].option_id,),
        )
        fields = {field.name: field.value for field in payload.embeds[0].fields}

        self.assertEqual(payload.embeds[0].fields[0].name, "Selected Senses")
        self.assertEqual(
            fields["Selected Senses"],
            "Noun sense 1: definition 2",
        )

    def test_pronunciation_origins_merge_duplicate_reading_evidence(self) -> None:
        preview = _preview(
            pronunciations=(
                mandarin_pronunciation_option("hu2 po1", ("putonghua",)),
                mandarin_pronunciation_option("HU2 PO1", ("standard",)),
                mandarin_pronunciation_option("hu2 bo2", ("guoyu",)),
            )
        )

        payload = selective_preview_payload(preview)
        origins = next(
            field.value
            for field in payload.embeds[0].fields
            if field.name == "Pronunciation by register"
        )

        self.assertEqual(
            origins.splitlines(),
            [
                "`hu2 po1` \u2014 Putonghua (Mainland standard)",
                "`hu2 bo2` \u2014 Guoyu (Taiwan standard)",
            ],
        )

    def test_pronunciation_origins_cap_long_variant_lists(self) -> None:
        preview = _preview(
            pronunciations=tuple(
                mandarin_pronunciation_option(f"reading-{index}")
                for index in range(MAX_PRONUNCIATION_PROVENANCE_LINES + 2)
            )
        )

        payload = selective_preview_payload(preview)
        origins = next(
            field.value
            for field in payload.embeds[0].fields
            if field.name == "Pronunciation by register"
        )

        self.assertEqual(
            len(origins.splitlines()),
            MAX_PRONUNCIATION_PROVENANCE_LINES + 1,
        )
        self.assertEqual(origins.splitlines()[-1], "\u2026 and 2 more")

    def test_japanese_reading_details_use_source_owned_provenance(self) -> None:
        restricted = PronunciationOption(
            "\u3042\u3059",
            (
                PronunciationProvenance(
                    "spelling",
                    "restriction:\u660e\u65e5",
                    "Only with \u660e\u65e5",
                    "Restricted to spelling: \u660e\u65e5",
                ),
                PronunciationProvenance(
                    "usage",
                    "info:irregular kana usage",
                    "irregular kana usage",
                    "irregular kana usage",
                ),
            ),
        )
        preview = replace(
            _preview(pronunciations=(restricted,)),
            pronunciation_label="Kana",
        )

        payload = selective_preview_payload(preview)
        details = next(
            field.value
            for field in payload.embeds[0].fields
            if field.name == "Reading details"
        )

        self.assertEqual(
            details,
            (
                "`\u3042\u3059` \u2014 Restricted to spelling: \u660e\u65e5"
                " / irregular kana usage"
            ),
        )
        self.assertEqual(
            pronunciation_provenance_label(restricted),
            "Only with \u660e\u65e5 / irregular kana usage",
        )

    def test_unclassified_japanese_readings_do_not_claim_mandarin_register(self) -> None:
        preview = replace(
            _preview(
                pronunciations=(
                    PronunciationOption("\u3042\u3057\u305f"),
                    PronunciationOption("\u3042\u3059"),
                )
            ),
            pronunciation_label="Kana",
        )

        payload = selective_preview_payload(preview)

        self.assertNotIn(
            "Pronunciation by register",
            {field.name for field in payload.embeds[0].fields},
        )

    def test_preview_links_and_deduplicates_dictionary_sources(self) -> None:
        preview = _preview(source_urls=(KAIKKI_URL, KAIKKI_URL))

        payload = selective_preview_payload(preview)
        source = next(
            field
            for field in payload.embeds[0].fields
            if field.name == "Dictionary Source"
        )

        self.assertEqual(
            source.value,
            f"[Kaikki \u2014 {TERM}]({KAIKKI_URL})",
        )
        self.assertEqual(len(source.value.splitlines()), 1)
        sense_source = next(
            field.value
            for field in selective_sense_selection_payload(
                preview
            ).embeds[0].fields
            if field.name == "Dictionary Source"
        )
        self.assertEqual(sense_source, source.value)

    def test_japanese_dictionary_source_identifies_jisho_and_jmdict(self) -> None:
        source_url = "https://jisho.org/search/%E7%8C%AB"
        preview = replace(
            _preview(source_urls=(source_url,)),
            term="\u732b",
            matched_term="\u732b",
            pronunciation_label="Kana",
        )

        payload = selective_preview_payload(preview)
        source = next(
            field
            for field in payload.embeds[0].fields
            if field.name == "Dictionary Source"
        )

        self.assertEqual(
            source.value,
            f"[Jisho (JMdict) \u2014 \u732b]({source_url})",
        )

    def test_preview_caps_dictionary_source_links(self) -> None:
        source_count = MAX_PREVIEW_SOURCE_LINKS + 2
        preview = _preview(
            source_urls=tuple(
                f"https://dictionary.example/source-{index}"
                for index in range(source_count)
            )
        )

        payload = selective_preview_payload(preview)
        source = next(
            field
            for field in payload.embeds[0].fields
            if field.name == "Dictionary Sources"
        )

        self.assertEqual(len(source.value.splitlines()), MAX_PREVIEW_SOURCE_LINKS + 1)
        self.assertEqual(source.value.splitlines()[-1], "\u2026 and 2 more sources")

    def test_preview_omits_unusable_dictionary_source_urls(self) -> None:
        unsafe_urls = (
            "javascript:alert(1)",
            "https://user:secret@example.com/dictionary",
            "https://example.com/contains whitespace",
            "https:///missing-host",
            "https://[invalid",
        )

        for source_url in unsafe_urls:
            with self.subTest(source_url=source_url):
                payload = selective_preview_payload(
                    _preview(source_urls=(source_url,))
                )

                self.assertNotIn(
                    "Dictionary Source",
                    {field.name for field in payload.embeds[0].fields},
                )

    def test_preview_escapes_dictionary_source_markdown(self) -> None:
        preview = replace(
            _preview(source_urls=("https://example.com/dict(test)",)),
            matched_term="la[ke]",
        )

        payload = selective_preview_payload(preview)
        source = next(
            field.value
            for field in payload.embeds[0].fields
            if field.name == "Dictionary Source"
        )

        self.assertEqual(
            source,
            (
                "[Source \u2014 la\\[ke\\]]"
                "(https://example.com/dict%28test%29)"
            ),
        )

    def test_definition_lookup_links_exact_zhwiki_evidence(self) -> None:
        lookup = DefinitionLookupResult(
            status="ok",
            decision="review",
            definition_en="A body of inland water.",
            search_cues=("\u6e56\u6cca",),
        )
        preview = replace(_preview(), definition_lookup=lookup)

        payload = selective_preview_payload(preview)
        evidence = next(
            field
            for field in payload.embeds[0].fields
            if field.name == "Definition Evidence"
        )

        self.assertEqual(
            evidence.value,
            (
                "[Chinese Wikipedia \u2014 \u6e56\u6cca]"
                "(https://zh.wikipedia.org/wiki/%E6%B9%96%E6%B3%8A)"
            ),
        )

    def test_definition_lookup_omits_unavailable_evidence_links(self) -> None:
        results = (
            DefinitionLookupResult(
                status="ok",
                decision="reject",
                definition_en="Rejected definition.",
                search_cues=("\u6e56\u6cca",),
            ),
            DefinitionLookupResult(
                status="ok",
                decision="review",
                definition_en="A body of inland water.",
                search_cues=(),
            ),
        )

        for lookup in results:
            with self.subTest(lookup=lookup):
                payload = selective_preview_payload(
                    replace(_preview(), definition_lookup=lookup)
                )

                self.assertNotIn(
                    "Definition Evidence",
                    {field.name for field in payload.embeds[0].fields},
                )

    def test_custom_definition_does_not_claim_dictionary_provenance(self) -> None:
        preview = replace(
            _preview(source_urls=(KAIKKI_URL,)),
            definition_override=DefinitionOverride(
                definition="A body of inland water.",
                source="custom",
                part_of_speech="Noun",
            ),
        )

        payload = selective_preview_payload(preview)

        self.assertNotIn(
            "Dictionary Source",
            {field.name for field in payload.embeds[0].fields},
        )

    def test_definition_evidence_and_override_keep_exact_existing_state(self) -> None:
        base = _preview()
        existing_option = replace(
            base.options[0],
            card_state=SelectiveCardState.EXISTING_SUSPENDED,
        )
        override = DefinitionOverride(
            definition="A body of inland water.",
            source="custom",
            part_of_speech="Noun",
        )
        lookup = DefinitionLookupResult(
            status="ok",
            decision="review",
            definition_en="A body of inland water.",
            search_cues=("lake",),
        )

        for evidence in (
            {"definition_override": override},
            {"definition_lookup": lookup},
        ):
            with self.subTest(evidence=tuple(evidence)):
                payload = selective_preview_payload(
                    replace(
                        base,
                        options=(existing_option,),
                        card_state_snapshot=SelectiveCardStateSnapshot(
                            split_cards=(
                                SelectiveCardStateEntry(
                                    note_key=existing_option.note_key,
                                    label="Noun sense 1",
                                    card_state=(
                                        SelectiveCardState.EXISTING_SUSPENDED
                                    ),
                                    option_id=existing_option.option_id,
                                ),
                            ),
                        ),
                        **evidence,
                    )
                )
                state_field = next(
                    field
                    for field in payload.embeds[0].fields
                    if field.name == "Target Card State"
                )
                self.assertIn("Existing · Suspended", state_field.value)

        self.assertIn(
            "Existing · Suspended",
            option_description_with_override(
                base,
                existing_option,
                override,
            ),
        )


def _preview(
    *,
    pronunciations: tuple[PronunciationOption, ...] = (
        mandarin_pronunciation_option("hu2 po1"),
    ),
    source_urls: tuple[str, ...] = ("",),
) -> SelectiveAddPreview:
    bundles: list[DictionaryBundle] = []
    options: list[SelectiveSenseOption] = []
    for index, source_url in enumerate(source_urls or ("",)):
        definition = f"definition {index + 1}"
        bundles.append(
            DictionaryBundle(
                part_of_speech_key="noun",
                part_of_speech_label="Noun",
                definitions=(definition,),
                example_text="",
                pronunciation=pronunciations[0].value,
                source_url=source_url,
                senses=(DictionarySenseData(definition, pronunciations),),
                pronunciation_options=pronunciations,
            )
        )
        options.append(
            SelectiveSenseOption(
                option_id=f"b{index}:s1",
                bundle_index=index,
                sense_index=1,
                pos_key="noun",
                pos_label="Noun",
                definition=definition,
                definition_source="dictionary",
                pronunciation=pronunciations[0].value,
                pronunciation_options=pronunciations,
                base_note_key=f"{TERM}:b{index}",
                note_key=f"{TERM}:b{index}:s1",
            )
        )
    return SelectiveAddPreview(
        raw_term=TERM,
        term=TERM,
        primary=TERM,
        secondary="",
        matched_term=TERM,
        entries=(),
        seed_definitions=(),
        seed_pronunciation=pronunciations[0].value,
        bundles=tuple(bundles),
        alt_forms=(),
        usage_notes="",
        options=tuple(options),
        pronunciation_label="Pinyin",
    )


def _state_entry(
    note_key: str,
    state: SelectiveCardState,
    *,
    is_target: bool = True,
    blocks_direct_write: bool = False,
) -> SelectiveCardStateEntry:
    return SelectiveCardStateEntry(
        note_key=note_key,
        label=note_key.title(),
        card_state=state,
        is_target=is_target,
        blocks_direct_write=blocks_direct_write,
    )


if __name__ == "__main__":
    unittest.main()
