"""Tests for existing-card image upload controls."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import discord

from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.editing.note_mutation import (
    EditNoteMutationService,
)
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.mutation_results import (
    EditMutationResult,
    MutationCommitState,
    MutationResult,
    PostWriteSyncOutcome,
    PostWriteSyncState,
    PreWriteSyncOutcome,
    PreWriteSyncState,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.interfaces.discord.workflows import edit_cards
from anki_builder_app.interfaces.discord.workflows.edit_image import (
    IMAGE_UPLOAD_TIMEOUT_SECONDS,
    ImageUploadTargetButton,
    ImageUploadTargetView,
    _image_label,
    _is_supported_image_attachment,
    _safe_media_stem,
    _uploaded_image_filename,
)
from tests.helpers.discord_callbacks import callback_scope
from tests.helpers.edit_sessions import build_edit_session_services


class _Runtime:
    def __init__(self) -> None:
        self.template = ChineseVocabTemplate()
        self.error: Exception | None = None
        self.calls: list[dict[str, object]] = []
        self.sync_state = PostWriteSyncState.SYNCHRONIZED

    def card_template_for_state(self, state: NoteEditState):
        return self.template

    def format_edit_card(self, state: NoteEditState) -> str:
        return f"rendered:{state.note_id}:{state.fields.get('Traditional', '')}"

    def update_image_field(
        self,
        state: NoteEditState,
        field_name: str,
        filename: str,
        image_data: bytes,
        *,
        mutation_identity,
    ) -> EditMutationResult:
        if self.error is not None:
            raise self.error
        self.calls.append(
            {
                "note_id": state.note_id,
                "field_name": field_name,
                "filename": filename,
                "image_data": image_data,
            }
        )
        field_html = f'<img src="{filename}">'
        state.fields[field_name] = field_html
        state.revision = "updated-revision"
        return _edit_result(
            {field_name: field_html},
            mutation_identity,
            self.sync_state,
        )


class _Attachment:
    def __init__(
        self,
        filename: str,
        *,
        content_type: str | None = "image/png",
        data: bytes = b"image",
        error: Exception | None = None,
    ) -> None:
        self.filename = filename
        self.content_type = content_type
        self.data = data
        self.error = error

    async def read(self) -> bytes:
        if self.error is not None:
            raise self.error
        return self.data


class _Message:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.edits: list[dict[str, object]] = []

    async def edit(self, **kwargs) -> None:
        if self.error is not None:
            raise self.error
        self.edits.append(kwargs)


class _Response:
    def __init__(self) -> None:
        self.messages: list[dict[str, object]] = []
        self.edits: list[dict[str, object]] = []

    async def edit_message(self, **kwargs) -> None:
        self.edits.append(kwargs)

    async def send_message(self, content: str, **kwargs) -> None:
        self.messages.append({"content": content, **kwargs})


class _Followup:
    def __init__(self) -> None:
        self.messages: list[dict[str, object]] = []

    async def send(self, content: str, **kwargs) -> None:
        self.messages.append({"content": content, **kwargs})


class _Client:
    def __init__(
        self,
        messages: list[object] | None = None,
        *,
        error: Exception | None = None,
        after_match=None,
    ) -> None:
        self.messages = list(messages or [])
        self.error = error
        self.after_match = after_match
        self.calls: list[dict[str, object]] = []
        self.check_results: list[bool] = []

    async def wait_for(self, event: str, *, check, timeout: float):
        self.calls.append({"event": event, "timeout": timeout})
        if self.error is not None:
            raise self.error
        for message in self.messages:
            matched = check(message)
            self.check_results.append(matched)
            if matched:
                if self.after_match is not None:
                    self.after_match()
                return message
        raise asyncio.TimeoutError()


class _Interaction:
    def __init__(
        self,
        user_id: int = 123,
        *,
        guild_id: int | None = 456,
        channel_id: int | None = 789,
        client: _Client | None = None,
    ) -> None:
        self.id = 1004
        self.user = SimpleNamespace(id=user_id)
        self.guild_id = guild_id
        self.channel = (
            SimpleNamespace(id=channel_id) if channel_id is not None else None
        )
        self.client = client or _Client()
        self.message = _Message()
        self.response = _Response()
        self.followup = _Followup()


class _ViewFactory:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[str] = []

    def __call__(self, session_id, sessions, *, callback_scope, presenter):
        self.calls.append(session_id)
        if self.error is not None:
            raise self.error
        return discord.ui.View()


class EditImageControlTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.to_thread = patch(
            "anki_builder_app.interfaces.discord.workflows.edit_image.asyncio.to_thread",
            _immediate_to_thread,
        )
        self.to_thread.start()
        self.addCleanup(self.to_thread.stop)

    async def test_only_one_panel_can_wait_for_the_same_users_attachment(self):
        started, release = asyncio.Event(), asyncio.Event()
        class HeldClient(_Client):
            async def wait_for(self, event, *, check, timeout):
                started.set()
                await release.wait()
                return await super().wait_for(event, check=check, timeout=timeout)
        sid, sessions, state = _session()
        runtime = _Runtime()
        view = _view(sid, sessions, runtime)
        other = _view(sid, sessions, runtime)
        other.uploads = view.uploads
        first = _Interaction(client=HeldClient([_uploaded_message()]))
        task = asyncio.create_task(view.upload_to_field(first, "Image"))
        try:
            await started.wait()
            self.assertIn("Upload one image", first.response.edits[-1]["content"])
            duplicate = _Interaction(client=_Client([_uploaded_message()]))
            await other.upload_to_field(duplicate, "Image")
            self.assertTrue(duplicate.response.messages[-1]["ephemeral"])
            self.assertEqual(duplicate.client.calls, [])
        finally:
            release.set()
            await task
        self.assertEqual(len(runtime.calls), 1)
        token = other.uploads.claim(123, 789)
        self.assertIsNotNone(token)
        other.uploads.release(123, 789, token)
        other.stop()

    async def test_edit_cards_does_not_preserve_image_control_names(self) -> None:
        for name in (
            "ImageUploadTargetButton",
            "ImageUploadTargetView",
            "_image_label",
            "_is_supported_image_attachment",
            "_safe_media_stem",
            "_uploaded_image_filename",
        ):
            self.assertFalse(hasattr(edit_cards, name), name)

    async def test_image_helpers_normalize_labels_names_and_attachment_types(
        self,
    ) -> None:
        self.assertEqual(_image_label("Front"), "Front image")
        self.assertEqual(_image_label("Back Image"), "Back Image")
        self.assertEqual(_safe_media_stem("../A Bad Name!.PNG"), "a_bad_name")
        self.assertEqual(_safe_media_stem("!!!"), "image")
        self.assertEqual(
            _uploaded_image_filename(42, "Image Front", "My Card.JPG"),
            "discord_42_image_front_my_card.jpg",
        )
        self.assertEqual(
            _uploaded_image_filename(42, "!!!", "no-extension"),
            "discord_42_image_no-extension.png",
        )
        self.assertTrue(
            _is_supported_image_attachment(
                _Attachment("file.bin", content_type="image/png")
            )
        )
        self.assertTrue(
            _is_supported_image_attachment(_Attachment("file.webp", content_type=None))
        )
        self.assertFalse(
            _is_supported_image_attachment(
                _Attachment("file.txt", content_type="text/plain")
            )
        )

    async def test_view_uses_template_targets_and_detached_button_fails_cleanly(
        self,
    ) -> None:
        session_id, sessions, _state = _session()
        view = _view(session_id, sessions, _Runtime())
        self.addCleanup(view.stop)

        self.assertEqual(
            [(child.label, child.field_name) for child in view.children],
            [("Back Image", "Image"), ("Front Image", "ImageFront")],
        )

        detached = ImageUploadTargetButton("Detached", "Image")
        interaction = _Interaction()
        await detached.callback(interaction)
        self.assertEqual(
            interaction.response.messages[0]["content"],
            "Image upload view is no longer available.",
        )

    async def test_upload_rejects_missing_foreign_and_unknown_sessions(self) -> None:
        session_id, sessions, _state = _session()
        view = _view(session_id, sessions, _Runtime())
        self.addCleanup(view.stop)

        wrong_user = _Interaction(user_id=999)
        await view.upload_to_field(wrong_user, "Image")
        self.assertEqual(
            wrong_user.response.messages[0]["content"], "Not your session."
        )

        unknown_target = _Interaction()
        await view.upload_to_field(unknown_target, "OtherImage")
        self.assertEqual(
            unknown_target.response.messages[0]["content"],
            "This image target is no longer available.",
        )

        sessions.discard(session_id)
        missing = _Interaction()
        await view.upload_to_field(missing, "Image")
        self.assertEqual(
            missing.response.messages[0]["content"],
            "This edit session is no longer available.",
        )

    async def test_wait_reports_missing_channel_timeout_and_unsupported_upload(
        self,
    ) -> None:
        session_id, sessions, _state = _session()
        view = _view(session_id, sessions, _Runtime())
        self.addCleanup(view.stop)

        missing_channel = _Interaction(channel_id=None)
        self.assertIsNone(
            await view._wait_for_image_message(missing_channel, user_id=123)
        )
        self.assertEqual(
            missing_channel.followup.messages[0]["content"],
            "Could not read this channel.",
        )

        timeout = _Interaction(
            client=_Client(error=asyncio.TimeoutError()),
        )
        await view.upload_to_field(timeout, "Image")
        self.assertEqual(
            timeout.client.calls,
            [{"event": "message", "timeout": IMAGE_UPLOAD_TIMEOUT_SECONDS}],
        )
        self.assertEqual(
            timeout.followup.messages[0]["content"],
            "Timed out waiting for an image.",
        )

        client = _Client(
            [
                _uploaded_message(user_id=999),
                _uploaded_message(channel_id=999),
                _uploaded_message(attachments=[]),
                _uploaded_message(
                    attachments=[_Attachment("notes.txt", content_type="text/plain")]
                ),
            ]
        )
        unsupported = _Interaction(client=client)
        await view.upload_to_field(unsupported, "Image")
        self.assertEqual(client.check_results, [False, False, False, True])
        self.assertEqual(
            unsupported.followup.messages[0]["content"],
            "That message did not include a supported image.",
        )

    async def test_upload_rechecks_session_after_waiting(self) -> None:
        session_id, sessions, state = _session()
        runtime = _Runtime()
        client = _Client(
            [_uploaded_message()],
            after_match=lambda: sessions.discard(session_id),
        )
        view = _view(session_id, sessions, runtime)
        self.addCleanup(view.stop)
        interaction = _Interaction(client=client)

        await view.upload_to_field(interaction, "Image")

        self.assertEqual(runtime.calls, [])
        self.assertNotIn("Image", state.fields)
        self.assertEqual(
            interaction.followup.messages[0]["content"],
            "This edit session is no longer available.",
        )

    async def test_upload_reports_attachment_and_persistence_failures(self) -> None:
        session_id, sessions, _state = _session()
        runtime = _Runtime()
        view = _view(session_id, sessions, runtime)
        self.addCleanup(view.stop)

        unreadable = _Interaction(
            client=_Client(
                [
                    _uploaded_message(
                        attachments=[
                            _Attachment(
                                "front.png",
                                error=RuntimeError("read failed"),
                            )
                        ]
                    )
                ]
            )
        )
        await view.upload_to_field(unreadable, "ImageFront")
        self.assertEqual(
            unreadable.followup.messages[0]["content"],
            "The card operation could not finish. Review the current result before retrying.",
        )

        runtime.error = RuntimeError("write failed")
        failed = _Interaction(client=_Client([_uploaded_message()]))
        await view.upload_to_field(failed, "Image")
        self.assertEqual(
            failed.followup.messages[0]["content"],
            "The card operation could not finish. Review the current result before retrying.",
        )

    async def test_attached_button_persists_and_refreshes_through_factory(self) -> None:
        session_id, sessions, state = _session()
        runtime = _Runtime()
        message = _Message()
        factory = _ViewFactory()
        view = _view(session_id, sessions, runtime, message=message, factory=factory)
        interaction = _Interaction(
            client=_Client(
                [
                    _uploaded_message(
                        attachments=[
                            _Attachment("notes.txt", content_type="text/plain"),
                            _Attachment(
                                "Front Card.JPG",
                                content_type="image/jpeg",
                                data=b"front",
                            ),
                        ]
                    )
                ]
            )
        )

        button = next(
            child for child in view.children if child.field_name == "ImageFront"
        )
        await button.callback(interaction)

        self.assertEqual(
            interaction.response.edits[0]["content"],
            "Upload one image in this channel for `Front image` within 2 minutes.",
        )
        self.assertEqual(
            runtime.calls,
            [
                {
                    "note_id": 7,
                    "field_name": "ImageFront",
                    "filename": "discord_7_imagefront_front_card.jpg",
                    "image_data": b"front",
                }
            ],
        )
        self.assertEqual(
            state.fields["ImageFront"],
            '<img src="discord_7_imagefront_front_card.jpg">',
        )
        self.assertEqual(message.edits[0]["content"], "Edit card: traditional")
        self.assertEqual(factory.calls, [session_id])
        self.assertTrue(all(child.disabled for child in view.children))
        self.assertTrue(view.is_finished())
        self.assertEqual(
            interaction.followup.messages[-1]["content"],
            "Updated `Front image`.\n"
            "Card and audio synced to AnkiWeb. Sync your Anki app to download them.",
        )
        message.edits[0]["view"].stop()

    async def test_pending_sync_keeps_committed_image_and_finishes_view(self) -> None:
        session_id, sessions, state = _session()
        runtime = _Runtime()
        runtime.sync_state = PostWriteSyncState.PENDING
        view = _view(session_id, sessions, runtime)
        interaction = _Interaction(client=_Client([_uploaded_message()]))

        await view.upload_to_field(interaction, "Image")

        self.assertIn("Image", state.fields)
        self.assertTrue(view.is_finished())
        self.assertIn("Saved locally", interaction.followup.messages[-1]["content"])
        self.assertNotIn("Image update failed", interaction.followup.messages[-1]["content"])

    async def test_refresh_failure_does_not_turn_a_saved_image_into_an_error(
        self,
    ) -> None:
        session_id, sessions, state = _session()
        runtime = _Runtime()
        message = _Message(error=RuntimeError("message gone"))
        factory = _ViewFactory()
        view = _view(session_id, sessions, runtime, message=message, factory=factory)
        interaction = _Interaction(client=_Client([_uploaded_message()]))

        await view.upload_to_field(interaction, "Image")

        self.assertIn("Image", state.fields)
        self.assertEqual(factory.calls, [session_id])
        self.assertEqual(
            interaction.followup.messages[-1]["content"],
            "Updated `Back image`.\n"
            "Card and audio synced to AnkiWeb. Sync your Anki app to download them.",
        )
        self.assertTrue(view.is_finished())


def _session() -> tuple[str, EditSessionService, NoteEditState]:
    template = ChineseVocabTemplate()
    state = NoteEditState(
        note_id=7,
        note_key="key",
        revision="test-revision",
        fields={"Traditional": "traditional"},
        template_id=template.template_id,
    )
    sessions = build_edit_session_services(
        id_factory=lambda: "session"
    ).core
    return sessions.create(state, user_id=123, guild_id=456), sessions, state


def _view(
    session_id,
    sessions,
    runtime,
    *,
    message: _Message | None = None,
    factory: _ViewFactory | None = None,
) -> ImageUploadTargetView:
    return ImageUploadTargetView(
        session_id,
        message or _Message(),
        sessions=sessions,
        callback_scope=callback_scope(
            {
                EditNoteQueryService: runtime,
                EditNoteMutationService: runtime,
            }
        ),
        presenter=DiscordMessagePresenter(),
        view_factory=factory or _ViewFactory(),
    )


def _uploaded_message(
    *,
    user_id: int = 123,
    channel_id: int = 789,
    attachments: list[_Attachment] | None = None,
):
    return SimpleNamespace(
        author=SimpleNamespace(id=user_id),
        channel=SimpleNamespace(id=channel_id),
        attachments=attachments
        if attachments is not None
        else [_Attachment("back.png")],
    )


async def _immediate_to_thread(function, /, *args, **kwargs):
    return function(*args, **kwargs)


def _edit_result(fields, identity, sync_state) -> EditMutationResult:
    return EditMutationResult(
        fields=dict(fields),
        mutation=MutationResult(
            identity=identity,
            commit_state=MutationCommitState.COMMITTED,
            pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED),
            sync=PostWriteSyncOutcome(sync_state),
        ),
    )


if __name__ == "__main__":
    unittest.main()
