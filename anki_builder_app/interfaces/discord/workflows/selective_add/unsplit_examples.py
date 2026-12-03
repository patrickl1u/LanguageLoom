"""Owner-bound whole-card sentence choices, followed by explicit save review."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import discord

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.concurrency.execution import ProviderExecutor
from anki_builder_app.deck_content.workflows.selective_add_models import (
    custom_selective_example_candidate,
    SelectiveExampleCandidate,
)
from anki_builder_app.deck_content.workflows.unsplit_examples import (
    UnsplitExampleSelection,
)
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionId,
    EditSessionNotFound,
    SelectiveAddSelectionNotCurrentError,
)
from anki_builder_app.interfaces.discord.edit_sessions.selective_add import (
    SelectiveAddSessionService,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordEmbedSpec,
    DiscordMessagePayload,
    edit_discord_payload,
)
from anki_builder_app.interfaces.discord.presentation.chinese import display_for_request
from anki_builder_app.interfaces.discord.workflows.card_controls import CardButtonStyle

from ..action_feedback import show_working
from ..bilingual_examples import BilingualExamples, BilingualExampleView, ExampleChoice, beginner_fallback_guidance
from .requests import generate_unsplit_examples_for_request
from .session import SelectiveSessionBound, check_session_owner
from .view_ports import SelectivePreviewView


class UnsplitExampleSelectionView(
    BilingualExampleView, SelectiveSessionBound, discord.ui.View
):
    def __init__(
        self,
        session_id: EditSessionId,
        *,
        sessions: SelectiveAddSessionService,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
        review_factory: Callable[[], SelectivePreviewView],
        back_factory: Callable[[], SelectivePreviewView],
    ) -> None:
        super().__init__(timeout=600)
        self._bind_selective_session(session_id, sessions)
        self.container, self.context = container, context
        self.review_factory, self.back_factory = review_factory, back_factory
        session = sessions.get(session_id)
        self.revision = session.selection_revision
        draft = self.draft
        self.previous_card.disabled = draft.index == 0
        self.next_card.disabled = draft.index + 1 == len(draft.targets)
        self.review.disabled = not draft.complete
        self.generate.disabled = self.preview.language_pack_id != "chinese" and bool(draft.examples)
        if self.preview.language_pack_id == "chinese":
            self.generate.label = "Generate AI examples"
        generation = session.example_generation
        key = "whole:" + draft.current.note_key
        choices = generation.visible(key, draft.examples) if self.preview.language_pack_id == "chinese" else draft.examples
        confirmed = dict(draft.chosen).get(draft.current.note_key)
        self.bilingual = BilingualExamples(
            empty_message=("No suitable examples found. Generate examples or write your own."
                           if self.preview.example_difficulty == "beginner"
                           and self.preview.language_pack_id == "chinese"
                           else "Choose another source or add a custom example."),
            alternate_label=generation.alternate_label(key, draft.examples) if self.preview.language_pack_id == "chinese" else "",
            switch_source=self.switch_example_source,
            generated_choices=generation.alternate_label(key, draft.examples) == "Back to corpus examples",
            guidance=beginner_fallback_guidance(
                tuple(ExampleChoice(e.option_id, e.text, e.translation, e.source_label) for e in choices),
                beginner=self.preview.language_pack_id == "chinese" and self.preview.example_difficulty == "beginner"
                and generation.alternate_label(key, draft.examples) != "Back to corpus examples"),
            level_label=f"{self.preview.language_pack_id.title()} · {self.preview.example_difficulty.title()}",
            view=self,
            choices=tuple(
                ExampleChoice(e.option_id, e.text, e.translation, e.source_label)
                for e in choices
            ),
            cache=session.example_translations,
            container=container,
            user_id=session.user_id,
            display=lambda: display_for_request(container, context),
            current=self.current,
            confirm=self.confirm,
            confirmed=confirmed.option_id if confirmed else "",
            save_button=self.review,
            menu_row=0,
            controls_row=2,
            automatic_english=self.preview.language_pack_id == "chinese"
            and self.preview.example_difficulty == "beginner",
            english_available=self.preview.language_pack_id == "chinese",
        )

    @property
    def draft(self) -> UnsplitExampleSelection:
        draft = self.sessions.get(self.session_id).unsplit_examples
        if draft is None or not draft.matches(self.preview):
            raise SelectiveAddSelectionNotCurrentError(
                "This example chooser is no longer current."
            )
        return draft

    def current(self) -> bool:
        session = self.sessions.get(self.session_id)
        return (
            session.selection_revision == self.revision
            and not session.saving
            and not session.refreshing
            and session.auto_split_review is None
            and session.unsplit_examples is not None
            and session.unsplit_examples.matches(session.selection.preview)
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        try:
            session = self.sessions.get(self.session_id)
            if not await check_session_owner(
                interaction, session.user_id, session.guild_id
            ):
                return False
            if session.refreshing:
                await interaction.response.send_message(
                    "Examples are loading. Please wait.", ephemeral=True
                )
                return False
            if not self.current():
                raise SelectiveAddSelectionNotCurrentError("stale")
            if self.bilingual is not None:
                await self.bilingual.quiesce()
            if not self.current():
                raise SelectiveAddSelectionNotCurrentError("stale")
            return True
        except (EditSessionNotFound, SelectiveAddSelectionNotCurrentError):
            await interaction.response.send_message(
                "This example chooser is no longer current. Use the current controls.",
                ephemeral=True,
            )
            return False

    def current_payload(self) -> DiscordMessagePayload:
        draft = self.draft
        return self.presentation_payload(
            DiscordMessagePayload(
                content="Choose a sentence for this card. Its meanings stay together.",
                embeds=(
                    DiscordEmbedSpec(
                        title=f"Choose example · Card {draft.index + 1}/{len(draft.targets)} · {display_for_request(self.container, self.context).text(self.preview.primary or self.preview.term)}",
                        description=f"{self.preview.language_pack_id.title()} · {self.preview.example_difficulty.title()}\n"
                        + "\n".join(draft.current.definitions),
                    ),
                ),
            )
        )

    def update(
        self, transition: Callable[[UnsplitExampleSelection], UnsplitExampleSelection]
    ) -> None:
        draft = self.draft
        self.sessions.update_unsplit(
            self.session_id,
            expected_revision=self.revision,
            transition=lambda _: transition(draft),
        )

    async def redraw(self, interaction: discord.Interaction) -> None:
        view = UnsplitExampleSelectionView(
            self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=self.context,
            review_factory=self.review_factory,
            back_factory=self.back_factory,
        )
        await edit_discord_payload(
            interaction.response.edit_message, view.current_payload(), view=view
        )
        self.stop()

    async def switch_example_source(self, interaction: discord.Interaction) -> None:
        key = "whole:" + self.draft.current.note_key
        self.update(lambda draft: draft)
        self.sessions.get(self.session_id).example_generation.switch(key)
        await self.redraw(interaction)

    def generated_draft(
        self, draft: UnsplitExampleSelection, examples: tuple[SelectiveExampleCandidate, ...]
    ) -> UnsplitExampleSelection:
        if self.preview.language_pack_id != "chinese":
            return draft.with_candidates(examples)
        confirmed = dict(draft.chosen).get(draft.current.note_key)
        pool = self.sessions.get(self.session_id).example_generation.publish(
            "whole:" + draft.current.note_key, draft.examples, examples, confirmed)
        updated = draft.with_candidates(pool)
        return updated.choose(confirmed.option_id) if confirmed is not None else updated

    async def confirm(self, interaction: discord.Interaction, value: str) -> None:
        if not await self.interaction_check(interaction):
            return
        self.update(lambda draft: draft.choose(value))
        await self.redraw(interaction)

    @discord.ui.button(label="Previous card", style=CardButtonStyle.SECONDARY, row=1)
    async def previous_card(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if await self.interaction_check(interaction):
            self.update(lambda draft: replace(draft, index=max(0, draft.index - 1)))
            await self.redraw(interaction)

    @discord.ui.button(label="Next card", style=CardButtonStyle.SECONDARY, row=1)
    async def next_card(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if await self.interaction_check(interaction):
            self.update(
                lambda draft: replace(
                    draft, index=min(len(draft.targets) - 1, draft.index + 1)
                )
            )
            await self.redraw(interaction)

    @discord.ui.button(label="Review card", style=CardButtonStyle.FORWARD, row=3)
    async def review(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.interaction_check(interaction):
            return
        if not self.draft.complete or (
            self.bilingual is not None and self.bilingual.preview is not None
        ):
            await interaction.response.send_message(
                "Confirm an example for every card before reviewing.", ephemeral=True
            )
            return
        self.update(lambda draft: draft)
        view = self.review_factory()
        await edit_discord_payload(
            interaction.response.edit_message, view.current_payload(), view=view
        )
        self.stop()

    @discord.ui.button(label="Write a sentence", style=CardButtonStyle.SECONDARY, row=3)
    async def custom(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if await self.interaction_check(interaction):
            await interaction.response.send_modal(UnsplitSentenceModal(self))

    @discord.ui.button(
        label="Generate examples", style=CardButtonStyle.SECONDARY, row=3
    )
    async def generate(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.interaction_check(interaction):
            return
        if self.preview.language_pack_id != "chinese" and self.draft.examples:
            await interaction.response.send_message(
                "Choose an available sentence or write your own.", ephemeral=True
            )
            return
        session = self.sessions.get(self.session_id)
        selection, revision = self.sessions.begin_selection_refresh(
            self.session_id,
            expected_selection_revision=self.revision,
            expected_review_revision=session.auto_split_review_revision,
        )
        target = self.draft.current
        pronunciation = selection.bundle_pronunciation_map.get(
            target.bundle_index, self.preview.seed_pronunciation
        )
        examples: tuple[SelectiveExampleCandidate, ...] = ()
        failed = False
        try:
            await show_working(interaction, "Generating examples…")
            examples = await self.container.get(ProviderExecutor).run(
                self.user_id,
                generate_unsplit_examples_for_request,
                self.container,
                self.context,
                selection.preview,
                target,
                pronunciation,
            )
            self.sessions.finish_selection_refresh(
                self.session_id, claimed_revision=revision, transition=lambda s: s
            )
            current = self.sessions.get(self.session_id)
            self.sessions.update_unsplit(
                self.session_id,
                expected_revision=current.selection_revision,
                transition=lambda _: self.generated_draft(self.draft, examples) if examples else self.draft,
            )
        except (EditSessionNotFound, SelectiveAddSelectionNotCurrentError):
            await interaction.followup.send(
                "This example chooser is no longer current. Use the current controls.",
                ephemeral=True,
            )
            return
        except Exception:
            failed = True
            try:
                current = self.sessions.get(self.session_id)
                if current.refreshing:
                    self.sessions.cancel_selection_refresh(
                        self.session_id, claimed_revision=revision
                    )
            except (EditSessionNotFound, SelectiveAddSelectionNotCurrentError):
                await interaction.followup.send(
                    "This example chooser is no longer current. Use the current controls.",
                    ephemeral=True,
                )
                return
            await interaction.followup.send(
                "Examples could not be generated. Try again or write a sentence.",
                ephemeral=True,
            )
        finally:
            try:
                self.sessions.cancel_selection_refresh(
                    self.session_id, claimed_revision=revision
                )
            except (EditSessionNotFound, SelectiveAddSelectionNotCurrentError):
                pass
        view = UnsplitExampleSelectionView(
            self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=self.context,
            review_factory=self.review_factory,
            back_factory=self.back_factory,
        )
        payload = view.current_payload()
        if not examples and not failed and view.draft.examples:
            await interaction.followup.send("No new examples were generated. Your corpus choices are still available.", ephemeral=True)
        if not view.draft.examples:
            payload = replace(payload, content="No examples were generated. Try again or write a sentence.")
        await edit_discord_payload(interaction.message.edit, payload, view=view)
        self.stop()

    @discord.ui.button(
        label="Back to card choices", style=CardButtonStyle.SECONDARY, row=3
    )
    async def back(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if await self.interaction_check(interaction):
            if (self.preview.language_pack_id == "chinese"
                and self.preview.example_difficulty == "beginner"):
                self.update(lambda draft: draft)
            else:
                self.sessions.update(
                    self.session_id,
                    lambda selection: selection.with_restructured_preview(
                        selection.preview
                    ),
                )
            view = self.back_factory()
            await edit_discord_payload(
                interaction.response.edit_message, view.current_payload(), view=view
            )
            self.stop()

    @discord.ui.button(label="Cancel", style=CardButtonStyle.DANGER, row=3)
    async def cancel(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if await self.interaction_check(interaction):
            self.sessions.discard(self.session_id)
            await interaction.response.edit_message(
                content="Canceled.", embeds=[], view=None
            )
            self.stop()


class UnsplitSentenceModal(discord.ui.Modal):
    sentence = discord.ui.TextInput(
        label="Example sentence", style=discord.TextStyle.paragraph, max_length=300
    )

    def __init__(self, view: UnsplitExampleSelectionView) -> None:
        super().__init__(title="Write a sentence")
        self.view = view

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await self.view.interaction_check(interaction):
            return
        text = self.sentence.value.strip()
        if not text:
            await interaction.response.send_message(
                "Enter an example sentence.", ephemeral=True
            )
            return
        candidate = custom_selective_example_candidate(
            f"whole:{self.view.draft.current.bundle_index}", text
        )
        self.view.update(
            lambda draft: draft.with_candidates(
                (
                    candidate,
                    *tuple(
                        c for c in draft.examples if c.option_id != candidate.option_id
                    ),
                )
            )
        )
        await self.view.redraw(interaction)
