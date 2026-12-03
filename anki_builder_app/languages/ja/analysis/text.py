"""Japanese text normalization helpers."""

from __future__ import annotations

import re
from typing import Iterable

_KANA_RE = re.compile(r"^[\u3040-\u309f\u30a0-\u30ffー\s]+$")


def is_kana(value: str) -> bool:
    return bool(value and _KANA_RE.match(value))


def clean_kana(value: str) -> str:
    return re.sub(r"[\s^]+", "", value.strip())


def clean_form(value: str) -> str:
    cleaned = re.sub(r"\s+[\^•].*$", "", value.strip())
    cleaned = cleaned.split(":", 1)[0].strip()
    if not cleaned or re.search(r"[A-Za-z]", cleaned):
        return ""
    return cleaned


def clean_gloss(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip())


def display_pos(value: str) -> str:
    cleaned = value.replace("_", " ").replace("-", " ").strip()
    return cleaned.capitalize() if cleaned else "Unspecified"


def slug(value: str) -> str:
    slugged = re.sub(r"[^a-z0-9]+", "_", value.strip().casefold()).strip("_")
    return slugged or "unspecified"


def unique(values: Iterable[object]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        cleaned = str(value).strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def unique_pairs(values: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for term, reading in values:
        if not term or term in seen:
            continue
        seen.add(term)
        out.append((term, reading))
    return out

