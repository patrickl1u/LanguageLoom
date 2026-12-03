"""Instance-owned CC-CEDICT loading and lookup."""

from __future__ import annotations

import re
import threading
from pathlib import Path


CEDICT_RE = re.compile(r"^(\S+)\s+(\S+)\s+\[(.*?)\]\s+/(.*)/$")


class CedictSource:
    """Load and query one configured CC-CEDICT file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._index: dict[str, list[dict]] | None = None
        self._lock = threading.Lock()

    def load(self) -> dict[str, list[dict]]:
        """Return the cached index keyed by traditional and simplified forms."""

        with self._lock:
            if self._index is not None:
                return self._index
            index: dict[str, list[dict]] = {}
            if not self.path.exists():
                print(f"  [cedict] not found at {self.path}")
                self._index = index
                return index
            with self.path.open(encoding="utf-8") as file_obj:
                for raw_line in file_obj:
                    line = raw_line.strip()
                    if not line or line.startswith("#"):
                        continue
                    match = CEDICT_RE.match(line)
                    if not match:
                        continue
                    trad, simp, pinyin, gloss_blob = match.groups()
                    glosses = [gloss.strip() for gloss in gloss_blob.split("/") if gloss.strip()]
                    record = {"trad": trad, "simp": simp, "pinyin": pinyin, "glosses": glosses}
                    index.setdefault(trad, []).append(record)
                    if simp != trad:
                        index.setdefault(simp, []).append(record)
            self._index = index
            print(f"Loaded CEDICT: {len(index):,} entries")
            return index

    def records(self, term: str) -> list[dict]:
        """Return CC-CEDICT records for one term."""

        return self.load().get(term, [])

    def lookup(self, term: str) -> tuple[list[str], str]:
        """Return merged gloss strings and first pinyin for a term."""

        definitions: list[str] = []
        seen: set[str] = set()
        pinyin = ""
        for record in self.records(term):
            if not pinyin and record.get("pinyin"):
                pinyin = str(record["pinyin"])
            combined = " ; ".join(record.get("glosses", [])[:2])
            key = combined.casefold()
            if combined and key not in seen:
                seen.add(key)
                definitions.append(combined)
        return definitions, pinyin

    def best(self, trad: str, simp: str, term: str) -> tuple[list[str], str]:
        """Return merged definitions for candidate script forms."""

        definitions: list[str] = []
        seen: set[str] = set()
        pinyin = ""
        for candidate in [value for value in [trad, simp, term] if value]:
            candidate_defs, candidate_pinyin = self.lookup(candidate)
            if not pinyin and candidate_pinyin:
                pinyin = candidate_pinyin
            for item in candidate_defs:
                key = item.casefold()
                if key not in seen:
                    seen.add(key)
                    definitions.append(item)
        return definitions, pinyin

    def real_glosses(self, term: str) -> list[str]:
        """Return non-redirect glosses for a term."""

        out: list[str] = []
        seen: set[str] = set()
        for record in self.records(term):
            for gloss in record["glosses"]:
                if re.match(r"(variant of|see )", gloss, re.IGNORECASE):
                    continue
                key = gloss.casefold()
                if key not in seen:
                    seen.add(key)
                    out.append(gloss)
        return out

    def char_variants(self, ch: str) -> set[str]:
        """Return single-character variants seen in CEDICT."""

        variants: set[str] = set()
        for record in self.records(ch):
            for key in ("trad", "simp"):
                value = record.get(key, "")
                if value and value != ch:
                    variants.add(value)
        return variants
