"""Explicit provenance and distribution policy for learning corpora."""

from dataclasses import dataclass


@dataclass(frozen=True)
class LearningSource:
    source_id: str
    label: str
    url: str
    revision: str
    attribution: str
    license: str
    license_url: str
    permission_basis: str
    bot_distribution: bool


SOURCES = (
    LearningSource(
        "hsk19", "HSK teaching", "https://data.mendeley.com/datasets/mmch43zw7y/1",
        "1", "思卫 李; textbook origins retained in each reference",
        "CC BY 4.0", "https://creativecommons.org/licenses/by/4.0/",
        "Published dataset license", True,
    ),
    LearningSource(
        "hsk-annotated", "HSK annotated", "https://github.com/Roxaleen/hsk-annotated-corpus",
        "dd6bc245038fdb0c93f7a29e380be15be671848b", "Roxaleen; upstream origin retained",
        "No repository license found at pinned revision", "https://github.com/Roxaleen/hsk-annotated-corpus",
        "Project owner confirmed additional public-bot permission on 2026-10-14", True,
    ),
    LearningSource(
        "cft", "Children's stories", "https://github.com/ymcui/Chinese-Cloze-RC",
        "6528947e62d6dce6f36a0552235ed4f9ea7d04da", "Yiming Cui et al.; Chinese-Cloze-RC",
        "CC BY-SA 4.0", "https://creativecommons.org/licenses/by-sa/4.0/",
        "Published repository license", True,
    ),
    LearningSource(
        "c3", "C3 exam passages", "https://github.com/nlpdata/c3",
        "1f41682ebb684d63afe7c583c8f38e137fc8a826", "Kai Sun et al.; C3",
        "Non-commercial research only", "https://github.com/nlpdata/c3/blob/1f41682ebb684d63afe7c583c8f38e137fc8a826/license.txt",
        "Project owner confirmed additional public-bot permission on 2026-10-14", True,
    ),
)
SOURCE_BY_ID = {source.source_id: source for source in SOURCES}


@dataclass(frozen=True)
class LearningSentence:
    source_id: str
    text: str
    translation: str
    ref: str
    original: str
    level: str = ""
    origin: str = ""
    preparation: str = "sentence extraction"
