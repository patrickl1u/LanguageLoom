"""Pure fixtures shared by mirrored Discord session owner tests."""
from __future__ import annotations
from pathlib import Path
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitReviewProvenance,
)
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitSenseDisposition,
    AutoSplitSenseDispositionEntry,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.workflows.editing.models import (
    SentenceAudioPreview,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveExampleCandidate,
    SelectiveSenseOption,
    SelectiveSenseSelection,
)


def fixture_state(note_id: int) -> NoteEditState:
    return NoteEditState(
        note_id=note_id,
        note_key=f"key-{note_id}",
        revision="test-revision",
        fields={},
        profile_id="profile-a",
        template_id="template-a",
    )


def fixture_selection() -> SelectiveSenseSelection:
    return SelectiveSenseSelection(
        SelectiveAddPreview(
            raw_term="term",
            term="term",
            primary="term",
            secondary="",
            matched_term="term",
            entries=(),
            seed_definitions=(),
            seed_pronunciation="",
            bundles=(),
            alt_forms=(),
            usage_notes="",
            options=(),
            profile_id="profile-a",
        )
    )


def fixture_review_selection() -> SelectiveSenseSelection:
    options = (
        fixture_sense_option("one", 1),
        fixture_sense_option("two", 2),
    )
    preview = SelectiveAddPreview(
        raw_term="term",
        term="term",
        primary="term",
        secondary="",
        matched_term="term",
        entries=(),
        seed_definitions=(),
        seed_pronunciation="",
        bundles=(),
        alt_forms=(),
        usage_notes="",
        options=options,
    )
    examples = {
        option.option_id: SelectiveExampleCandidate(
            f"{option.option_id}:reviewed",
            f"sentence {option.sense_index}",
            "",
            "reviewed",
            "auto-split",
            "reviewed",
            "",
        )
        for option in options
    }
    return SelectiveSenseSelection(
        preview,
        selected_option_ids=("one", "two"),
        example_groups=tuple(
            (option_id, (candidate,)) for option_id, candidate in examples.items()
        ),
        chosen_examples=tuple(examples.items()),
        pronunciation_selections=(("one", "term"), ("two", "term")),
    )


def fixture_sense_option(option_id: str, sense_index: int) -> SelectiveSenseOption:
    return SelectiveSenseOption(
        option_id,
        0,
        sense_index,
        "noun",
        "noun",
        f"meaning {sense_index}",
        "dictionary",
        "term",
        (),
        "base",
        f"base:s{sense_index}",
    )


def fixture_review_provenance() -> AutoSplitReviewProvenance:
    return AutoSplitReviewProvenance(
        "policy",
        "model",
        "digest",
        "analyzer",
        "artifact",
        "corpus",
        2,
        0,
    )


def fixture_review_dispositions() -> tuple[AutoSplitSenseDispositionEntry, ...]:
    return tuple(
        AutoSplitSenseDispositionEntry(
            option_id,
            AutoSplitSenseDisposition.ACTIVE,
        )
        for option_id in ("one", "two")
    )


def fixture_selective_candidate(
    candidate_id: str,
    text: str,
) -> SelectiveExampleCandidate:
    return SelectiveExampleCandidate(
        candidate_id,
        text,
        "",
        "corpus",
        "all",
        "corpus",
        "SRC",
    )


def fixture_sentence_preview(filename: str) -> SentenceAudioPreview:
    return SentenceAudioPreview(
        sentence_text="sentence",
        pronunciation_text="sentence",
        example_html="<b>sentence</b>",
        example_source="custom",
        example_flag="",
        audio_field=f"[sound:{filename}]",
        audio_path=Path(filename),
        original_audio_field="",
    )
