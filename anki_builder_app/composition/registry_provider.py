"""Dishka providers for card-template and language-pack registries."""

from __future__ import annotations

from dishka import Provider, Scope, provide

from anki_builder_app.content.dictionaries.cedict import CedictSource
from anki_builder_app.content.dictionaries.kaikki import ChineseKaikkiSource, KaikkiSettings
from anki_builder_app.content.dictionaries.unihan import UnihanSource
from anki_builder_app.content.dictionaries.wiktionary import WiktionaryUsageNoteSource
from anki_builder_app.deck_content.templates import (
    CardTemplate,
    CardTemplateRegistry,
    ChineseVocabTemplate,
    JapaneseVocabTemplate,
)
from anki_builder_app.deck_content.note_types import (
    AnkiNoteTypeRegistry,
    default_anki_note_type_registry,
)
from anki_builder_app.languages import LanguagePack, LanguagePackRegistry
from anki_builder_app.languages.chinese.pack import ChineseLanguagePack
from anki_builder_app.languages.ja.language_pack import JapaneseLanguagePack
from anki_builder_app.languages.ja.sources.jmdict import (
    InstalledJamdictClientFactory,
    JapaneseJmDictSource,
)
from anki_builder_app.languages.ja.sources.kaikki import JapaneseKaikkiSource
from anki_builder_app.languages.ja.translation import (
    JmDictJapaneseTextEvidence,
)
from anki_builder_app.external.http import ExternalHttpClient
from anki_builder_app.study_profiles.models import StudyProfile


class RegistryProvider(Provider):
    """Provide configured card-template and language-pack strategies."""

    def __init__(
        self,
        *,
        extra_card_templates: tuple[CardTemplate, ...] = (),
        extra_language_packs: tuple[LanguagePack, ...] = (),
    ) -> None:
        super().__init__()
        self._extra_card_templates = extra_card_templates
        self._extra_language_packs = extra_language_packs

    @provide(scope=Scope.APP)
    def chinese_vocab_template(self) -> ChineseVocabTemplate:
        """Return the current Chinese vocabulary card template."""

        return ChineseVocabTemplate()

    @provide(scope=Scope.APP)
    def japanese_vocab_template(self) -> JapaneseVocabTemplate:
        """Return the Japanese vocabulary card template."""

        return JapaneseVocabTemplate()

    @provide(scope=Scope.APP)
    def installed_jamdict_client_factory(self) -> InstalledJamdictClientFactory:
        """Return the constructor for thread-owned JMdict clients."""

        return InstalledJamdictClientFactory()

    @provide(scope=Scope.APP)
    def japanese_jmdict_source(
        self,
        client_factory: InstalledJamdictClientFactory,
    ) -> JapaneseJmDictSource:
        """Return the thread-safe Japanese dictionary source."""

        return JapaneseJmDictSource(client_factory)

    @provide(scope=Scope.APP)
    def japanese_text_evidence(
        self,
        jmdict_source: JapaneseJmDictSource,
    ) -> JmDictJapaneseTextEvidence:
        """Return exact JMdict evidence for translation detection."""

        return JmDictJapaneseTextEvidence(jmdict_source)

    @provide(scope=Scope.APP)
    def card_template_registry(
        self,
        chinese_template: ChineseVocabTemplate,
        japanese_template: JapaneseVocabTemplate,
    ) -> CardTemplateRegistry:
        """Return configured card templates keyed by profile template id."""

        templates = {
            chinese_template.template_id: chinese_template,
            japanese_template.template_id: japanese_template,
        }
        for template in self._extra_card_templates:
            templates[template.template_id] = template
        return CardTemplateRegistry(templates)

    @provide(scope=Scope.APP)
    def anki_note_type_registry(self) -> AnkiNoteTypeRegistry:
        """Return versioned note types used for empty user collections."""

        return default_anki_note_type_registry()

    @provide(scope=Scope.APP)
    def chinese_language_pack(
        self,
        kaikki_settings: KaikkiSettings,
        cedict_source: CedictSource,
        unihan_source: UnihanSource,
        wiktionary_source: WiktionaryUsageNoteSource,
        http_client: ExternalHttpClient,
    ) -> ChineseLanguagePack:
        """Return the current Chinese language behavior pack."""

        return ChineseLanguagePack(
            ChineseKaikkiSource(kaikki_settings, http_client),
            cedict_source,
            unihan_source,
            wiktionary_source,
        )

    @provide(scope=Scope.APP)
    def japanese_language_pack(
        self,
        kaikki_settings: KaikkiSettings,
        http_client: ExternalHttpClient,
        jmdict_source: JapaneseJmDictSource,
    ) -> JapaneseLanguagePack:
        """Return Japanese language behavior."""

        return JapaneseLanguagePack(
            JapaneseKaikkiSource(kaikki_settings, http_client),
            jmdict_source,
        )

    @provide(scope=Scope.APP)
    def language_pack_registry(
        self,
        chinese_pack: ChineseLanguagePack,
        japanese_pack: JapaneseLanguagePack,
    ) -> LanguagePackRegistry:
        """Return configured language packs keyed by profile language id."""

        packs = {
            chinese_pack.pack_id: chinese_pack,
            japanese_pack.pack_id: japanese_pack,
        }
        for pack in self._extra_language_packs:
            packs[pack.pack_id] = pack
        return LanguagePackRegistry(packs)

    @provide(scope=Scope.REQUEST)
    def language_pack(
        self,
        profile: StudyProfile,
        registry: LanguagePackRegistry,
    ) -> LanguagePack:
        """Return the active language pack for the resolved study profile."""

        return registry.get(profile.language_pack_id)

    @provide(scope=Scope.REQUEST)
    def card_template(
        self,
        profile: StudyProfile,
        registry: CardTemplateRegistry,
    ) -> CardTemplate:
        """Return the active card template for the resolved study profile."""

        return registry.get(profile.card_template_id)
