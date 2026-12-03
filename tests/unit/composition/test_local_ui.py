"""Isolated settings retain canonical values without optional synthesis imports."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.composition.local_ui import demo_settings
from anki_builder_app.study_profiles.models import StudyProfileContext


class SettingsBootstrapTests(unittest.TestCase):
    def test_demo_restart_retains_profile_preferences(self):
        with TemporaryDirectory() as directory:
            binding = demo_settings(Path(directory))
            context = StudyProfileContext(user_id=1, profile_id='local-demo-chinese')
            initial = binding.service.for_owner(context)[1]
            saved = binding.service.save(context, expected=initial, voice_id=initial.voice_id,
                                         example_difficulty='advanced', chinese_display='traditional')
            restarted = demo_settings(Path(directory))
            self.assertEqual(restarted.service.for_owner(context)[1], saved)

    def test_settings_metadata_does_not_load_optional_tts_provider(self):
        result = subprocess.run([sys.executable, '-c', '''
import sys
from anki_builder_app.composition.local_ui import demo_settings
assert 'edge_tts' not in sys.modules
assert 'torch' not in sys.modules
'''], capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
