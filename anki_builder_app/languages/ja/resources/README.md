# Japanese reading alignment data

`furigana.sqlite3` derives from Doublevil's
[JmdictFurigana 2.3.1+2026-09-25](https://github.com/Doublevil/JmdictFurigana/releases/tag/2.3.1%2B2026-09-25).
JmdictFurigana builds on JMdict, copyright James William Breen and the
Electronic Dictionary Research and Development Group. We acknowledge both
projects; neither endorses this application.

The derived index is distributed under **CC BY-SA 4.0**, separately from the
application's code licence. See the included [upstream documentation](JmdictFurigana-README.md),
[EDRDG licence statement](EDRDG-LICENCE.html), and [licence code](CC-BY-SA-4.0.txt).
Source documentation: https://www.edrdg.org/wiki/index.php/JMdict-EDICT_Dictionary_Project.

Changes to upstream data: normalize katakana readings to hiragana, validate
complete written/reading reconstruction, discard conflicting or invalid
alignments, and store unique exact `(word, reading)` pairs in sorted SQLite
order. Grouped readings remain grouped. This is reading evidence, not a
sentence tokenizer or a spelling authority.

## Reproduce or update

Download the release's `JmdictFurigana.json` to a local file. The builder verifies
its pinned SHA-256 before creating either artifact; it refuses an existing output.
Run from the repository root with this checkout's Python 3.11 environment:

```bash
.venv/bin/python -m scripts.build_japanese_furigana_index \
  --source /tmp/JmdictFurigana.json \
  --output /tmp/furigana.sqlite3 --manifest /tmp/furigana.json
```

Compare both outputs with the tracked artifacts before replacement. Identical
input and SQLite version produce identical bytes; differing SQLite versions can
require a reviewed index checksum update. The manifest records source and index
checksums, release version, and retained/excluded pair counts. The runtime verifies
the packaged checksum once, opens the index read-only, and falls back to known
whole-word readings when alignment is absent or unavailable. It never downloads
or modifies data.

Review upstream monthly releases when maintaining Japanese dictionary data.
Update the pinned version, URL and checksum together, regenerate both artifacts,
refresh these licence/documentation copies when needed, and run the builder,
reading, translation presenter and DI owner tests before publishing.
