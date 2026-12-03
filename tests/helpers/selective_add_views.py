"""Focused fixtures for selective-add Discord view tests."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.workflows.example_translations import ExampleTranslations

from tests.helpers.discord_display import DisplayRequest, ChineseDisplayFormatter

import asyncio
from anki_builder_app.concurrency.lookup import LookupExecutor
from anki_builder_app.concurrency.execution import MutationExecutor, ProviderExecutor
from anki_builder_app.interfaces.discord.workflows.selective_add.card_status import (
    SelectivePreviewTasks,
)
from dataclasses import replace
from types import SimpleNamespace

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitExposureDecision,
    AutoSplitExposurePolicy,
    AutoSplitExposureReason,
    AutoSplitExposureState,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveCardState,
    SelectiveCardStateEntry,
    SelectiveCardStateSnapshot,
    SelectiveSenseOption,
    SelectiveSenseSelection,
    SplitEligibilityCode,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import EditSessionId
from anki_builder_app.interfaces.discord.edit_sessions.selective_add import (
    SelectiveAddSessionService,
)
from anki_builder_app.languages import (
    DictionaryBundle,
    DictionarySenseData,
    PronunciationOption,
)
from tests.helpers.edit_sessions import build_edit_session_services
from tests.helpers.discord_callbacks import InlineWorkExecutor

from anki_builder_app.content.auto_split.config import SenseAutoSplitConfig
from anki_builder_app.content.auto_split.policy_release import (
    INITIAL_AUTO_SPLIT_POLICY_RELEASE,
)
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePayload
from tests.helpers.selective_workflows import (
    SelectiveWorkflowFixture,
)


FIRST_READING = "reading-one"
SECOND_READING = "reading-two"
OPTION_ID = "b0:s1"
BASE_NOTE_KEY = "term|term|verb|reading-one"
SPLIT_NOTE_KEY = f"{BASE_NOTE_KEY}|sense|1"


def selective_context() -> DiscordRequestContext:
    return DiscordRequestContext(
        user_id=123,
        guild_id=456,
        channel_id=789,
        profile_id="profile-selective",
    )


def selective_preview(
    *,
    option_state: SelectiveCardState = SelectiveCardState.NEW,
    snapshot: SelectiveCardStateSnapshot | None = None,
    split_eligibility_code: SplitEligibilityCode = SplitEligibilityCode.ELIGIBLE,
) -> SelectiveAddPreview:
    readings = (
        PronunciationOption(FIRST_READING),
        PronunciationOption(SECOND_READING),
    )
    bundle = DictionaryBundle(
        part_of_speech_key="verb",
        part_of_speech_label="Verb",
        definitions=("to test",),
        example_text="",
        pronunciation=FIRST_READING,
        source_url="https://example.invalid/dictionary",
        senses=(DictionarySenseData("to test", readings),),
        pronunciation_options=readings,
    )
    option = SelectiveSenseOption(
        option_id=OPTION_ID,
        bundle_index=0,
        sense_index=1,
        pos_key="verb",
        pos_label="Verb",
        definition="to test",
        definition_source="dictionary",
        pronunciation=FIRST_READING,
        pronunciation_options=readings,
        base_note_key=BASE_NOTE_KEY,
        note_key=SPLIT_NOTE_KEY,
        card_state=option_state,
    )
    return SelectiveAddPreview(
        raw_term="term",
        term="term",
        primary="term",
        secondary="",
        matched_term="term",
        entries=(),
        seed_definitions=(),
        seed_pronunciation=FIRST_READING,
        bundles=(bundle,),
        alt_forms=(),
        usage_notes="",
        options=(option,),
        unsplit_target_identities=((0, BASE_NOTE_KEY, "Verb"),),
        profile_id="profile-selective",
        language_pack_id="zh",
        card_template_id="chinese-vocab",
        split_eligibility_code=split_eligibility_code,
        card_state_snapshot=snapshot or SelectiveCardStateSnapshot(),
    )


def card_entry(
    note_key: str,
    state: SelectiveCardState,
    *,
    option_id: str = "",
    is_target: bool = True,
    blocks_direct_write: bool = False,
) -> SelectiveCardStateEntry:
    return SelectiveCardStateEntry(
        note_key=note_key,
        label="Verb sense 1" if option_id else "Verb",
        card_state=state,
        option_id=option_id,
        is_target=is_target,
        blocks_direct_write=blocks_direct_write,
    )


def preview_with_option_state(
    preview: SelectiveAddPreview,
    state: SelectiveCardState,
) -> SelectiveAddPreview:
    option = replace(preview.options[0], card_state=state)
    snapshot = SelectiveCardStateSnapshot(
        split_cards=(
            card_entry(
                option.note_key,
                state,
                option_id=option.option_id,
            ),
        ),
        unsplit_cards=preview.card_state_snapshot.unsplit_cards,
    )
    return replace(preview, options=(option,), card_state_snapshot=snapshot)


def store_selection(
    preview: SelectiveAddPreview,
    *,
    selected_option_ids: tuple[str, ...] = (),
    pronunciation: str | None = None,
) -> tuple[SelectiveAddSessionService, EditSessionId]:
    selection = SelectiveSenseSelection(
        preview,
        selected_option_ids=selected_option_ids,
        example_groups=tuple((option_id, ()) for option_id in selected_option_ids),
        pronunciation_selections=(
            tuple(
                (
                    option_id,
                    pronunciation or preview.option_by_id(option_id).pronunciation,
                )
                for option_id in selected_option_ids
            )
        ),
    )
    sessions = build_edit_session_services().selective_add
    session_id = sessions.create(
        selection,
        user_id=123,
        guild_id=456,
    )
    return sessions, session_id


def buttons_by_label(view) -> dict[str, object]:
    return {
        child.label: child for child in view.children if getattr(child, "label", None)
    }


def select_by_type(view, expected_type):
    for child in view.children:
        if isinstance(child, expected_type):
            return child
    raise AssertionError(f"missing select {expected_type.__name__}")


class LookupPortFake:
    async def run(self, user_id, function, /, *args, **kwargs):
        return await asyncio.to_thread(function, *args, **kwargs)




class SelectiveViewContainer:
    def __call__(self, context):
        return DisplayRequest()

    """Tiny container exposing only the long-lived view dependency."""

    def __init__(
        self,
        *,
        exposure_decision: AutoSplitExposureDecision | None = None,
    ) -> None:
        self.preview_tasks = SelectivePreviewTasks()
        self.translations = ExampleTranslations(None, InlineWorkExecutor(), source_language="ZH", target_language="en-US")
        self.exposure = _Exposure(
            exposure_decision
            or AutoSplitExposureDecision(
                AutoSplitExposureState.HIDDEN,
                AutoSplitExposureReason.FEATURE_DISABLED,
            )
        )

    def get(self, dependency):
        if dependency.__name__ == "DiscordMessagePresenter":
            return FakePresenter()
        if dependency is ChineseDisplayFormatter:
            return ChineseDisplayFormatter("both", "zh")
        if dependency is SelectivePreviewTasks:
            return self.preview_tasks
        if dependency is ExampleTranslations:
            return self.translations
        if dependency is LookupExecutor:
            return LookupPortFake()
        if dependency in {MutationExecutor, ProviderExecutor}:
            return InlineWorkExecutor()
        if dependency is AutoSplitExposurePolicy:
            return self.exposure
        raise KeyError(dependency)


class _Exposure:
    def __init__(self, decision: AutoSplitExposureDecision) -> None:
        self._decision = decision

    def decision(self, preview, *, user_id, entrypoint):
        del preview, user_id, entrypoint
        return self._decision


class FakeInteraction:
    """Minimal interaction surface used by pronunciation callbacks."""

    def __init__(self) -> None:
        self.id = 1005
        self.user = SimpleNamespace(id=123)
        self.guild_id = 456
        self.channel_id = 789
        self.response = FakeResponse()
        self.followup = FakeFollowup()
        self.message = FakeMessage()


class FakeResponse:
    def __init__(self) -> None:
        self.edits: list[dict[str, object]] = []
        self.messages: list[dict[str, object]] = []
        self.defers: list[dict[str, object]] = []

    async def edit_message(self, **kwargs) -> None:
        self.edits.append(kwargs)

    async def send_message(
        self,
        content: str,
        *,
        ephemeral: bool = False,
        **kwargs,
    ) -> None:
        self.messages.append({"content": content, "ephemeral": ephemeral, **kwargs})

    async def defer(self, **kwargs) -> None:
        self.defers.append(dict(kwargs))


class FakeFollowup:
    def __init__(self) -> None:
        self.sent: list[dict[str, object]] = []

    async def send(self, content: str, **kwargs) -> None:
        self.sent.append({"content": content, **kwargs})


class FakeMessage:
    def __init__(self) -> None:
        self.edits: list[dict[str, object]] = []

    async def edit(self, **kwargs) -> None:
        self.edits.append(dict(kwargs))


async def immediate_to_thread(function, /, *args, **kwargs):
    return function(*args, **kwargs)


def _context() -> DiscordRequestContext:
    return DiscordRequestContext(
        user_id=123, guild_id=456, channel_id=789, profile_id="profile-selective"
    )


class FakeContainer:
    """Request-container fake with the DI shape used by selective add callbacks."""

    def __init__(
        self,
        *,
        workflow: SelectiveWorkflowFixture,
        unsplit_error: Exception | None = None,
        unsplit_result: object | None = None,
        split_error: Exception | None = None,
        split_result: object | None = None,
        llm_error: Exception | None = None,
        exposure: AutoSplitExposurePolicy | None = None,
    ) -> None:
        self.workflow = workflow
        self.unsplit_error = unsplit_error
        self.unsplit_result = unsplit_result
        self.split_error = split_error
        self.split_result = split_result
        self.llm_error = llm_error
        self.exposure = exposure or _disabled_auto_split_exposure()
        self.presenter = FakePresenter()
        session_services = build_edit_session_services()
        self.session_store = session_services.store
        self.sessions = session_services.selective_add
        self.status_tasks = SelectivePreviewTasks()

    def __call__(self, values=None):
        return FakeRequestContainer(self, values or {})

    def get(self, dependency):
        if dependency is ChineseDisplayFormatter:
            return ChineseDisplayFormatter("both", "zh")
        if dependency is LookupExecutor:
            return FakeLookupExecutor()
        if dependency in {MutationExecutor, ProviderExecutor}:
            return InlineWorkExecutor()
        if dependency is SelectivePreviewTasks:
            return self.status_tasks
        if dependency is AutoSplitExposurePolicy:
            return self.exposure
        if dependency.__name__ == "DiscordMessagePresenter":
            return self.presenter
        if dependency is SelectiveAddSessionService:
            return self.sessions
        raise KeyError(dependency)


def _disabled_auto_split_exposure() -> AutoSplitExposurePolicy:
    return AutoSplitExposurePolicy(
        SenseAutoSplitConfig(False, frozenset(), "", None),
        INITIAL_AUTO_SPLIT_POLICY_RELEASE,
    )


class FakeRequestContainer:
    """Context-manager request container fake."""

    def __init__(self, parent: FakeContainer, values: dict[object, object]) -> None:
        self.parent = parent
        self.values = values

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def get(self, dependency):
        if dependency is ChineseDisplayFormatter:
            return ChineseDisplayFormatter("both", "zh")
        name = dependency.__name__
        if name == "ReviewedUnsplitAddWorkflow" and (self.parent.unsplit_error is not None or self.parent.unsplit_result is not None):
            return CallbackSelectiveWorkflow(self.parent.workflow, unsplit_error=self.parent.unsplit_error,
                unsplit_result=self.parent.unsplit_result, split_error=None, split_result=None, llm_error=None)
        if name == "ManualExampleLookup":
            from tests.helpers.learning_corpora import empty_learning_selection
            from anki_builder_app.deck_content.workflows.manual_example_lookup import ManualExampleLookup
            from anki_builder_app.deck_content.workflows.unsplit_example_lookup import UnsplitExampleLookup
            owner = self.parent.workflow.examples
            return ManualExampleLookup(
                sense_lookup=owner, whole_lookup=self.get(UnsplitExampleLookup),
                language_pack=owner.language_pack, corpus_provider=owner.corpus_provider,
                source_registry=owner.corpus_source_registry, ranker=owner.beginner_ranker,
                forms=owner.beginner_forms, timeout_seconds=3.0,
                learning=empty_learning_selection(owner.beginner_ranker),
            )
        if name in {"ReviewedUnsplitAddWorkflow", "UnsplitExampleLookup"}:
            from dataclasses import fields
            from anki_builder_app.deck_content.workflows.reviewed_unsplit_add import ReviewedUnsplitAddWorkflow
            from anki_builder_app.deck_content.workflows.unsplit_example_lookup import UnsplitExampleLookup
            cls = ReviewedUnsplitAddWorkflow if name == "ReviewedUnsplitAddWorkflow" else UnsplitExampleLookup
            owner = self.parent.workflow.unsplit if name == "ReviewedUnsplitAddWorkflow" else self.parent.workflow.examples
            return cls(**{f.name: getattr(owner, f.name) for f in fields(cls)})
        if name in {
            "SelectiveSensePreviewWorkflow",
            "SelectiveSenseExampleWorkflow",
            "SelectiveUnsplitAddWorkflow",
            "SenseSplitCardWorkflow",
        }:
            if (
                self.parent.split_error is not None
                or self.parent.split_result is not None
                or self.parent.llm_error is not None
                or self.parent.unsplit_error is not None
                or self.parent.unsplit_result is not None
            ):
                return CallbackSelectiveWorkflow(
                    self.parent.workflow,
                    unsplit_error=self.parent.unsplit_error,
                    unsplit_result=self.parent.unsplit_result,
                    split_error=self.parent.split_error,
                    split_result=self.parent.split_result,
                    llm_error=self.parent.llm_error,
                )
            return {
                "SelectiveSensePreviewWorkflow": self.parent.workflow.preview,
                "SelectiveSenseExampleWorkflow": self.parent.workflow.examples,
                "SelectiveUnsplitAddWorkflow": self.parent.workflow.unsplit,
                "SenseSplitCardWorkflow": self.parent.workflow.split,
            }[name]
        if name == "AnkiAccessPolicy":
            return FakeWritePolicy()
        if name in {
            "AnkiNoteRepositorySessionFactory",
            "ReadOnlyAnkiNoteRepositorySessionFactory",
        }:
            return self.parent.workflow.repository_sessions
        if name in {"PostWriteSyncCoordinator", "MutationSyncCoordinator"}:
            return self.parent.workflow.sync_coordinator
        if name == "StudyProfile":
            return self.parent.workflow.profile
        if name == "DiscordMessagePresenter":
            return self.parent.presenter
        raise KeyError(dependency)


class CallbackSelectiveWorkflow:
    """Workflow fake for callback-only split/LLM branches."""

    def __init__(
        self,
        delegate: SelectiveWorkflowFixture,
        *,
        unsplit_error: Exception | None,
        unsplit_result: object | None,
        split_error: Exception | None,
        split_result: object | None,
        llm_error: Exception | None,
    ) -> None:
        self.delegate = delegate
        self.unsplit_error = unsplit_error
        self.unsplit_result = unsplit_result
        self.split_error = split_error
        self.split_result = split_result
        self.llm_error = llm_error

    def save(self, preview, *, selected_examples, **kwargs):
        return self.upsert_unsplit(preview, **kwargs)

    def upsert_unsplit(
        self,
        preview,
        *,
        bundle_pronunciations,
        user_id: int,
        guild_id: int | None,
        recreate_missing_cards: bool = False,
    ):
        del recreate_missing_cards
        if self.unsplit_error is not None:
            raise self.unsplit_error
        return self.unsplit_result

    def fetch_examples(self, preview, selected):
        return self.delegate.examples.fetch_examples(preview, selected)

    def generate_llm_examples(self, preview, option_id, *, pronunciation):
        if self.llm_error is not None:
            raise self.llm_error
        return self.delegate.examples.generate_llm_examples(
            preview,
            option_id,
            pronunciation=pronunciation,
        )

    def upsert_split_selection(
        self,
        preview,
        selected_examples,
        *,
        user_id: int,
        guild_id: int | None,
        definition_overrides=None,
        sense_pronunciations=None,
        recreate_missing_cards: bool = False,
    ):
        del recreate_missing_cards
        if self.split_error is not None:
            raise self.split_error
        return self.split_result

    def upsert_auto_split_selection(
        self,
        preview,
        selected_examples,
        *,
        dispositions,
        user_id: int,
        guild_id: int | None,
        definition_overrides=None,
        sense_pronunciations=None,
        recreate_missing_cards: bool = False,
    ):
        del dispositions
        return self.upsert_split_selection(
            preview,
            selected_examples,
            user_id=user_id,
            guild_id=guild_id,
            definition_overrides=definition_overrides,
            sense_pronunciations=sense_pronunciations,
            recreate_missing_cards=recreate_missing_cards,
        )

    def lookup_definition(self, preview, *, bundle_pronunciations):
        return self.delegate.preview.lookup_definition(
            preview,
            bundle_pronunciations=bundle_pronunciations,
        )

    def apply_custom_definition(
        self,
        preview,
        override,
        *,
        bundle_index,
        bundle_pronunciations,
    ):
        return self.delegate.preview.apply_custom_definition(
            preview,
            override,
            bundle_index=bundle_index,
            bundle_pronunciations=bundle_pronunciations,
        )

    def upsert_definition_override(
        self,
        preview,
        *,
        bundle_pronunciations,
        user_id: int,
        guild_id: int | None,
        recreate_missing_cards: bool = False,
    ):
        return self.delegate.split.upsert_definition_override(
            preview,
            bundle_pronunciations=bundle_pronunciations,
            user_id=user_id,
            guild_id=guild_id,
            recreate_missing_cards=recreate_missing_cards,
        )

    def upsert_definition_lookup(
        self,
        preview,
        *,
        bundle_pronunciations,
        user_id: int,
        guild_id: int | None,
        recreate_missing_cards: bool = False,
    ):
        return self.delegate.split.upsert_definition_lookup(
            preview,
            bundle_pronunciations=bundle_pronunciations,
            user_id=user_id,
            guild_id=guild_id,
            recreate_missing_cards=recreate_missing_cards,
        )


class FakeLookupExecutor:
    async def run(self, user_id, function, /, *args, **kwargs):
        return await asyncio.to_thread(function, *args, **kwargs)


class FakeWritePolicy:
    """Write policy fake that records authorization checks."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def ensure_can_write(self, *, context, profile) -> None:
        self.calls.append({"context": context, "profile": profile})

    def preview_binding(self, *, context, profile) -> str:
        self.ensure_can_write(context=context, profile=profile)
        return "test-account-binding"


