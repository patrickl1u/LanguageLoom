"""Real temporary indexes and deterministic external HanLP fixtures."""

from pathlib import Path

from anki_builder_app.content.corpora.index import build_index
from anki_builder_app.content.corpora.store import CorpusStore, InstalledCorpus


def corpus_index(root: Path, corpora: dict[str, list[tuple[str, str]]]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    store = CorpusStore(root)
    installed = {}
    for key, rows in corpora.items():
        zh = root / f"{key}.zh"
        en = root / f"{key}.en"
        zh.write_text("\n".join(x[0] for x in rows), encoding="utf-8")
        en.write_text("\n".join(x[1] for x in rows), encoding="utf-8")
        installed[key] = InstalledCorpus(
            key, key, str(zh), str(en), 1, f"fixture:{key}"
        )
    store.save_manifest(installed)
    return build_index(store)


class TaggedTarget:
    def __init__(self, term: str):
        self.term = term

    def __call__(self, sentences, *, tasks):
        tokens = []
        for sentence in sentences:
            if "水果汁" in sentence:
                tokens.append([sentence])
            else:
                before, _, after = sentence.partition(self.term)
                tokens.append([before, self.term, after])
        return {"tok": tokens, "pos": [["VV"] * len(row) for row in tokens]}
