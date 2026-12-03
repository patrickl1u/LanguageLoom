"""Request-owned frequency evidence for manual ranking and metadata-only reuse."""

from collections.abc import Iterable
from dataclasses import dataclass, field

from anki_builder_app.content.examples.readability import ChineseFrequencyLookup
from anki_builder_app.deck_content.positioning import FrequencyLookupResult


@dataclass
class ManualFrequencyMemo:
    provider: ChineseFrequencyLookup
    counts: dict[str, int | None] = field(default_factory=dict)

    def frequencies(self, terms: Iterable[str], *, deadline_monotonic: float) -> FrequencyLookupResult:
        requested = tuple(dict.fromkeys(term for term in terms if term))
        missing = tuple(term for term in requested if term not in self.counts)
        if missing:
            # Failed terms are not retried within this lookup either.
            self.counts.update((term, None) for term in missing)
            result = self.provider.frequencies(missing, deadline_monotonic=deadline_monotonic)
            if not result.unavailable_reason:
                self.counts.update((term, result.counts.get(term, 0)) for term in missing)
        return self.cached(requested)

    def cached(self, terms: Iterable[str]) -> FrequencyLookupResult:
        counts: dict[str, int] = {}
        for term in terms:
            value = self.counts.get(term)
            if value is None:
                return FrequencyLookupResult({}, "frequency evidence unavailable in this request")
            counts[term] = value
        return FrequencyLookupResult(counts)


@dataclass(frozen=True)
class CachedManualFrequencies:
    memo: ManualFrequencyMemo

    def frequencies(self, terms: Iterable[str], *, deadline_monotonic: float) -> FrequencyLookupResult:
        return self.memo.cached(terms)
