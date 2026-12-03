"""Real configuration, persistence, content preparation and command composition."""

import asyncio
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from dishka import Provider, Scope, provide

from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.content.auto_split.models import AutoSplitLinguisticAnalysis, AutoSplitLinguisticToken
from anki_builder_app.content.auto_split.policy_release import INITIAL_AUTO_SPLIT_POLICY_RELEASE as RELEASE
from anki_builder_app.content.auto_split.ports import AutoSplitLinguisticAnalyzer
from anki_builder_app.content.learning_corpora.index import LearningCorpusIndex, build_index
from anki_builder_app.content.learning_corpora.models import LearningSentence
from anki_builder_app.interfaces.discord.bot import main, prepare_bot
from anki_builder_app.observability.startup import StartupDiagnostics
from anki_builder_app.users.database import RuntimeDatabase
from tests.helpers.discord_startup import StartupExternalServices, configuration_values


class Analyzer:
    identity = RELEASE.hanlp_analyzer_identity

    def prepare(self, *, deadline_monotonic):
        pass

    def analyze(self, sentence, *, deadline_monotonic):
        return AutoSplitLinguisticAnalysis(self.identity, (AutoSplitLinguisticToken(sentence, "VV", 0, len(sentence)),))


class Models(Provider):
    @provide(scope=Scope.APP, override=True)
    def analyzer(self) -> AutoSplitLinguisticAnalyzer:
        return Analyzer()


class MissingCorpus(Provider):
    @provide(scope=Scope.APP, override=True)
    def index(self) -> LearningCorpusIndex:
        raise FileNotFoundError("must-not-publish-user-content")


def pipeline(sentences, *, tasks, part_of_speech="VV"):
    tokens, tags = [], []
    for sentence in sentences:
        before, word, after = sentence.partition("学习")
        tokens.append([before, word, after] if word else [sentence])
        tags.append(["PN", part_of_speech, "PU"] if word else ["VV"])
    return {"tok": tokens, "pos": tags}


class StartupIntegrationTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.config = load_app_config(values=configuration_values("a" * 40, root=self.root))
        RuntimeDatabase.initialize(self.root / "profiles.sqlite3")
        self.diagnostics = StartupDiagnostics("a" * 40, path=self.root / "failure.json")
        self.output = StringIO()
        self.enterContext(redirect_stdout(self.output))
        self.enterContext(redirect_stderr(self.output))
        self.hanlp = SimpleNamespace(load=lambda *args, **kwargs: pipeline,
                                     pretrained=SimpleNamespace(mtl=SimpleNamespace()))
        setattr(self.hanlp.pretrained.mtl, self.config.tatoeba.hanlp_model, "synthetic-model")
        self.enterContext(patch.dict("sys.modules", {"hanlp": self.hanlp}))
        # Unexpected I/O fails the test. Discord login must never be reached.
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("network forbidden")))

    def start(self, *providers):
        return prepare_bot(self.config, environment_name="production", diagnostics=self.diagnostics,
                           providers=(StartupExternalServices(), Models(), *providers))

    def test_invalid_configuration_reports_baked_source_before_composition(self):
        source = "b" * 40
        self.diagnostics.source_sha = "unknown"
        values = configuration_values(source, root=self.root)
        values["INDEXTTS_SOURCE_REVISION"] = "invalid-revision-with-private-content"
        with (
            patch.dict(os.environ, values, clear=True),
            patch("anki_builder_app.configuration.runtime.load_dotenv"),
            # Keep the real diagnostic recorder on temporary writable storage.
            patch("anki_builder_app.interfaces.discord.bot.StartupDiagnostics", return_value=self.diagnostics),
            self.assertRaises(ValueError),
        ):
            main()
        failure = json.loads((self.root / "failure.json").read_text())
        self.assertEqual(failure["source_sha"], source)
        self.assertEqual(failure["phase"], "configuration")
        self.assertEqual(failure["exception_class"], "ValueError")
        self.assertNotIn("invalid-revision-with-private-content", json.dumps(failure))

    def test_initialization_builds_commands_without_a_learning_bundle(self):
        bot = self.start()
        try:
            self.assertGreater(len(bot.tree.get_commands()), 0)
            self.assertFalse(self.config.discord_runtime.readiness_file.exists())
            self.assertIsNone(self.diagnostics.failure)
        finally:
            asyncio.run(bot.close())

    def configure_bundle(self):
        self.config = replace(self.config, corpus=replace(self.config.corpus, learning_corpus_bundle_dir=self.root))

    def test_missing_assets_reject_startup_with_content_free_phase(self):
        self.configure_bundle()
        with self.assertRaises(FileNotFoundError):
            self.start()
        failure = json.loads((self.root / "failure.json").read_text())
        self.assertEqual(failure["phase"], "learning_corpora")
        self.assertEqual(failure["exception_class"], "FileNotFoundError")
        self.assertNotIn("must-not-publish-user-content", json.dumps(failure))
        self.assertNotIn(str(self.root), json.dumps(failure))

    def test_configured_bundle_loads_and_rejects_a_changed_payload(self):
        self.configure_bundle()
        text = "今天學習中文。"
        record = LearningSentence("cft", text, "Today I study Chinese.", "synthetic:1", text)
        payload = build_index([record], purpose="bot", inputs={})
        payload_path = self.root / "sentences.sqlite3.gz"
        payload_path.write_bytes(payload)
        index = LearningCorpusIndex(payload, purpose="bot")
        self.addCleanup(index.close)
        manifest = {"sha256": hashlib.sha256(payload).hexdigest(), "manifest": index.manifest}
        (self.root / "sentences.manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        bot = self.start()
        try:
            self.assertGreater(len(bot.tree.get_commands()), 0)
        finally:
            asyncio.run(bot.close())

        payload_path.write_bytes(payload + b"invalid")
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.start()
        self.assertEqual(self.diagnostics.failure["phase"], "learning_corpora")

    def test_diagnostic_publication_failure_preserves_original_exception(self):
        self.configure_bundle()
        self.diagnostics.path = self.root / "absent" / "failure.json"
        with self.assertRaises(FileNotFoundError) as failure:
            self.start(MissingCorpus())
        self.assertEqual(str(failure.exception), "must-not-publish-user-content")
