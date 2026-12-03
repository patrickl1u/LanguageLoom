"""Public-shaped dictionary rows and deterministic external ports for sound tests."""

import json
from urllib.parse import unquote

from anki_builder_app.content.dictionaries.kaikki import (
    ChineseKaikkiSource,
    KaikkiSettings,
)
from anki_builder_app.deck_content.positioning import FrequencyLookupResult
from anki_builder_app.external.http import ExternalHttpResponse


def entry(word, pinyin, *glosses, homophones=(), tags=None):
    scope = tags or ["Mandarin", "Standard-Chinese"]
    return {
        "word": word,
        "lang_code": "zh",
        "pos": "noun",
        "sounds": [{"zh_pron": pinyin, "tags": [*scope, "Pinyin"]}]
        + [{"homophone": value, "tags": scope} for value in homophones],
        "senses": [{"glosses": [gloss]} for gloss in glosses],
    }


class DictionaryHttp:
    def __init__(self, rows=None):
        self.rows = rows or {}
        self.calls = []

    def execute(self, request):
        word = unquote(request.url.rsplit("/", 1)[1]).removesuffix(".jsonl")
        self.calls.append(word)
        return ExternalHttpResponse(
            status_code=200 if word in self.rows else 404,
            body="\n".join(json.dumps(row) for row in self.rows.get(word, ())).encode(),
            headers=(),
            encoding="utf-8",
        )

    def source(self):
        return ChineseKaikkiSource(KaikkiSettings(True, 1), self)


class Frequencies:
    def __init__(self, counts=None, unavailable=False):
        self.counts = counts or {}
        self.unavailable = unavailable
        self.calls = []

    def frequencies(self, terms):
        self.calls.append(tuple(terms))
        return FrequencyLookupResult(self.counts, "offline" if self.unavailable else "")
