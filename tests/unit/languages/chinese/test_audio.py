"""Selected Edge voices never mutate the shared Chinese pipeline."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock

from anki_builder_app.audio.cache import AudioCache
from anki_builder_app.audio.chinese.pipeline import ChineseAudioPipeline, ChineseTtsSettings
from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.audio.models import AudioRequest, AudioRole
from anki_builder_app.audio.service import AudioService
from anki_builder_app.audio.voices import CHINESE_INDEX_VOICE, CHINESE_VOICES
from anki_builder_app.languages.chinese.audio import ChineseAudioAdapter
from anki_builder_app.languages.registry import LanguageRegistry
from anki_builder_app.libs.tts.edge_tts import EdgeTtsError
from anki_builder_app.libs.tts.priority import TtsPriority
from anki_builder_app.external.calls import ExternalCallFailureKind


class ChineseAudioAdapterTests(unittest.TestCase):
    def test_adapter_version_tracks_emotion_aware_cache_contract(self) -> None:
        self.assertEqual(ChineseAudioAdapter.version, "3")

    def test_adapter_routes_each_role_to_injected_pipeline(self) -> None:
        pipeline = Mock()
        pipeline.synthesize_audio.return_value = ("[sound:word.mp3]", Path("word.mp3"))
        pipeline.synthesize_sentence.return_value = (
            "[sound:sentence.mp3]",
            Path("sentence.mp3"),
        )
        pipeline.synthesize_raw.return_value = ("[sound:raw.mp3]", Path("raw.mp3"))
        adapter = ChineseAudioAdapter(pipeline)

        word = adapter.synthesize(
            AudioRequest(
                language_id="zh",
                role=AudioRole.WORD,
                term="word",
                reading="reading",
                output_dir="words",
                force_refresh=True,
                deadline_monotonic=123.0,
            )
        )
        sentence = adapter.synthesize(
            AudioRequest(
                language_id="zh",
                role=AudioRole.SENTENCE,
                text="sentence",
                term="word",
                reading="reading",
                output_dir="sentences",
                deadline_monotonic=456.0,
            )
        )
        raw = adapter.synthesize(
            AudioRequest(
                language_id="zh",
                role=AudioRole.RAW,
                text="raw",
                output_dir="raw",
                deadline_monotonic=789.0,
            )
        )

        self.assertEqual(word.path, Path("word.mp3"))
        self.assertEqual(sentence.path, Path("sentence.mp3"))
        self.assertEqual(raw.path, Path("raw.mp3"))
        pipeline.synthesize_audio.assert_called_once_with(
            trad="word",
            pinyin="reading",
            output_dir="words",
            force_refresh=True,
            deadline_monotonic=123.0,
            priority=TtsPriority.INTERACTIVE,
            strict_voice=False,
        )
        pipeline.synthesize_sentence.assert_called_once_with(
            sentence="sentence",
            term="word",
            pinyin="reading",
            output_dir="sentences",
            force_refresh=False,
            deadline_monotonic=456.0,
            priority=TtsPriority.INTERACTIVE,
            strict_voice=False,
        )
        pipeline.synthesize_raw.assert_called_once_with(
            text="raw",
            output_dir="raw",
            deadline_monotonic=789.0,
            priority=TtsPriority.INTERACTIVE,
            strict_voice=False,
        )

    def test_adapter_requires_pipeline(self) -> None:
        with self.assertRaises(TypeError):
            ChineseAudioAdapter()



class ChineseVoiceRoutingTests(unittest.TestCase):
    def test_strict_voice_requires_a_snapshot_and_never_falls_back(self):
        index = Mock()
        index.cache_identity.return_value = "indextts-provenance"
        index.synthesize_to_mp3.return_value = False
        edge = Mock()
        adapter = ChineseAudioAdapter(ChineseAudioPipeline(
            index, edge, ChineseTtsSettings(True, True, "fallback", None), AudioCache(),
        ))
        with self.assertRaisesRegex(ValueError, "explicit preset"):
            adapter.synthesize(AudioRequest(
                language_id="zh", role=AudioRole.WORD, term="你好", strict_voice=True,
            ))
        with TemporaryDirectory() as directory:
            result = adapter.synthesize(AudioRequest(
                language_id="zh", role=AudioRole.WORD, term="你好", reading="ni3 hao3",
                preset=CHINESE_INDEX_VOICE, output_dir=directory,
                priority=TtsPriority.BACKGROUND, strict_voice=True,
            ))
        self.assertIsNone(result.path)
        self.assertEqual(result.sound_field, "")
        edge.synthesize_to_mp3.assert_not_called()
        self.assertEqual(index.synthesize_to_mp3.call_args.kwargs["priority"], TtsPriority.BACKGROUND)
        self.assertFalse(index.synthesize_to_mp3.call_args.kwargs["edge_fallback_enabled"])

    def test_two_users_same_text_different_voices_and_all_roles(self):
        index = Mock()
        edge = _Edge(threading.Barrier(2))
        adapter = ChineseAudioAdapter(ChineseAudioPipeline(
            index, edge, ChineseTtsSettings(False, False, "zh-TW-HsiaoChenNeural", None), AudioCache(),
        ))
        service = AudioService(LanguageRegistry({"zh": adapter}))
        with TemporaryDirectory() as directory:
            facades = [AudioSynthesisFacade(service, "zh", preset=preset) for preset in CHINESE_VOICES[:2]]

            def synthesize(facade):
                return (
                    facade.synthesize_word("你好", output_dir=directory),
                    facade.synthesize_sentence("你好", "", "", directory),
                    facade.synthesize_raw("你好", output_dir=directory),
                )

            with ThreadPoolExecutor(max_workers=2) as executor:
                first, second = list(executor.map(synthesize, facades))
            self.assertEqual(len({item[1] for item in first + second}), 6)
            for preset, result in zip(CHINESE_VOICES[:2], (first, second), strict=True):
                for _tag, path in result:
                    self.assertEqual(path.read_text(), preset.settings.voice)
            # Once cached, neither engine is needed, for any role or user.
            edge.barrier = None
            edge.fail = True
            self.assertEqual(synthesize(facades[0]), first)
            self.assertEqual(synthesize(facades[1]), second)
        self.assertEqual(index.mock_calls, [])

    def test_explicit_edge_failure_never_switches_to_index(self):
        index = Mock()
        edge = _Edge()
        edge.fail = True
        adapter = ChineseAudioAdapter(ChineseAudioPipeline(
            index, edge, ChineseTtsSettings(True, True, "fallback", None), AudioCache(),
        ))
        with TemporaryDirectory() as directory, self.assertLogs(level="WARNING"):
            result = adapter.synthesize(AudioRequest(
                language_id="zh", role=AudioRole.SENTENCE, text="你好",
                preset=CHINESE_VOICES[0], output_dir=directory,
            ))
        self.assertIsNone(result.path)
        self.assertEqual(index.mock_calls, [])


class _Edge:
    def __init__(self, barrier=None):
        self.barrier = barrier
        self.fail = False

    def synthesize_to_mp3(self, text, output_path: Path, *, voice, **kwargs):
        if self.fail:
            raise EdgeTtsError(
                provider_id="edge_tts", operation="synthesize",
                kind=ExternalCallFailureKind.UNAVAILABLE, message="unavailable", retryable=True,
            )
        if self.barrier:
            self.barrier.wait(timeout=5)
        output_path.write_text(voice)
