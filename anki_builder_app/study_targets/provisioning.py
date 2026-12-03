"""Physical Anki resource provisioning for study targets."""

from __future__ import annotations

from dataclasses import dataclass

from anki_builder_app.deck_content.note_types import AnkiNoteTypeRegistry
from anki_builder_app.deck_content.templates import CardTemplateRegistry
from anki_builder_app.libs.anki_connect.factory import AnkiClientProtocol
from anki_builder_app.study_profiles.models import StudyProfile


@dataclass(frozen=True, slots=True)
class StudyTargetProvisioner:
    """Create or validate the physical Anki resources for one target."""

    card_templates: CardTemplateRegistry
    note_types: AnkiNoteTypeRegistry

    def supports_template(self, template_id: str) -> bool:
        """Return whether both template and physical note-type definitions exist."""

        return (
            template_id in self.card_templates.templates
            and self.note_types.contains(template_id)
        )

    def ensure_ready(
        self,
        client: AnkiClientProtocol,
        profile: StudyProfile,
    ) -> None:
        """Create missing decks/note type and validate required fields."""

        client.invoke("createDeck", {"deck": profile.deck_name})
        if profile.lookup_deck_name:
            client.invoke("createDeck", {"deck": profile.lookup_deck_name})
        template = self.card_templates.get(profile.card_template_id)
        note_type = self.note_types.get(profile.card_template_id)
        note_type.ensure_model(
            client,
            model_name=profile.model_name,
            required_fields=template.required_fields,
        )