class FakePresenter:
    """Presenter fake returning a simple Discord payload."""

    def add_cards_summary(self, summary) -> DiscordMessagePayload:
        return DiscordMessagePayload(content="summary")


class WorkflowInteraction:
    """Minimal Discord interaction fake for view callback tests."""

    def __init__(self, *, user_id: int | None = 123) -> None:
        self.id = 1005
        self.user = SimpleNamespace(id=user_id) if user_id is not None else None
        self.guild = SimpleNamespace(id=456)
        self.channel = SimpleNamespace(id=789)
        self.response = WorkflowResponse()
        self.followup = WorkflowFollowup()
        self.message = WorkflowMessage()


class WorkflowResponse:
    """Interaction response fake."""

    def __init__(self) -> None:
        self.edits: list[dict[str, object]] = []
        self.messages: list[dict[str, object]] = []
        self.deferred: list[dict[str, object]] = []
        self.modal = None

    async def edit_message(self, **kwargs) -> None:
        self.edits.append(kwargs)

    async def send_message(
        self, content: str, *, ephemeral: bool = False, **kwargs
    ) -> None:
        self.messages.append({"content": content, "ephemeral": ephemeral, **kwargs})

    async def defer(self, **kwargs) -> None:
        self.deferred.append(kwargs)

    async def send_modal(self, modal) -> None:
        self.modal = modal


