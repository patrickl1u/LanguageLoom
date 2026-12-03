"""Conservative dictionary-form evidence for manual Beginner example choices.

This distinguishes written forms, not contextual meanings. Shared Simplified
spellings and definitions without an exact dictionary association stay unknown.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol, Sequence, TypeVar

from anki_builder_app.content.dictionaries.entries import extract_sense_data
from anki_builder_app.languages import DictionaryBundle
from anki_builder_app.languages.chinese.script import to_simplified


class FormDictionary(Protocol):
    def records(self, term: str) -> list[dict]: ...


class FormCandidate(Protocol):
    @property
    def text(self) -> str: ...

    @property
    def translation(self) -> str: ...

    @property
    def source_filter(self) -> str: ...


CandidateT = TypeVar("CandidateT", bound=FormCandidate)


@dataclass(frozen=True)
class FormFamily:
    simplified: str
    traditional: frozenset[str]
    aliases: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class BeginnerFormContext:
    families: tuple[FormFamily, ...]
    allowed: frozenset[str]

    def evidence(self, text: str) -> int:
        """Return compatible (0), uncertain (1), or conflicting (2)."""
        if not self.families:
            return 0
        if not self.allowed:
            return 1
        observations: set[int] = set()
        for family in self.families:
            allowed = set(self.allowed)
            # Explicit dictionary variant/redirect links are bidirectional
            # spelling evidence. Never infer a relation from English overlap.
            changed = True
            while changed:
                changed = False
                for left, right in family.aliases:
                    if left in allowed or right in allowed:
                        before = len(allowed)
                        allowed.update((left, right))
                        changed |= before != len(allowed)
            spellings = family.traditional | {family.simplified} | allowed
            pattern = "|".join(re.escape(s) for s in sorted(spellings, key=lambda s: (-len(s), s)) if s)
            for match in re.finditer(pattern, text):
                spelling = match.group()
                if spelling == family.simplified:
                    observations.add(1)
                elif spelling in allowed:
                    observations.add(0)
                elif spelling in family.traditional:
                    observations.add(2)
        if observations == {2}:
            return 2
        # Mixed occurrences cannot prove which occurrence teaches the target.
        return 0 if observations == {0} else 1


@dataclass(frozen=True)
class BeginnerFormPolicy:
    dictionary: FormDictionary

    def families(self, terms: Sequence[str]) -> tuple[FormFamily, ...]:
        result = []
        for simplified in sorted({to_simplified(term) for term in terms if term}):
            rows = [r for r in self.dictionary.records(simplified) if r.get("simp") == simplified]
            traditional = frozenset(str(r["trad"]) for r in rows if r.get("trad"))
            if len(traditional) < 2:
                continue
            aliases = []
            for row in rows:
                for gloss in row.get("glosses", []):
                    match = re.match(r"(?:variant of|see|same as)\s+([\u3400-\u9fff]+)", gloss, re.I)
                    if match:
                        aliases.append((str(row["trad"]), match.group(1)))
            result.append(FormFamily(simplified, traditional, tuple(aliases)))
        return tuple(result)

    def context(
        self, bundle: DictionaryBundle | None, definitions: Sequence[str],
        families: tuple[FormFamily, ...],
    ) -> BeginnerFormContext:
        requested = {" ".join(d.split()).casefold() for d in definitions if d.strip()}
        covered: set[str] = set()
        allowed: set[str] = set()
        for entry in bundle.entries if bundle else ():
            entry_definitions = {" ".join(s.definition.split()).casefold() for s in extract_sense_data(entry)}
            associated = requested & entry_definitions
            if not associated:
                continue
            covered.update(associated)
            word = str(entry.get("word") or "").strip()
            if word:
                allowed.add(word)
            for form in entry.get("forms", []):
                if set(form.get("tags", [])) & {"Traditional-Chinese", "Simplified-Chinese", "alternative"}:
                    value = str(form.get("form") or "").strip()
                    if value:
                        allowed.add(value)
        if not requested or covered != requested:
            allowed.clear()
        return BeginnerFormContext(families, frozenset(allowed))


def beginner_choices(
    candidates: Sequence[CandidateT], context: BeginnerFormContext,
    *, limit: int, tatoeba_limit: int,
) -> list[CandidateT]:
    """Filter per target, preserving original records and within-tier ranking."""
    assessed = [(context.evidence(c.text), c) for c in candidates]
    unique: dict[str, tuple[int, CandidateT]] = {}
    for evidence, candidate in sorted(assessed, key=lambda item: item[0]):
        if evidence == 2:
            continue
        key = to_simplified(candidate.text.strip())
        previous = unique.get(key)
        if previous is None or (
            evidence == previous[0] and candidate.translation.strip()
            and not previous[1].translation.strip()
        ):
            unique[key] = (evidence, candidate)
    chosen: list[CandidateT] = []
    tatoeba_count = 0
    for _evidence, candidate in unique.values():
        if candidate.source_filter == "tatoeba":
            tatoeba_count += 1
            if tatoeba_count > tatoeba_limit:
                continue
        chosen.append(candidate)
    if len(chosen) > limit and not any(c.translation.strip() for c in chosen[:limit]):
        for index in range(limit, len(chosen)):
            if chosen[index].translation.strip():
                chosen.insert(limit - 1, chosen.pop(index))
                break
    return chosen[:limit]
