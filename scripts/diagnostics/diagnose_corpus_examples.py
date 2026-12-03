"""Diagnose indexed corpus examples for one word using the app's filters."""

from __future__ import annotations

import argparse
from pathlib import Path

from dotenv import load_dotenv

from scripts import WORKSPACE_ROOT

from anki_builder_app.content.corpora.hanlp_filter import sentence_has_valid_term
from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.content.corpora.index import CorpusSearchSettings, IndexedCorpusSearcher
from anki_builder_app.languages.chinese.script import lookup_variants


DATA_DIR = Path("data")
GENERAL_INDEX = DATA_DIR / "corpora" / "general_index.sqlite3"
LITERARY_INDEX = DATA_DIR / "corpora" / "literary_index.sqlite3"


def main() -> int:
    """Print filtered corpus examples for one word and POS."""
    args = _parse_args()
    _load_env(args.env_file)
    corpus_config = load_app_config().corpus
    search_settings = CorpusSearchSettings(
        candidate_limit=max(1, args.candidate_limit),
        query_timeout_seconds=corpus_config.query_timeout_seconds,
        parallelism=corpus_config.parallelism,
        debug=corpus_config.debug,
    )
    terms = _lookup_terms(args.word)
    print(f"Word: {args.word}")
    print(f"POS: {args.pos or '(none)'}")
    print(f"Lookup terms: {', '.join(terms)}")

    accepted = []
    for index_path, label in _index_paths(args):
        accepted.extend(
            _search_index(
                index_path,
                label,
                terms,
                args.pos,
                args.limit,
                search_settings,
            )
        )

    if not accepted:
        print("No filtered corpus examples found.")
        return 1

    print(f"\nAccepted examples: {len(accepted)}")
    for index, item in enumerate(accepted[: args.limit], start=1):
        print(f"\n{index}. [{item['index_label']}] source={item['source']} term={item['term']}")
        print(item["zh"])
        if item["en"]:
            print(item["en"])
    return 0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Check indexed corpus examples for a word/POS.")
    parser.add_argument("--word", default="勞働", help="Word to search. Defaults to 勞働.")
    parser.add_argument("--pos", default="Noun", help="POS filter. Defaults to Noun.")
    parser.add_argument("--limit", type=int, default=10, help="Accepted examples to print.")
    parser.add_argument("--candidate-limit", type=int, default=50, help="Raw matches per term per index.")
    parser.add_argument(
        "--env-file",
        default=str(WORKSPACE_ROOT / ".env.prod"),
        help="Environment file to load. Defaults to .env.prod.",
    )
    parser.add_argument("--general-index", default=str(WORKSPACE_ROOT / GENERAL_INDEX))
    parser.add_argument("--literary-index", default=str(WORKSPACE_ROOT / LITERARY_INDEX))
    parser.add_argument("--literary-first", action="store_true", help="Search literary index before general.")
    return parser.parse_args()


def _load_env(env_file: str) -> None:
    path = Path(env_file)
    if path.exists():
        load_dotenv(path, override=True)
    load_dotenv(WORKSPACE_ROOT / ".env", override=False)


def _lookup_terms(word: str) -> list[str]:
    return lookup_variants(word)


def _index_paths(args: argparse.Namespace) -> list[tuple[Path, str]]:
    indexes = [
        (Path(args.general_index), "general"),
        (Path(args.literary_index), "literary"),
    ]
    return list(reversed(indexes)) if args.literary_first else indexes


def _search_index(
    index_path: Path,
    index_label: str,
    terms: list[str],
    pos: str,
    limit: int,
    search_settings: CorpusSearchSettings,
) -> list[dict[str, str]]:
    if not index_path.exists():
        print(f"\n{index_label}: missing index {index_path}")
        return []
    print(f"\n{index_label}: {index_path}")
    searcher = IndexedCorpusSearcher(str(index_path), search_settings)
    accepted: list[dict[str, str]] = []
    for term in terms:
        matches = searcher.search(term, limit=search_settings.candidate_limit)
        print(f"  term={term} raw_matches={len(matches)}")
        for match in matches:
            if not sentence_has_valid_term(match.zh, term, card_pos=pos):
                continue
            accepted.append({
                "index_label": index_label,
                "term": term,
                "source": getattr(match, "source", ""),
                "zh": match.zh,
                "en": getattr(match, "en", ""),
            })
            if len(accepted) >= limit:
                return accepted
    return accepted


if __name__ == "__main__":
    raise SystemExit(main())
