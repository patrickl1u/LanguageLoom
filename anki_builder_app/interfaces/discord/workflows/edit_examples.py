"""Discord controls for choosing and editing existing-card examples."""

from __future__ import annotations

from anki_builder_app.deck_content.workflows.editing.learning_examples import cached_edit_source

import discord
from anki_builder_app.concurrency.execution import ProviderExecutor
from anki_builder_app.concurrency.lookup import LookupExecutor

from anki_builder_app.interfaces.discord.container_access import (
    interaction_matches_owner_scope,
)

from anki_builder_app.deck_content.workflows.edit_examples import (
    EditExamplePicker, EXAMPLE_SOURCE_ALL, EXAMPLE_SOURCE_LLM,
)
from anki_builder_app.interfaces.discord.edit_callbacks.examples import (
    EditExampleGateway,
)
from anki_builder_app.interfaces.discord.edit_callbacks.note_query import (
    EditNoteQueryGateway,
)
from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)
from anki_builder_app.interfaces.discord.edit_callbacks.sentence_audio import (
    EditSentenceAudioGateway,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import (
    EditSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.examples import (
    ExamplePickerSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionId,
    EditSessionNotFound,
    ExamplePickerNotCurrentError,
)
from anki_builder_app.interfaces.discord.edit_sessions.sentence_audio import (
    SentenceAudioSessionService,
)
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter, DiscordMessagePayload, edit_discord_payload, send_discord_payload
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.interfaces.discord.edit_callbacks.scope import use_request_service
from .bilingual_examples import BilingualExampleView, BilingualExamples, ExampleChoice, beginner_fallback_guidance
from anki_builder_app.interfaces.discord.workflows import edit_sentence_audio
from anki_builder_app.interfaces.discord.workflows.edit_card_navigation import (
    EditCardViewFactory,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_presentation import (
    template_field_value,
    truncate_discord_option,
)
from anki_builder_app.interfaces.discord.workflows.edit_session import EditSessionBound


class CustomExampleModal(EditSessionBound, discord.ui.Modal):
    """Collect a free-text example and create a sentence-audio preview."""

    sentence_input: discord.ui.TextInput = discord.ui.TextInput(
        label="Example sentence",
        style=discord.TextStyle.paragraph,
        placeholder="Enter an example sentence containing the target term...",
        required=True,
        max_length=300,
    )
    source_input: discord.ui.TextInput = discord.ui.TextInput(
        label="Example source (default: custom)",
        placeholder="custom",
        required=False,
        max_length=60,
    )

    def __init__(
        self,
        session_id: EditSessionId,
        edit_message: discord.Message,
        *,
        sessions: EditSessionService,
        sentence_sessions: SentenceAudioSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
    ) -> None:
        super().__init__(title="Custom Example")
        self._bind_edit_session(session_id, sessions)
        self.edit_message = edit_message
        self.sentence_sessions = sentence_sessions
        self.callback_scope = callback_scope
        self.presenter = presenter
        self.view_factory = view_factory

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True)

        text = self.sentence_input.value.strip()
        source = self.source_input.value.strip() or "custom"
        if not text:
            await interaction.followup.send("Example cannot be empty.", ephemeral=False)
            return
        await edit_sentence_audio.create_sentence_audio_preview(
            interaction,
            session_id=self.session_id,
            sentence_text=text,
            source_label=source,
            example_source=source,
            example_flag="",
            edit_message=self.edit_message,
            sessions=self.sessions,
            sentence_sessions=self.sentence_sessions,
            callback_scope=self.callback_scope,
            presenter=self.presenter,
            view_factory=self.view_factory,
        )


class EditCurrentExampleModal(EditSessionBound, discord.ui.Modal):
    """Edit the current example while retaining its source metadata."""

    def __init__(
        self,
        session_id: EditSessionId,
        edit_message: discord.Message,
        *,
        sessions: EditSessionService,
        sentence_sessions: SentenceAudioSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
    ) -> None:
        super().__init__(title="Edit Current Example")
        self._bind_edit_session(session_id, sessions)
        self.edit_message = edit_message
        self.sentence_sessions = sentence_sessions
        self.callback_scope = callback_scope
        self.query = EditNoteQueryGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self.sentence_audio = EditSentenceAudioGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self.presenter = presenter
        self.view_factory = view_factory
        template = self.query.card_template_for_state(self.state)
        current_example = self.sentence_audio.strip_html_for_tts(
            template_field_value(template, self.state.fields, template.example_field)
        )
        self.sentence_input = discord.ui.TextInput(
            label="Example sentence",
            style=discord.TextStyle.paragraph,
            default=current_example[:800],
            placeholder="Edit the current example sentence...",
            required=True,
            max_length=800,
        )
        self.add_item(self.sentence_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True)

        text = self.sentence_input.value.strip()
        if not text:
            await interaction.followup.send("Example cannot be empty.", ephemeral=False)
            return

        template = self.query.card_template_for_state(self.state)
        source = (
            template_field_value(
                template,
                self.state.fields,
                template.example_source_field,
            )
            or "custom"
        )
        example_flag = template_field_value(
            template,
            self.state.fields,
            template.example_flag_field,
        )
        await edit_sentence_audio.create_sentence_audio_preview(
            interaction,
            session_id=self.session_id,
            sentence_text=text,
            source_label=source,
            example_source=source,
            example_flag=example_flag,
            edit_message=self.edit_message,
            sessions=self.sessions,
            sentence_sessions=self.sentence_sessions,
            callback_scope=self.callback_scope,
            presenter=self.presenter,
            view_factory=self.view_factory,
        )


class _ExamplePickerBound(EditSessionBound):
    """Resolve one revision-checked immutable example picker."""

    def _bind_example_picker(
        self,
        session_id: EditSessionId,
        picker_revision: int,
        sessions: EditSessionService,
        picker_sessions: ExamplePickerSessionService,
    ) -> None:
        self._bind_edit_session(session_id, sessions)
        self._picker_revision = picker_revision
        self._picker_sessions = picker_sessions

    @property
    def picker_revision(self) -> int:
        return self._picker_revision

    @property
    def picker(self) -> EditExamplePicker:
        return self._picker_sessions.get(
            self.session_id,
            self.picker_revision,
        ).picker


class _ExamplePickerViewBound(_ExamplePickerBound):
    async def on_timeout(self) -> None:
        try:
            self._picker_sessions.clear_if_current(
                self.session_id,
                self.picker_revision,
            )
        except EditSessionNotFound:
            return


class ExampleSourceSelectMenu(_ExamplePickerBound, discord.ui.Select):
    def __init__(
        self,
        session_id: EditSessionId,
        picker_revision: int,
        edit_message: discord.Message,
        *,
        sessions: EditSessionService,
        picker_sessions: ExamplePickerSessionService,
        sentence_sessions: SentenceAudioSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
    ) -> None:
        self._bind_example_picker(
            session_id,
            picker_revision,
            sessions,
            picker_sessions,
        )
        self._loading = False
        self._edit_message = edit_message
        self._picker_sessions = picker_sessions
        self._sentence_sessions = sentence_sessions
        self._callback_scope = callback_scope
        self._examples = EditExampleGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self._presenter = presenter
        self._view_factory = view_factory
        options = [
            discord.SelectOption(
                label=truncate_discord_option(option.label, display=callback_scope.display()),
                value=option.source_id,
            )
            for option in self._examples.source_options()
        ]
        for option in options:
            option.default = option.value == self.picker.selected_source
        super().__init__(
            placeholder="Filter examples by source...",
            options=options,
            min_values=1,
            max_values=1,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.select_source(interaction, self.values[0])

    async def select_source(self, interaction: discord.Interaction, source_filter: str) -> None:
        if not interaction_matches_owner_scope(
            interaction,
            user_id=self.user_id,
            guild_id=self._callback_scope.context.guild_id,
        ):
            await interaction.response.send_message("Not your session.", ephemeral=True)
            return
        if self._loading:
            await interaction.response.send_message("Examples are already loading. Please wait.", ephemeral=True)
            return
        try:
            picker = self.picker
        except ExamplePickerNotCurrentError:
            await interaction.response.send_message(
                "This example picker is no longer current.",
                ephemeral=True,
            )
            return
        source_label = self._examples.source_label(source_filter)
        cached_candidates = cached_edit_source(picker, source_filter)
        if isinstance(self.view, BilingualExampleView) and self.view.bilingual is not None:
            await self.view.bilingual.quiesce()
        if cached_candidates is not None:
            loaded = self._examples.load_picker_source(
                self.state,
                picker,
                source_filter,
            )
            try:
                _, current = self._picker_sessions.replace(
                    self.session_id,
                    self.picker_revision,
                    loaded.picker,
                )
            except ExamplePickerNotCurrentError:
                await interaction.response.send_message(
                    "This example picker is no longer current.",
                    ephemeral=True,
                )
                return
            await edit_discord_payload(
                interaction.response.edit_message,
                DiscordMessagePayload(
                    content=_example_picker_source_content(
                        len(current.picker.candidates),
                        source_label,
                        cache_hit=loaded.cache_hit,
                    )
                ),
                view=_example_picker_view(
                    self.session_id,
                    current.revision,
                    self._edit_message,
                    current.picker,
                    sessions=self.sessions,
                    picker_sessions=self._picker_sessions,
                    sentence_sessions=self._sentence_sessions,
                    callback_scope=self._callback_scope,
                    presenter=self._presenter,
                    view_factory=self._view_factory,
                ),
                replace_embeds=True,
            )
            return

        # Reserve the revision before yielding; old controls cannot admit work.
        try:
            _, reserved = self._picker_sessions.replace(self.session_id, self.picker_revision, picker)
        except (EditSessionNotFound, ExamplePickerNotCurrentError):
            await interaction.response.send_message(
                "This example picker is no longer current. Use the current controls.", ephemeral=True
            )
            return
        self._loading = True
        try:
            await interaction.response.edit_message(
                content="Generating examples…" if source_filter == EXAMPLE_SOURCE_LLM else f"Loading examples from {source_label}…",
                view=ExampleLoadingView(source_label),
                embeds=[],
            )
            lane = (
                ProviderExecutor
                if source_filter
                in {
                    EXAMPLE_SOURCE_ALL,
                    EXAMPLE_SOURCE_LLM,
                }
                else LookupExecutor
            )
            loaded = await self._callback_scope.container.get(lane).run(
                self.user_id,
                self._examples.load_picker_source,
                self.state,
                picker,
                source_filter,
            )
        except Exception:
            await self._restore_picker_after_lookup_failure(interaction, picker, reserved.revision)
            return
        finally:
            self._loading = False
        try:
            _, current = self._picker_sessions.replace(
                self.session_id,
                reserved.revision,
                loaded.picker,
            )
        except ExamplePickerNotCurrentError:
            await interaction.followup.send(
                "This example picker is no longer current. Use the current controls.",
                ephemeral=True,
            )
            return
        await edit_discord_payload(
            interaction.message.edit,
            DiscordMessagePayload(
                content=_example_picker_source_content(
                    len(current.picker.candidates),
                    source_label,
                    cache_hit=loaded.cache_hit,
                )
            ),
            view=_example_picker_view(
                self.session_id,
                current.revision,
                self._edit_message,
                current.picker,
                sessions=self.sessions,
                picker_sessions=self._picker_sessions,
                sentence_sessions=self._sentence_sessions,
                callback_scope=self._callback_scope,
                presenter=self._presenter,
                view_factory=self._view_factory,
            ),
            replace_embeds=True,
        )

    async def _restore_picker_after_lookup_failure(
        self,
        interaction: discord.Interaction,
        picker: EditExamplePicker,
        revision: int,
    ) -> None:
        try:
            self._picker_sessions.get(
                self.session_id,
                revision,
            )
        except ExamplePickerNotCurrentError:
            await interaction.followup.send(
                "This example picker is no longer current. Use the current controls.",
                ephemeral=True,
            )
            return
        await edit_discord_payload(
            interaction.message.edit,
            DiscordMessagePayload(content="Examples could not be loaded. Choose a source to try again."),
            view=_example_picker_view(
                self.session_id,
                revision,
                self._edit_message,
                picker,
                sessions=self.sessions,
                picker_sessions=self._picker_sessions,
                sentence_sessions=self._sentence_sessions,
                callback_scope=self._callback_scope,
                presenter=self._presenter,
                view_factory=self._view_factory,
            ),
            replace_embeds=True,
        )


class ExampleGenerationButton(discord.ui.Button):
    def __init__(self, menu: ExampleSourceSelectMenu, *, corpus: bool = False) -> None:
        self.menu = menu
        self.source_filter = EXAMPLE_SOURCE_ALL if corpus else EXAMPLE_SOURCE_LLM
        label = ("Back to corpus examples" if corpus else
                 "Show AI examples" if menu.picker.cached_candidates(EXAMPLE_SOURCE_LLM) else "Generate AI examples")
        super().__init__(label=label, style=discord.ButtonStyle.secondary, row=3)

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.menu.select_source(interaction, self.source_filter)


def add_chinese_generation_controls(view: discord.ui.View, scope: DiscordEditCallbackScope) -> None:
    profile = use_request_service(scope.container, scope.context, StudyProfile, lambda profile: profile)
    if profile.language_pack_id != "chinese":
        return
    menu = next(child for child in view.children if isinstance(child, ExampleSourceSelectMenu))
    view.add_item(ExampleGenerationButton(menu))
    if menu.picker.selected_source == EXAMPLE_SOURCE_LLM:
        view.add_item(ExampleGenerationButton(menu, corpus=True))


class ExampleLoadingView(discord.ui.View):
    def __init__(self, source_label: str) -> None:
        super().__init__(timeout=30)
        self.add_item(ExampleLoadingSelect(source_label))


class ExampleLoadingSelect(discord.ui.Select):
    def __init__(self, source_label: str) -> None:
        loading_label = truncate_discord_option(f"Loading {source_label}")
        super().__init__(
            placeholder=truncate_discord_option(
                f"Loading {source_label}...",
                limit=150,
            ),
            options=[
                discord.SelectOption(
                    label=loading_label,
                    value="loading",
                    description="Fetching and filtering examples.",
                )
            ],
            disabled=True,
            row=0,
        )


class ExampleSourceOnlyView(_ExamplePickerViewBound, discord.ui.View):
    def __init__(
        self,
        session_id: EditSessionId,
        picker_revision: int,
        edit_message: discord.Message,
        *,
        sessions: EditSessionService,
        picker_sessions: ExamplePickerSessionService,
        sentence_sessions: SentenceAudioSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
    ) -> None:
        super().__init__(timeout=300)
        self._bind_example_picker(
            session_id,
            picker_revision,
            sessions,
            picker_sessions,
        )
        self.add_item(
            ExampleSourceSelectMenu(
                session_id,
                picker_revision,
                edit_message,
                sessions=sessions,
                picker_sessions=picker_sessions,
                sentence_sessions=sentence_sessions,
                callback_scope=callback_scope,
                presenter=presenter,
                view_factory=view_factory,
            )
        )

        add_chinese_generation_controls(self, callback_scope)


class ExampleSelectMenu(_ExamplePickerBound, discord.ui.Select):
    def __init__(
        self,
        session_id: EditSessionId,
        picker_revision: int,
        edit_message: discord.Message,
        *,
        sessions: EditSessionService,
        picker_sessions: ExamplePickerSessionService,
        sentence_sessions: SentenceAudioSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
    ) -> None:
        self._bind_example_picker(
            session_id,
            picker_revision,
            sessions,
            picker_sessions,
        )
        self._edit_message = edit_message
        self._picker_sessions = picker_sessions
        self._sentence_sessions = sentence_sessions
        self._callback_scope = callback_scope
        self._examples = EditExampleGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self._presenter = presenter
        self._view_factory = view_factory

        options = []
        display = callback_scope.display()
        for index, candidate in enumerate(self.picker.candidates):
            source = candidate.source or "unknown"
            options.append(
                discord.SelectOption(
                    label=truncate_discord_option(candidate.text, display=display),
                    value=str(index),
                    description=truncate_discord_option(f"Source: {source}", display=display),
                )
            )
        super().__init__(
            placeholder=truncate_discord_option(
                "Choose an example sentence "
                f"({self._examples.source_label(self.picker.selected_source)})...",
                limit=150,
                display=display,
            ),
            options=options,
            min_values=1,
            max_values=1,
            row=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if not interaction_matches_owner_scope(
            interaction,
            user_id=self.user_id,
            guild_id=self._callback_scope.context.guild_id,
        ):
            await interaction.response.send_message(
                "Not your session.", ephemeral=False
            )
            return
        try:
            picker = self.picker
            candidate = picker.candidate_at(int(self.values[0]))
        except (ExamplePickerNotCurrentError, ValueError):
            await interaction.response.send_message(
                "This example picker is no longer current.",
                ephemeral=False,
            )
            return
        await interaction.response.defer(thinking=True, ephemeral=False)

        await edit_sentence_audio.create_candidate_sentence_audio_preview(
            interaction,
            session_id=self.session_id,
            candidate=candidate,
            edit_message=self._edit_message,
            sessions=self.sessions,
            sentence_sessions=self._sentence_sessions,
            callback_scope=self._callback_scope,
            presenter=self._presenter,
            view_factory=self._view_factory,
            ephemeral=False,
        )


class ExampleSelectView(BilingualExampleView, _ExamplePickerViewBound, discord.ui.View):
    def __init__(
        self,
        session_id: EditSessionId,
        picker_revision: int,
        edit_message: discord.Message,
        *,
        sessions: EditSessionService,
        picker_sessions: ExamplePickerSessionService,
        sentence_sessions: SentenceAudioSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
    ) -> None:
        super().__init__(timeout=300)
        self._bind_example_picker(
            session_id,
            picker_revision,
            sessions,
            picker_sessions,
        )
        self.add_item(
            ExampleSourceSelectMenu(
                session_id,
                picker_revision,
                edit_message,
                sessions=sessions,
                picker_sessions=picker_sessions,
                sentence_sessions=sentence_sessions,
                callback_scope=callback_scope,
                presenter=presenter,
                view_factory=view_factory,
            )
        )
        self.add_item(
            ExampleSelectMenu(
                session_id,
                picker_revision,
                edit_message,
                sessions=sessions,
                picker_sessions=picker_sessions,
                sentence_sessions=sentence_sessions,
                callback_scope=callback_scope,
                presenter=presenter,
                view_factory=view_factory,
            )
        )

        add_chinese_generation_controls(self, callback_scope)

        self._callback_scope = callback_scope
        self._edit_message = edit_message
        self._sentence_sessions = sentence_sessions
        self._presenter = presenter
        self._view_factory = view_factory
        profile = use_request_service(
            callback_scope.container,
            callback_scope.context,
            StudyProfile,
            lambda profile: profile,
        )
        if profile.language_pack_id == "chinese":
            for child in tuple(self.children):
                if isinstance(child, ExampleSelectMenu):
                    self.remove_item(child)
            session = sessions.get(session_id)
            self.bilingual = BilingualExamples(
                guidance=beginner_fallback_guidance(
                    tuple(ExampleChoice(str(i), c.text, c.translation, c.source) for i, c in enumerate(self.picker.candidates)),
                    beginner=profile.example_difficulty == "beginner" and self.picker.selected_source != EXAMPLE_SOURCE_LLM),
                level_label=f"Chinese · {profile.example_difficulty.title()}",
                generated_choices=self.picker.selected_source == EXAMPLE_SOURCE_LLM,
                automatic_english=profile.example_difficulty == "beginner",
                view=self,
                choices=tuple(
                    ExampleChoice(str(i), c.text, c.translation, c.source)
                    for i, c in enumerate(self.picker.candidates)
                ),
                cache=session.example_translations,
                container=callback_scope.container,
                user_id=session.user_id,
                display=callback_scope.display,
                current=self.bilingual_current,
                confirm=self.confirm_bilingual,
                menu_row=1,
                controls_row=2,
            )

    def bilingual_current(self) -> bool:
        return (
            self._picker_sessions.get(self.session_id, self.picker_revision) is not None
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        try:
            session = self.sessions.get(self.session_id)
            if not interaction_matches_owner_scope(
                interaction, user_id=session.user_id, guild_id=session.guild_id
            ):
                await interaction.response.send_message(
                    "Not your session.", ephemeral=True
                )
                return False
            if any(isinstance(item, ExampleSourceSelectMenu) and item._loading for item in self.children):
                await interaction.response.send_message("Examples are already loading. Please wait.", ephemeral=True)
                return False
            self._picker_sessions.get(self.session_id, self.picker_revision)
        except (EditSessionNotFound, ExamplePickerNotCurrentError):
            await interaction.response.send_message(
                "This example picker is no longer current.", ephemeral=True
            )
            return False
        if self.bilingual is not None:
            await self.bilingual.quiesce()
            if (
                self.bilingual.cache.generation != self.bilingual.generation
                or not self.bilingual_current()
            ):
                await interaction.response.send_message(
                    "This example picker is no longer current.", ephemeral=True
                )
                return False
        return True

    async def confirm_bilingual(
        self, interaction: discord.Interaction, value: str
    ) -> None:
        picker = self.picker
        candidate = picker.candidate_at(int(value))
        # Reserve a new revision before audio work. Old buttons cannot launch a
        # second preview; the restored chooser permits retry after provider failure.
        _, reserved = self._picker_sessions.replace(
            self.session_id,
            self.picker_revision,
            picker,
        )
        await interaction.response.defer(thinking=True)
        try:
            await edit_sentence_audio.create_candidate_sentence_audio_preview(
                interaction,
                session_id=self.session_id,
                candidate=candidate,
                edit_message=self._edit_message,
                sessions=self.sessions,
                sentence_sessions=self._sentence_sessions,
                callback_scope=self._callback_scope,
                presenter=self._presenter,
                view_factory=self._view_factory,
                ephemeral=False,
            )
        finally:
            try:
                self._picker_sessions.get(self.session_id, reserved.revision)
            except (EditSessionNotFound, ExamplePickerNotCurrentError):
                pass
            else:
                view = _example_picker_view(
                    self.session_id,
                    reserved.revision,
                    self._edit_message,
                    picker,
                    sessions=self.sessions,
                    picker_sessions=self._picker_sessions,
                    sentence_sessions=self._sentence_sessions,
                    callback_scope=self._callback_scope,
                    presenter=self._presenter,
                    view_factory=self._view_factory,
                )
                await edit_discord_payload(
                    interaction.message.edit,
                    DiscordMessagePayload(),
                    view=view,
                    replace_embeds=True,
                )


def _example_picker_source_content(
    candidate_count: int,
    source_label: str,
    *,
    cache_hit: bool,
) -> str:
    if not candidate_count:
        return f"No examples found for {source_label}. Choose another source:"
    cached = " cached" if cache_hit else ""
    return f"Found {candidate_count}{cached} example(s) from {source_label}:"


def _example_picker_view(
    session_id: EditSessionId,
    picker_revision: int,
    edit_message: discord.Message,
    picker: EditExamplePicker,
    *,
    sessions: EditSessionService,
    picker_sessions: ExamplePickerSessionService,
    sentence_sessions: SentenceAudioSessionService,
    callback_scope: DiscordEditCallbackScope,
    presenter: DiscordMessagePresenter,
    view_factory: EditCardViewFactory,
) -> discord.ui.View:
    if picker.candidates:
        return ExampleSelectView(
            session_id,
            picker_revision,
            edit_message,
            sessions=sessions,
            picker_sessions=picker_sessions,
            sentence_sessions=sentence_sessions,
            callback_scope=callback_scope,
            presenter=presenter,
            view_factory=view_factory,
        )
    return ExampleSourceOnlyView(
        session_id,
        picker_revision,
        edit_message,
        sessions=sessions,
        picker_sessions=picker_sessions,
        sentence_sessions=sentence_sessions,
        callback_scope=callback_scope,
        presenter=presenter,
        view_factory=view_factory,
    )


async def send_example_picker(
    interaction: discord.Interaction,
    *,
    session_id: EditSessionId,
    edit_message: discord.Message,
    sessions: EditSessionService,
    picker_sessions: ExamplePickerSessionService,
    sentence_sessions: SentenceAudioSessionService,
    callback_scope: DiscordEditCallbackScope,
    presenter: DiscordMessagePresenter,
    view_factory: EditCardViewFactory,
) -> discord.ui.View:
    """Create, revision, and deliver the configured example picker."""

    state = sessions.get(session_id).state
    examples = EditExampleGateway(
        callback_scope.container,
        callback_scope.context,
    )
    picker = await callback_scope.container.get(ProviderExecutor).run(
        callback_scope.context.user_id, examples.create_picker, state,
    )
    _, current = picker_sessions.set(session_id, picker)
    picker_view = _example_picker_view(
        session_id,
        current.revision,
        edit_message,
        current.picker,
        sessions=sessions,
        picker_sessions=picker_sessions,
        sentence_sessions=sentence_sessions,
        callback_scope=callback_scope,
        presenter=presenter,
        view_factory=view_factory,
    )
    content = (
        f"Found {len(current.picker.candidates)} example(s) \u2014 pick one:"
        if current.picker.candidates
        else "No examples found in corpus or Tatoeba."
    )
    try:
        await send_discord_payload(
            interaction.followup.send, DiscordMessagePayload(content=content),
            view=picker_view, ephemeral=False,
        )
    except Exception:
        picker_sessions.clear_if_current(session_id, current.revision)
        picker_view.stop()
        raise
    return picker_view
