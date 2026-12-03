# Optional manual learning corpus

Prepare this optional Chinese sentence index from local inputs you are
authorized to use. The application verifies the compressed SQLite file and
its manifest before accepting it. The source distribution does not carry the
prepared data. Keep source attribution with the artifacts you generate.

| Source | Attribution and version | Published terms |
| --- | --- | --- |
| [HSK1–9 teaching texts](https://data.mendeley.com/datasets/mmch43zw7y/1) | 思卫 李, version 1, DOI 10.17632/mmch43zw7y.1; original textbook path retained per sentence | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) as listed by the dataset publisher. This describes the dataset's published license; it does not establish additional rights in the underlying textbooks. |
| [HSK Annotated Corpus](https://github.com/Roxaleen/hsk-annotated-corpus/tree/dd6bc245038fdb0c93f7a29e380be15be671848b) | Roxaleen; pinned CSV row and upstream Tatoeba/Kaikki/Leipzig origin | No repository license found. Additional public-bot permission confirmed by the project owner on 14 October 2026; this does not assert a general upstream license. |
| [Children's Fairy Tale](https://github.com/ymcui/Chinese-Cloze-RC/tree/6528947e62d6dce6f36a0552235ed4f9ea7d04da) | Yiming Cui et al., Chinese-Cloze-RC; pinned revision and original passage location | [CC BY-SA 4.0](CC-BY-SA-4.0.txt). Derived CFT sentence data remains under these terms. |
| [C3](https://github.com/nlpdata/c3/tree/1f41682ebb684d63afe7c583c8f38e137fc8a826) | Kai Sun et al.; dialogue/mixed training passages, passage ID and turn | Published license is non-commercial research only. Additional public-bot permission confirmed by the project owner on 14 October 2026; it does not relicense C3 for unrelated uses. |

Use a local input directory and choose the sources applicable to your use. This
example prepares a bot-purpose bundle for the CFT source.

```bash
.venv/bin/python -m scripts.evaluation.prepare_learning_corpora \
  --input-dir data/learning-inputs --sources cft --purpose bot \
  --output data/learning-bundle/sentences.sqlite3.gz
```

Set `LEARNING_CORPUS_BUNDLE_DIR=data/learning-bundle`
to load this bundle with its generated manifest. The builder checks input
hashes and the runtime checks the bundle digest, schema, purpose, and
manifest. Check the terms for each source before sharing derived artifacts.

See the [beginner example architecture](../../../../docs/architecture/beginner-examples.md).
