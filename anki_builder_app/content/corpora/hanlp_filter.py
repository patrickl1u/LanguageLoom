from __future__ import annotations

import threading
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol

warnings.filterwarnings(
    "ignore",
    message="The pynvml package is deprecated.*",
    category=FutureWarning,
)

HANLP_MODEL = "OPEN_TOK_POS_NER_SRL_DEP_SDP_CON_ELECTRA_SMALL_ZH"

CTB_TO_CARD_POS: dict[str, set[str]] = {
    "Noun": {"NN", "NR", "NT"},
    "Verb": {"VV", "VC", "VE"},
    "Adj": {"JJ", "VA"},
    "Adv": {"AD"},
    "Prep": {"P"},
    "Num": {"CD", "OD"},
    "Classifier": {"M"},
}

POS_NORMALIZE: dict[str, str] = {
    "Name": "Noun",
    "Proper noun": "Noun",
    "Proper Noun": "Noun",
    "proper-noun": "Noun",
}

class HanLPPipeline(Protocol):
    """Callable subset of the HanLP pipeline used by corpus filtering."""

    def __call__(
        self,
        sentences: list[str],
        *,
        tasks: list[str],
    ) -> dict[str, list[list[str]]]: ...


_hanlp_pipeline: HanLPPipeline | Literal[False] | None = None
_hanlp_lock = threading.RLock()


@dataclass(frozen=True)
class TermMatch:
    """How HanLP matched a term inside a sentence."""

    tag: str
    mode: str
    token: str


def card_pos_to_ctb(card_pos: str) -> set[str]:
    """Return CTB POS tags compatible with an Anki card POS label."""
    normalized = POS_NORMALIZE.get(card_pos, card_pos)
    return CTB_TO_CARD_POS.get(normalized, set())


def get_hanlp() -> HanLPPipeline | None:
    """Return the cached HanLP pipeline, loading it on first use."""
    global _hanlp_pipeline
    with _hanlp_lock:
        if _hanlp_pipeline is False:
            return None
        if _hanlp_pipeline is not None:
            return _hanlp_pipeline
        try:
            import hanlp

            print("Loading HanLP model (downloads on first run)...")
            _hanlp_pipeline = hanlp.load(
                getattr(hanlp.pretrained.mtl, HANLP_MODEL),
                devices=-1,
            )
            print("HanLP model loaded.")
        except ImportError:
            print("  [hanlp] not installed: pip install hanlp")
            _hanlp_pipeline = False
        except Exception as exc:
            print(f"  [hanlp] failed to load model: {exc}")
            _hanlp_pipeline = False
        if _hanlp_pipeline is False:
            return None
        return _hanlp_pipeline


def pos_tag_sentence(sentence: str) -> list[tuple[str, str]]:
    """Return HanLP token/POS pairs for a sentence."""
    pipeline = get_hanlp()
    if pipeline is None:
        return []
    try:
        result = pipeline([sentence], tasks=["tok", "pos"])
        return list(
            zip(
                result["tok"][0],
                result["pos"][0],
                strict=False,
            )
        )
    except Exception as exc:
        print(f"  [hanlp] tagging failed: {exc}")
        return []


def find_term_match(
    tagged: list[tuple[str, str]],
    term: str,
    *,
    allow_compound: bool = False,
) -> TermMatch | None:
    """Return a strict HanLP token match for the term, optionally allowing compounds."""
    tokens = [token for token, _ in tagged]
    tags = [tag for _, tag in tagged]

    for index, token in enumerate(tokens):
        if token == term:
            return TermMatch(tag=tags[index], mode="exact", token=token)

    multi_token = _find_multi_token_match(tokens, tags, term)
    if multi_token is not None:
        return multi_token

    if not allow_compound:
        return None
    for index, token in enumerate(tokens):
        if token.startswith(term) and len(token) > len(term):
            return TermMatch(tag=tags[index], mode="prefix-compound", token=token)
        if term in token and token != term:
            return TermMatch(tag=tags[index], mode="infix-compound", token=token)

    return None


def _find_multi_token_match(tokens: list[str], tags: list[str], term: str) -> TermMatch | None:
    """Return a match when adjacent HanLP tokens combine exactly to the term."""
    for length in range(2, min(len(term) + 1, len(tokens) + 1)):
        for start in range(len(tokens) - length + 1):
            token_text = "".join(tokens[start:start + length])
            if token_text == term:
                return TermMatch(tag=tags[start], mode="multi-token", token=token_text)
    return None


def sentence_has_valid_term(
    sentence: str,
    term: str,
    *,
    card_pos: str | None = None,
    allow_prefix_compound: bool = False,
    tagger: Callable[[str], list[tuple[str, str]]] | None = None,
) -> bool:
    """Return whether HanLP sees the term as a valid token for the requested POS."""
    tagged = (tagger or pos_tag_sentence)(sentence)
    if not tagged:
        return term in sentence

    match = find_term_match(tagged, term, allow_compound=allow_prefix_compound)
    if match is None:
        return False

    expected = card_pos_to_ctb(card_pos or "")
    return not expected or match.tag in expected