class WorkflowFollowup:
    """Interaction followup fake."""

    def __init__(self) -> None:
        self.messages: list[dict[str, object]] = []

    async def send(self, content=None, **kwargs) -> None:
        self.messages.append({"content": content, **kwargs})


class WorkflowMessage:
    """Discord message fake used by callbacks that edit the original message."""

    def __init__(self) -> None:
        self.edits: list[dict[str, object]] = []

    async def edit(self, **kwargs) -> None:
        self.edits.append(kwargs)


def confirmed_unsplit_view(session_id, *, sessions, container, context):
    """Start write-owner tests at a completed draft; journey tests drive the chooser."""
    from anki_builder_app.deck_content.workflows.unsplit_examples import UnsplitExampleSelection, unsplit_example_targets
    from anki_builder_app.deck_content.workflows.selective_add_models import custom_selective_example_candidate
    from anki_builder_app.interfaces.discord.workflows.selective_add.preview import SelectiveAddPreviewView, SelectivePreviewMode
    session = sessions.get(session_id)
    if session.selection.preview.split_eligibility_code is SplitEligibilityCode.ALTERNATE_FORM_PATCH:
        return SelectiveAddPreviewView(session_id, sessions=sessions, container=container, context=context)
    targets = unsplit_example_targets(session.selection.preview)
    groups = tuple((t.note_key, (custom_selective_example_candidate(t.note_key, "An explicitly chosen sentence."),)) for t in targets)
    draft = UnsplitExampleSelection(targets, groups, chosen=tuple((key, candidates[0]) for key, candidates in groups))
    sessions.update_unsplit(session_id, expected_revision=session.selection_revision, transition=lambda _: draft)
    return SelectiveAddPreviewView(session_id, sessions=sessions, container=container, context=context, mode=SelectivePreviewMode.UNSPLIT)
