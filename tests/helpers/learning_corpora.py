"""Deterministic learning data and POS ports; no HanLP downloads or inference."""

from anki_builder_app.content.learning_corpora.selection import LearningExampleSelection
from anki_builder_app.content.learning_corpora.frequencies import CachedManualFrequencies, ManualFrequencyMemo


class RecordingLearningEvents:
    def __init__(self):
        self.records = []

    def record(self, event_type, *, context, details=None):
        self.records.append({'event_type': event_type, 'context': context, 'details': dict(details or {})})


class EmptyIndex:
    source_ids = ()

    def lookup(self, terms, *, deadline_monotonic, prefer_low_levels, source_ids=None):
        return ()


class NoTags:
    def pos_tag_sentence(self, sentence, *, deadline_monotonic=None):
        raise AssertionError("Empty index must not tag a sentence")


def empty_learning_selection(ranker):
    return LearningExampleSelection(EmptyIndex(), NoTags(), ranker, RecordingLearningEvents(),
                                    CachedManualFrequencies(ManualFrequencyMemo(ranker.frequencies)))


class TaggedSentences:
    def __init__(self, rows):
        self.rows = rows
        self.sentences = []

    def pos_tag_sentence(self, sentence, *, deadline_monotonic=None):
        self.sentences.append(sentence)
        return self.rows.get(sentence, [])
