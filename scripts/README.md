# Development scripts

Run Python tools from the repository root as modules. Use the target
module's help output to review its inputs before running it.

- Use `python -m scripts.evaluation.prepare_learning_corpora --help` to prepare optional local language data.
- Use `python -m scripts.build_japanese_furigana_index --help` to rebuild the Japanese reading index.
- Tools under `scripts/diagnostics/` and `scripts/evaluation/` support focused content analysis using local fixtures.
- Run `bash scripts/update_container_locks.sh --check` from the root for the portable container locks. Use uv 0.11.23 with the script's `--update` option to regenerate the locks after changing dependency inputs.

Use disposable Anki profiles when testing maintenance tools that write to a
collection. See the [development setup](../docs/development/setup.md).
