"""Preview snapshots own cleanup without owning the synthesis cache."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from anki_builder_app.deck_content.workflows.editing.media import (
    discard_preview_audio, own_preview_audio,
)
from anki_builder_app.deck_content.workflows.editing.models import EditMediaUnavailableError


class PreviewMediaTests(unittest.TestCase):
    def test_concurrent_snapshots_keep_filename_and_never_delete_shared_cache(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "cached.mp3"
            source.write_bytes(b"unchanged provider audio")
            with ThreadPoolExecutor(max_workers=2) as executor:
                copies = list(executor.map(
                    lambda _: own_preview_audio(source, "[sound:cached.mp3]", root), range(2),
                ))
            self.assertNotEqual(*copies)
            discard_preview_audio(copies[0], root)
            discard_preview_audio(source, root)
            self.assertEqual(copies[1].read_bytes(), source.read_bytes())
            self.assertEqual(copies[1].name, source.name)
            discard_preview_audio(copies[1], root, protected_paths=(copies[1],))
            self.assertTrue(copies[1].exists())
            discard_preview_audio(copies[1], root)
            discard_preview_audio(copies[1], root)
            self.assertEqual(list((root / ".audio-previews").iterdir()), [])

    def test_failed_copy_cleans_owned_directory_without_touching_source(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "cached.mp3"
            source.write_bytes(b"audio")
            with patch("shutil.copyfile", side_effect=OSError("disk full")), self.assertRaises(EditMediaUnavailableError):
                own_preview_audio(source, "[sound:cached.mp3]", root)
            self.assertEqual(source.read_bytes(), b"audio")
            self.assertEqual(list((root / ".audio-previews").iterdir()), [])
            with self.assertRaises(EditMediaUnavailableError):
                own_preview_audio(source, "[sound:wrong.mp3]", root)
            with self.assertRaises(EditMediaUnavailableError):
                own_preview_audio(source, "[sound:cached.mp3]", root / "other")
