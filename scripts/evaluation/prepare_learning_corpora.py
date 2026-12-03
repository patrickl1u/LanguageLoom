"""Build the manual Chinese learning index from hash-pinned local downloads.

No downloads, model calls or shared corpus-release changes occur here. Bot
bundles accept distributable sources only; all four readers can be evaluated
in a research bundle, which the bot loader rejects.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator
import hashlib
import json
from pathlib import Path

from anki_builder_app.content.learning_corpora.adapters import read_annotated, read_c3, read_cft, read_hsk19
from anki_builder_app.content.learning_corpora.index import LearningCorpusIndex, build_index
from anki_builder_app.content.learning_corpora.models import LearningSentence, SOURCE_BY_ID

INPUTS = {
    "hsk19": (("hsk19.zip", "bf350c9eaf3c0468b0346be9c7085253456ee6a24198a172aef380f0cc9b710c"),),
    "hsk-annotated": (("hsk-sentences.csv", "1bcfecfcf0f1cee3f61c6dc69e8aa65c32d205aa357df02df9b39f5fb89e64ba"),),
    "cft": (("cft-cft.zip", "03e630a48fd1ed5d90fb222c0a9e7fb362c9a8f73a63ba5052a5cc2f5757a48d"),),
    "c3": (
        ("c3-c3-d-train.json", "baf81f327dee84c6f451c9a4dd662e6193c67473b8791ffb72cce75cdb528f20"),
        ("c3-c3-m-train.json", "4c84a534f1eec2c72e5f60f0c044cc39e2e42a88df01134e677e03217472d6af"),
    ),
}
READERS = {"hsk19": read_hsk19, "hsk-annotated": read_annotated, "cft": read_cft, "c3": read_c3}


def prepare(input_dir: Path, sources: tuple[str, ...], *, purpose: str) -> bytes:
    if not sources or len(sources) != len(set(sources)):
        raise ValueError("choose distinct learning sources")
    inputs: dict[str, str] = {}
    for source in sources:
        policy = SOURCE_BY_ID[source]
        if purpose == "bot" and not policy.bot_distribution:
            raise ValueError(f"{source} is not cleared for bot distribution: {policy.license}")
        for name, expected in INPUTS[source]:
            actual = hashlib.sha256((input_dir / name).read_bytes()).hexdigest()
            if actual != expected:
                raise ValueError(f"input hash mismatch: {name}")
            inputs[name] = actual

    def records() -> Iterator[LearningSentence]:
        for source in sources:
            for name, _digest in INPUTS[source]:
                yield from READERS[source](input_dir / name)

    return build_index(records(), purpose=purpose, inputs=inputs)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--sources", nargs="+", choices=tuple(INPUTS), required=True)
    parser.add_argument("--purpose", choices=("bot", "research"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    payload = prepare(args.input_dir, tuple(args.sources), purpose=args.purpose)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(payload)
    index = LearningCorpusIndex(payload, purpose=args.purpose)
    try:
        manifest = {"sha256": hashlib.sha256(payload).hexdigest(), "manifest": index.manifest}
        args.output.with_name(args.output.name.removesuffix(".sqlite3.gz") + ".manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
    finally:
        index.close()
    print(f"Learning corpus bundle purpose={args.purpose} sources={','.join(args.sources)} bytes={len(payload)} sha256={manifest['sha256']}")


if __name__ == "__main__":
    main()
