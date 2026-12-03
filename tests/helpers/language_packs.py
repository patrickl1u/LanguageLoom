"""Explicit language-pack construction for tests outside pack unit modules."""

from unittest.mock import Mock
from dataclasses import replace
import json
from pathlib import Path

from anki_builder_app.content.dictionaries.cedict import CedictSource
from anki_builder_app.content.dictionaries.kaikki import (
    ChineseKaikkiSource,
    KaikkiSettings,
)
from anki_builder_app.content.dictionaries.unihan import UnihanSource
from anki_builder_app.content.dictionaries.wiktionary import WiktionaryUsageNoteSource
from anki_builder_app.languages.chinese.pack import ChineseLanguagePack
from anki_builder_app.languages.ja.language_pack import JapaneseLanguagePack
from anki_builder_app.languages.ja.sources.jmdict import JapaneseJmDictSource
from anki_builder_app.languages.ja.sources.kaikki import JapaneseKaikkiSource

_TEST_KAIKKI_SETTINGS = KaikkiSettings(verify_ssl=True, timeout_seconds=20.0)


def zhou_rows() -> list[dict]:
    """Reduced public Kaikki regression fixture, with source order preserved."""

    path = Path(__file__).parents[1] / "fixtures/wiktionary/kaikki_zhou.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def chinese_language_pack() -> ChineseLanguagePack:
    cedict_source = Mock(spec=CedictSource)
    cedict_source.load.return_value = {}
    cedict_source.best.return_value = ([], "")
    cedict_source.real_glosses.return_value = []
    cedict_source.char_variants.return_value = set()
    cedict_source.lookup.return_value = ([], "")
    unihan_source = Mock(spec=UnihanSource)
    unihan_source.load.return_value = {}
    unihan_source.char_variants.return_value = set()
    unihan_source.is_strict_glyph_variant.return_value = False
    wiktionary_source = Mock(spec=WiktionaryUsageNoteSource)
    wiktionary_source.fetch_usage_notes.return_value = ""
    return ChineseLanguagePack(
        ChineseKaikkiSource(_TEST_KAIKKI_SETTINGS, Mock()),
        cedict_source,
        unihan_source,
        wiktionary_source,
    )


def japanese_language_pack() -> JapaneseLanguagePack:
    jmdict_source = Mock(spec=JapaneseJmDictSource)
    jmdict_source.lookup_entries.return_value = []
    jmdict_source.source_url.return_value = ""
    return JapaneseLanguagePack(
        JapaneseKaikkiSource(_TEST_KAIKKI_SETTINGS, Mock()),
        jmdict_source,
    )


def chinese_language_pack_with_entries(entry_rows: list[dict]) -> ChineseLanguagePack:
    """Real Chinese rules with deterministic dictionary/network ports."""

    source = Mock(spec=ChineseKaikkiSource)
    source.fetch_entries.return_value = entry_rows
    source.html_url.return_value = "https://kaikki.org/dictionary/Chinese/"
    return replace(chinese_language_pack(), kaikki_source=source)
