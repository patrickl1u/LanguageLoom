"""Tests for the configured Tatoeba/HanLP source."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from anki_builder_app.content.examples import hanlp_tatoeba
from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind
from anki_builder_app.external.http import ExternalHttpResponse


class HanLPTatoebaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.settings = hanlp_tatoeba.TatoebaSettings(
            result_cache_path=root / "result.json",
            sentence_cache_path=root / "sentences.json",
            api_url="https://example.invalid/tatoeba",
            request_delay_seconds=0.5,
            request_timeout_seconds=7.0,
            max_sentences=20,
            max_tag_attempts=10,
            hanlp_model="TEST_MODEL",
        )
        self.http_client = Mock()
        self.source = hanlp_tatoeba.TatoebaExampleSource(self.settings, self.http_client)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_settings_and_source_require_explicit_valid_configuration(self) -> None:
        with self.assertRaises(TypeError):
            hanlp_tatoeba.TatoebaExampleSource(self.settings)  # type: ignore[call-arg]
        invalid = dict(
            result_cache_path=Path("result"),
            sentence_cache_path=Path("sentences"),
            api_url="url",
            request_delay_seconds=0.0,
            request_timeout_seconds=1.0,
            max_sentences=1,
            max_tag_attempts=1,
            hanlp_model="model",
        )
        for field, value in [
            ("api_url", ""),
            ("request_delay_seconds", -1.0),
            ("request_timeout_seconds", 0.0),
            ("max_sentences", 0),
            ("max_tag_attempts", 0),
            ("hanlp_model", ""),
        ]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                hanlp_tatoeba.TatoebaSettings(**(invalid | {field: value}))

    def test_pos_mapping_keys_and_token_matching(self) -> None:
        self.assertEqual(hanlp_tatoeba.card_pos_to_ctb("Name"), {"NN", "NR", "NT"})
        self.assertEqual(hanlp_tatoeba.card_pos_to_ctb("Verb"), {"VV", "VC", "VE"})
        self.assertEqual(hanlp_tatoeba.card_pos_to_ctb("Unknown"), set())
        self.assertEqual(
            hanlp_tatoeba.result_cache_key(
                "term",
                "Verb",
                cache_scope=" profile ",
                language_code="cmn",
            ),
            "profile||source:tatoeba||language:cmn||term:term||pos:Verb",
        )
        self.assertEqual(
            hanlp_tatoeba.sentence_cache_key(
                "term",
                cache_scope="profile",
                language_code="jpn",
            ),
            "profile||source:tatoeba_sentences||language:jpn||term:term",
        )
        with self.assertRaisesRegex(ValueError, "cache_scope"):
            hanlp_tatoeba.sentence_cache_key(
                "term",
                cache_scope=" ",
                language_code="cmn",
            )
        with self.assertRaisesRegex(ValueError, "language_code"):
            hanlp_tatoeba.sentence_cache_key(
                "term",
                cache_scope="profile",
                language_code=" ",
            )
        self.assertEqual(hanlp_tatoeba.token_pos_in_sentence([("認同", "VV")], "認同"), "VV")
        self.assertEqual(hanlp_tatoeba.token_pos_in_sentence([("認", "VV"), ("同", "VV")], "認同"), "VV")
        self.assertEqual(hanlp_tatoeba.token_pos_in_sentence([("腳踏實地", "VA")], "踏實"), "VA")
        self.assertIsNone(hanlp_tatoeba.token_pos_in_sentence([("關鍵", "NN")], "認同"))

    def test_prewarm_exercises_hanlp_without_tatoeba_or_cache_io(self) -> None:
        pipeline = Mock(
            return_value={"tok": [["\u6211", "\u5728", "\u94f6\u884c", "\u5de5\u4f5c"]], "pos": [["PN", "P", "NN", "VV"]]}
        )
        with patch.object(self.source, "_get_hanlp", return_value=pipeline):
            self.source.prewarm_hanlp("\u6211\u5728\u94f6\u884c\u5de5\u4f5c\u3002")

        pipeline.assert_called_once_with(
            ["\u6211\u5728\u94f6\u884c\u5de5\u4f5c\u3002"], tasks=["tok", "pos"]
        )
        self.http_client.execute.assert_not_called()
        self.assertFalse(self.settings.result_cache_path.exists())
        self.assertFalse(self.settings.sentence_cache_path.exists())

    def test_prewarm_fails_for_empty_probe_or_unavailable_pipeline(self) -> None:
        with self.assertRaisesRegex(ValueError, "probe"):
            self.source.prewarm_hanlp(" ")
        with (
            patch.object(self.source, "_get_hanlp", return_value=None),
            self.assertRaisesRegex(RuntimeError, "startup probe"),
        ):
            self.source.prewarm_hanlp("\u6211\u5728\u94f6\u884c\u5de5\u4f5c\u3002")

    def test_fetch_sentences_reads_persistent_cache_and_returns_copies(self) -> None:
        key = hanlp_tatoeba.sentence_cache_key(
            "關鍵",
            cache_scope="scope",
            language_code="cmn",
        )
        self.settings.sentence_cache_path.write_text(
            json.dumps({key: [{"text": "這是關鍵時刻。", "translation": "This is key."}]}),
            encoding="utf-8",
        )
        first = self.source.fetch_sentences(
            "關鍵",
            cache_scope="scope",
            language_code="cmn",
        )
        first[0]["text"] = "changed"
        second = self.source.fetch_sentences(
            "關鍵",
            cache_scope="scope",
            language_code="cmn",
        )
        self.assertEqual(second[0]["text"], "這是關鍵時刻。")

    def test_malformed_cache_files_recover_without_shared_state(self) -> None:
        self.settings.result_cache_path.write_text("{bad", encoding="utf-8")
        self.settings.sentence_cache_path.write_text(
            json.dumps({"valid": [{"text": "sentence"}, "bad"], "bad": "not-a-list"}),
            encoding="utf-8",
        )

        self.assertEqual(self.source._result_cache.snapshot(), {})
        self.assertEqual(
            self.source._sentence_cache.snapshot(),
            {"valid": [{"text": "sentence", "translation": ""}]},
        )

    def test_fetch_sentences_parses_response_and_writes_atomic_cache(self) -> None:
        data = {
            "data": [
                {"text": "關鍵", "translations": []},
                {"text": "這句沒有目標詞。", "translations": []},
                {
                    "text": "這是關鍵時刻。",
                    "translations": [{"lang": "eng", "text": "This is the key moment."}],
                },
                {
                    "text": "他抓住了關鍵問題。",
                    "translations": [[{"lang": "eng", "text": "He found the key problem."}]],
                },
            ]
        }
        with patch.object(self.source, "_tatoeba_get", return_value=data) as get:
            result = self.source.fetch_sentences(
                "關鍵",
                cache_scope="scope",
                language_code="cmn",
            )

        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["translation"], "This is the key moment.")
        get.assert_called_once()
        persisted = json.loads(self.settings.sentence_cache_path.read_text(encoding="utf-8"))
        self.assertEqual(next(iter(persisted.values())), result)
        self.assertEqual(list(self.settings.sentence_cache_path.parent.glob("*.tmp")), [])

    def test_fetch_sentences_handles_blank_and_does_not_cache_remote_failure(self) -> None:
        self.assertEqual(
            self.source.fetch_sentences(
                " ",
                cache_scope="scope",
                language_code="cmn",
            ),
            [],
        )
        error = ExternalCallError(
            provider_id="tatoeba",
            operation="sentence_lookup",
            kind=ExternalCallFailureKind.UNAVAILABLE,
            message="offline",
            retryable=True,
        )
        with patch.object(self.source, "_tatoeba_get", side_effect=error) as get:
            with self.assertRaises(ExternalCallError):
                self.source.fetch_sentences(
                    "關鍵",
                    cache_scope="scope",
                    language_code="cmn",
                )
            with self.assertRaises(ExternalCallError):
                self.source.fetch_sentences(
                    "關鍵",
                    cache_scope="scope",
                    language_code="cmn",
                )
        self.assertEqual(get.call_count, 2)
        self.assertFalse(self.settings.sentence_cache_path.exists())

    def test_tatoeba_get_rate_limits_and_uses_configured_transport(self) -> None:
        self.http_client.execute.return_value = _response({"data": []})
        self.source._last_request = 0.8
        with (
            patch.object(hanlp_tatoeba.time, "perf_counter", side_effect=[1.0, 1.4]),
            patch.object(hanlp_tatoeba.time, "sleep") as sleep,
        ):
            self.assertEqual(self.source._tatoeba_get({"q": "term"}), {"data": []})
        sleep.assert_called_once()
        self.assertAlmostEqual(sleep.call_args.args[0], 0.3)
        self.http_client.execute.assert_called_once()
        request = self.http_client.execute.call_args.args[0]
        self.assertEqual(request.provider_id, "tatoeba")
        self.assertEqual(request.operation, "sentence_lookup")
        self.assertEqual(request.url, "https://example.invalid/tatoeba")
        self.assertEqual(request.params, {"q": "term"})
        self.assertEqual(request.timeout_seconds, 7.0)
        self.assertEqual(self.source._last_request, 1.4)

    def test_tatoeba_get_rejects_invalid_response_envelopes(self) -> None:
        for payload in ([], None):
            with self.subTest(payload=payload):
                self.http_client.execute.return_value = _response(payload)
                with self.assertRaises(ExternalCallError) as raised:
                    self.source._tatoeba_get({"q": "term"})
                self.assertEqual(raised.exception.kind, ExternalCallFailureKind.INVALID_RESPONSE)

        self.http_client.execute.return_value = ExternalHttpResponse(
            status_code=200,
            body=b"bad json",
            encoding="utf-8",
            headers=(),
        )
        with self.assertRaises(ExternalCallError) as raised:
            self.source._tatoeba_get({"q": "term"})
        self.assertEqual(raised.exception.kind, ExternalCallFailureKind.INVALID_RESPONSE)

    def test_hanlp_load_failure_success_and_tagging_are_instance_owned(self) -> None:
        with patch.dict(sys.modules, {"hanlp": None}), patch("builtins.print"):
            self.assertIsNone(self.source._get_hanlp())
        self.assertFalse(self.source._hanlp_pipeline)

        source = hanlp_tatoeba.TatoebaExampleSource(self.settings, Mock())
        pipeline = Mock(return_value={"tok": [["認同"]], "pos": [["VV"]]})
        fake_hanlp = SimpleNamespace(
            pretrained=SimpleNamespace(mtl=SimpleNamespace(TEST_MODEL="model-id")),
            load=Mock(return_value=pipeline),
        )
        with patch.dict(sys.modules, {"hanlp": fake_hanlp}), patch("builtins.print"):
            self.assertIs(source._get_hanlp(), pipeline)
            self.assertEqual(source.pos_tag_sentence("我認同。"), [("認同", "VV")])
        fake_hanlp.load.assert_called_once_with("model-id", devices=-1)
        pipeline.side_effect = RuntimeError("tag failed")
        with patch("builtins.print"):
            self.assertEqual(source.pos_tag_sentence("我認同。"), [])

    def test_fetch_best_example_uses_result_cache_without_sentence_lookup(self) -> None:
        key = hanlp_tatoeba.result_cache_key(
            "關鍵",
            "Noun",
            cache_scope="scope",
            language_code="cmn",
        )
        self.settings.result_cache_path.write_text(
            json.dumps({key: {"text": "關鍵是什麼？", "translation": "What is key?"}}),
            encoding="utf-8",
        )
        with patch.object(self.source, "fetch_sentences") as fetch, patch("builtins.print"):
            result = self.source.fetch_best_example(
                "關鍵",
                "Noun",
                cache_scope="scope",
                language_code="cmn",
            )
        self.assertEqual(result, {"text": "關鍵是什麼？", "translation": "What is key?"})
        fetch.assert_not_called()

    def test_fetch_best_example_uses_simplified_fallback_without_hanlp(self) -> None:
        converters = [
            SimpleNamespace(convert=lambda text: "關键" if text == "關鍵" else text),
            SimpleNamespace(convert=lambda text: text.replace("關键", "關鍵")),
        ]
        with (
            patch.object(self.source, "fetch_sentences", side_effect=[[], [{"text": "这是關键时刻。", "translation": "key"}]]),
            patch.object(hanlp_tatoeba, "cc_t2s", converters[0]),
            patch.object(hanlp_tatoeba, "cc_s2t", converters[1]),
            patch.object(self.source, "_get_hanlp", return_value=None),
            patch("builtins.print"),
        ):
            result = self.source.fetch_best_example(
                "關鍵",
                "Adj",
                cache_scope="scope",
                language_code="cmn",
            )
        self.assertEqual(result, {"text": "这是關鍵时刻。", "translation": "key"})

    def test_fetch_best_example_uses_japanese_source_without_chinese_processing(self) -> None:
        sentence = {
            "text": "\u6c34\u5206\u3092\u3053\u307e\u3081\u306b\u88dc\u7d66\u3059\u308b\u3002",
            "translations": [
                {"lang": "eng", "text": "Hydrate frequently."},
            ],
        }
        with (
            patch.object(
                self.source,
                "_tatoeba_get",
                return_value={"data": [sentence]},
            ) as get,
            patch.object(self.source, "_get_hanlp") as get_hanlp,
            patch.object(hanlp_tatoeba.cc_t2s, "convert") as convert,
        ):
            result = self.source.fetch_best_example(
                "\u6c34\u5206",
                "Noun",
                cache_scope="profile:japanese",
                language_code="jpn",
            )

        self.assertEqual(
            result,
            {
                "text": "\u6c34\u5206\u3092\u3053\u307e\u3081\u306b\u88dc\u7d66\u3059\u308b\u3002",
                "translation": "Hydrate frequently.",
            },
        )
        self.assertEqual(get.call_args.args[0]["lang"], "jpn")
        get_hanlp.assert_not_called()
        convert.assert_not_called()

    def test_fetch_best_example_selects_pos_match_and_caches_misses(self) -> None:
        sentences = [
            {"text": "我們有共同的認同。", "translation": "noun"},
            {"text": "我認同你的看法。", "translation": "verb"},
        ]
        with (
            patch.object(self.source, "fetch_sentences", return_value=sentences),
            patch.object(self.source, "_get_hanlp", return_value=object()),
            patch.object(self.source, "pos_tag_sentence", side_effect=[[("認同", "NN")], [("認同", "VV")]]),
            patch("builtins.print"),
        ):
            result = self.source.fetch_best_example(
                "認同",
                "Verb",
                cache_scope="scope",
                language_code="cmn",
            )
        self.assertEqual(result, sentences[1])

        source = hanlp_tatoeba.TatoebaExampleSource(self.settings, Mock())
        with (
            patch.object(source, "fetch_sentences", return_value=[]),
            patch.object(hanlp_tatoeba.cc_t2s, "convert", return_value="認同"),
            patch("builtins.print"),
        ):
            self.assertIsNone(
                source.fetch_best_example(
                    "認同",
                    "Verb",
                    cache_scope="miss",
                    language_code="cmn",
                )
            )
        key = hanlp_tatoeba.result_cache_key(
            "認同",
            "Verb",
            cache_scope="miss",
            language_code="cmn",
        )
        self.assertIsNone(json.loads(self.settings.result_cache_path.read_text(encoding="utf-8"))[key])


def _response(payload: object) -> ExternalHttpResponse:
    return ExternalHttpResponse(
        status_code=200,
        body=json.dumps(payload).encode(),
        encoding="utf-8",
        headers=(),
    )


class BeginnerTatoebaSourceTests(unittest.TestCase):
    def test_collision_mode_preserves_original_forms_across_cache_restart(self):
        self.respond([("我很醜。", "ugly"), ("我很丑。", "ambiguous")])
        distinct = self.source.fetch_beginner_candidates(
            "丑", "Character", cache_scope="forms", preserve_script_distinctions=True,
            deadline_monotonic=1e9,
        ).candidates
        self.assertEqual({r["text"] for r in distinct}, {"我很醜。", "我很丑。"})
        restarted = hanlp_tatoeba.TatoebaExampleSource(self.settings, self.http)
        self.http.execute.reset_mock()
        self.assertEqual(restarted.fetch_beginner_candidates(
            "丑", "Character", cache_scope="forms", preserve_script_distinctions=True,
            deadline_monotonic=1e9,
        ).candidates, distinct)
        self.http.execute.assert_not_called()
        merged = restarted.fetch_beginner_candidates(
            "丑", "Character", cache_scope="forms", preserve_script_distinctions=False,
            deadline_monotonic=1e9,
        ).candidates
        self.assertEqual(len(merged), 1)
        self.http.execute.assert_called_once()

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.settings = hanlp_tatoeba.TatoebaSettings(
            root / "results.json", root / "sentences.json", "https://example.invalid",
            0, 1, 20, 10, "TEST_MODEL",
        )
        self.http = Mock()
        self.source = hanlp_tatoeba.TatoebaExampleSource(self.settings, self.http)

    def respond(self, pairs):
        self.http.execute.return_value = _response({"data": [
            {"text": text, "translations": [[{"lang": "eng", "text": english}]]}
            for text, english in pairs
        ]})

    def test_partial_pos_results_are_returned_but_shortlist_is_not_cached(self):
        self.respond([("我刷牙。", "first"), ("他每天刷牙。", "second")])
        now = [100.0]
        def tag(sentences, *, tasks):
            now[0] = 102.1
            return {"tok": [["刷牙"]], "pos": [["VV"]]}
        self.source._hanlp_pipeline = tag
        with patch.object(hanlp_tatoeba.time, "monotonic", side_effect=lambda: now[0]):
            partial = self.source.fetch_beginner_candidates(
                "刷牙", "Verb", cache_scope="p1", preserve_script_distinctions=False,
                deadline_monotonic=102.0,
            )
        self.assertFalse(partial.complete)
        self.assertEqual([r["text"] for r in partial.candidates], ["我刷牙。"])
        # Only the complete HTTP pool survives restart; POS validation resumes.
        again = hanlp_tatoeba.TatoebaExampleSource(self.settings, self.http)
        again._hanlp_pipeline = lambda sentences, tasks: {"tok": [["刷牙"]], "pos": [["VV"]]}
        self.http.execute.side_effect = AssertionError("reuse complete raw pool")
        complete = again.fetch_beginner_candidates(
            "刷牙", "Verb", cache_scope="p1", preserve_script_distinctions=False,
            deadline_monotonic=1e9,
        )
        self.assertTrue(complete.complete)
        self.assertEqual(len(complete.candidates), 2)

    def test_expired_lookup_does_not_cache_a_miss_or_start_http(self):
        self.respond([("我刷牙。", "first")])
        with patch.object(hanlp_tatoeba.time, "monotonic", return_value=10.0):
            with self.assertRaises(ExternalCallError):
                self.source.fetch_beginner_candidates(
                    "刷牙", "Unknown", cache_scope="p1", preserve_script_distinctions=False,
                    deadline_monotonic=10.0,
                )
        self.http.execute.assert_not_called()
        result = self.source.fetch_beginner_candidates(
            "刷牙", "Unknown", cache_scope="p1", preserve_script_distinctions=False,
            deadline_monotonic=1e9,
        )
        self.assertTrue(result.complete)
        self.assertEqual(len(result.candidates), 1)

    def test_request_waits_obey_deadline_without_bypassing_rate_limit(self):
        from dataclasses import replace
        source = hanlp_tatoeba.TatoebaExampleSource(
            replace(self.settings, request_delay_seconds=0.5), self.http,
        )
        self.respond([("我刷牙。", "first")])
        source._last_request = 100.0
        now = [100.0]
        def advance(seconds):
            now[0] += seconds
        with patch.object(hanlp_tatoeba.time, "monotonic", side_effect=lambda: now[0]), patch.object(
            hanlp_tatoeba.time, "perf_counter", side_effect=lambda: now[0],
        ), patch.object(hanlp_tatoeba.time, "sleep", side_effect=advance) as sleep:
            with self.assertRaises(ExternalCallError):
                source.fetch_beginner_sentences(
                    "刷牙", cache_scope="p1", preserve_script_distinctions=False,
                    deadline_monotonic=100.4,
                )
            self.http.execute.assert_not_called()
            sleep.assert_not_called()
            source.fetch_beginner_sentences(
                "刷牙", cache_scope="p1", preserve_script_distinctions=False,
                deadline_monotonic=102.0,
            )
            sleep.assert_called_once_with(0.5)
            request = self.http.execute.call_args.args[0]
            self.assertEqual(request.deadline_monotonic, 102.0)
            self.assertEqual(now[0], 100.5)

    def test_request_and_model_lock_waits_are_bounded(self):
        self.respond([("我刷牙。", "first")])
        for lock_name, pos in (("_request_lock", "Unknown"), ("_hanlp_lock", "Verb")):
            with self.subTest(lock=lock_name):
                source = hanlp_tatoeba.TatoebaExampleSource(self.settings, self.http)
                lock = Mock()
                lock.acquire.return_value = False
                setattr(source, lock_name, lock)
                self.http.execute.reset_mock()
                with patch.object(hanlp_tatoeba.time, "monotonic", return_value=100.0):
                    if pos == "Unknown":
                        with self.assertRaises(ExternalCallError):
                            source.fetch_beginner_candidates(
                                "刷牙", pos, cache_scope=pos, preserve_script_distinctions=False,
                                deadline_monotonic=102.0,
                            )
                        self.http.execute.assert_not_called()
                    else:
                        batch = source.fetch_beginner_candidates(
                            "刷牙", pos, cache_scope=pos, preserve_script_distinctions=False,
                            deadline_monotonic=102.0,
                        )
                        self.assertFalse(batch.complete)
                        self.assertEqual(batch.candidates, [])
                lock.acquire.assert_called_once_with(timeout=2.0)
                lock.release.assert_not_called()

    def test_translation_metadata_preferences_preserve_fallbacks_and_stable_ties(self):
        def english(text, **metadata):
            return {"lang": "eng", "text": text, **metadata}

        cases = (
            ([english("Indirect", is_direct=False), english("Direct", is_direct=True)], "Direct"),
            ([english("Flagged direct", is_direct=True, is_unapproved=True),
              english("Indirect fallback", is_direct=False, is_unapproved=False)], "Indirect fallback"),
            ([english("First direct", is_direct=True), english("Second direct", is_direct=True)], "First direct"),
            ([english("Only indirect", is_direct=False)], "Only indirect"),
            ([english("Only flagged", is_direct=True, is_unapproved=True)], "Only flagged"),
            ([english("Unknown metadata"), english("Also unknown")], "Unknown metadata"),
            ([english("Unknown link"), english("String flag", is_direct="true")], "Unknown link"),
            ([None, {"lang": "fra", "text": "French"}, english(" "),
              [english("Nested direct", is_direct=True)]], "Nested direct"),
            ([], ""),
        )
        for index, (translations, expected) in enumerate(cases):
            with self.subTest(index=index):
                self.http.execute.return_value = _response({"data": [{
                    "text": "我媽媽每天洗衣服。", "translations": translations,
                }]})
                rows = self.source.fetch_beginner_sentences("洗衣服", cache_scope=f"p{index}", preserve_script_distinctions=False, deadline_monotonic=1e9)
                self.assertEqual(rows, [{"text": "我媽媽每天洗衣服。", "translation": expected}])
        self.assertEqual(self.http.execute.call_count, len(cases))

    def test_translation_preference_is_beginner_only_and_survives_cache_restart(self):
        term, text = "洗衣服", "我媽媽每天洗衣服。"
        old_rows = [{"text": text, "translation": "Mother washes every day."}]
        old_suffix = "||selection_policy:chinese_beginner_occurrences_v2||limit:20||tag_limit:10"
        sentence_key = hanlp_tatoeba.sentence_cache_key(term, cache_scope="p1", language_code="cmn")
        result_key = hanlp_tatoeba.result_cache_key(term, "Unknown", cache_scope="p1", language_code="cmn")
        self.settings.sentence_cache_path.write_text(json.dumps({
            sentence_key: old_rows, sentence_key + old_suffix: old_rows,
            result_key + old_suffix: old_rows,
        }))
        self.source = hanlp_tatoeba.TatoebaExampleSource(self.settings, self.http)
        self.http.execute.return_value = _response({"data": [{
            "text": text, "translations": [
                {"lang": "eng", "text": old_rows[0]["translation"], "is_direct": False},
                {"lang": "eng", "text": "My mother washes clothes every day.", "is_direct": True},
            ],
        }]})
        current = self.source.fetch_beginner_candidates(term, "Unknown", cache_scope="p1", preserve_script_distinctions=False, deadline_monotonic=1e9).candidates
        self.assertEqual(current, [{"text": text, "translation": "My mother washes clothes every day."}])
        self.http.execute.assert_called_once()
        standard = self.source.fetch_sentences(term, cache_scope="fresh-standard", language_code="cmn")
        self.assertEqual(standard, old_rows)
        self.http.execute.side_effect = AssertionError("restart must reuse the new cache")
        restarted = hanlp_tatoeba.TatoebaExampleSource(self.settings, self.http)
        self.assertEqual(restarted.fetch_beginner_candidates(term, "Unknown", cache_scope="p1", preserve_script_distinctions=False, deadline_monotonic=1e9).candidates, current)
        self.assertEqual(restarted.fetch_beginner_sentences(term, cache_scope="p1", preserve_script_distinctions=False, deadline_monotonic=1e9), current)
        self.assertEqual(restarted.fetch_sentences(term, cache_scope="p1", language_code="cmn"), old_rows)

    def test_short_context_both_scripts_and_original_translation(self):
        for term, pairs, expected in (
            ("刷牙", [("刷牙。", "Brush."), ("刷牙刷牙", "Brush."), ("我刷牙。", "I brush my teeth.")], ["我刷牙。"]),
            ("发烧", [("我發燒了。", "I have a fever."), ("天气很好。", "Nice weather.")], ["我發燒了。"]),
            ("火車", [("火车来了！", "Here comes the train!"), ("火車來了。", "Here comes the train.")], ["火车来了！", "火車來了。"]),
            ("看", [("看！", "Look!"), ("請看！", "Look!"), ("你看看。", "Have a look.")], ["你看看。"]),
        ):
            with self.subTest(term=term):
                self.respond(pairs)
                rows = self.source.fetch_beginner_sentences(term, cache_scope="p1", preserve_script_distinctions=False, deadline_monotonic=1e9)
                self.assertEqual([row["text"] for row in rows], expected)
                self.assertTrue(all((row["text"], row["translation"]) in pairs for row in rows))
        for call in self.http.execute.call_args_list:
            self.assertEqual(call.args[0].params["limit"], 20)
            self.assertEqual(call.args[0].params["lang"], "cmn")
            self.assertNotIn("page", call.args[0].params)

    def test_deduplication_precedes_pos_budget_and_pos_matching_normalizes_both_directions(self):
        from dataclasses import replace
        self.respond([
            ("我愛學習。", ""), ("我爱学习。", "I love studying."),
            ("这是新的学习。", "noun"), ("我们学习中文。", "later verb"),
        ])
        tagged_texts = []

        def tag(sentences, *, tasks):
            text = sentences[0]
            tagged_texts.append(text)
            return {"tok": [["學習"]], "pos": [["NN" if "新的" in text else "VV"]]}

        model = SimpleNamespace(pretrained=SimpleNamespace(mtl=SimpleNamespace(TEST_MODEL="local")), load=Mock(return_value=tag))
        source = hanlp_tatoeba.TatoebaExampleSource(replace(self.settings, max_tag_attempts=2), self.http)
        with patch.dict(sys.modules, {"hanlp": model}):
            rows = source.fetch_beginner_candidates("学习", "Verb", cache_scope="p1", preserve_script_distinctions=False, deadline_monotonic=1e9).candidates
        self.assertEqual(rows, [{"text": "我爱学习。", "translation": "I love studying."}, {"text": "我们学习中文。", "translation": "later verb"}])
        self.assertEqual(tagged_texts, ["我爱学习。", "这是新的学习。", "我们学习中文。"])
        self.http.execute.assert_called_once()
        # A Traditional query must also match Simplified POS tokens.
        tagged_texts.clear()
        model.load.return_value = lambda sentences, tasks: {"tok": [["学习"]], "pos": [["VV"]]}
        restarted = hanlp_tatoeba.TatoebaExampleSource(replace(self.settings, max_tag_attempts=2), self.http)
        with patch.dict(sys.modules, {"hanlp": model}):
            rows = restarted.fetch_beginner_candidates("學習", "Verb", cache_scope="p1", preserve_script_distinctions=False, deadline_monotonic=1e9).candidates
        self.assertEqual(rows[0]["text"], "我爱学习。")

    def test_separated_forms_require_pos_and_survive_restart_without_rewriting(self):
        pairs = [("我一天刷兩次牙。", "I brush my teeth twice a day."),
                 ("这是我的牙刷。", "This is my toothbrush."),
                 ("我刷牙。", "I brush my teeth.")]
        self.respond(pairs)
        tagged = [("我", "PN"), ("一天", "NT"), ("刷", "VV"), ("兩", "CD"), ("次", "M"), ("牙", "NN"), ("。", "PU")]
        with patch.object(self.source, "_get_hanlp", return_value=object()), patch.object(
            self.source, "pos_tag_sentence", side_effect=lambda text, **kwargs: tagged if "兩" in text else [("刷牙", "VV")],
        ):
            rows = self.source.fetch_beginner_candidates("刷牙", "Verb", cache_scope="p1", preserve_script_distinctions=False, deadline_monotonic=1e9).candidates
        self.assertEqual([(r["text"], r["translation"]) for r in rows], [pairs[0], pairs[2]])
        self.http.execute.side_effect = AssertionError("cache must survive restart")
        again = hanlp_tatoeba.TatoebaExampleSource(self.settings, self.http)
        self.assertEqual(again.fetch_beginner_candidates("刷牙", "Verb", cache_scope="p1", preserve_script_distinctions=False, deadline_monotonic=1e9).candidates, rows)
        with patch.object(again, "_get_hanlp", return_value=None):
            fallback = again.fetch_beginner_candidates("刷牙", "Unknown", cache_scope="p1", preserve_script_distinctions=False, deadline_monotonic=1e9).candidates
        self.assertEqual([r["text"] for r in fallback], [pairs[2][0]])

    def test_beginner_checks_twenty_candidates_with_one_request(self):
        from dataclasses import replace
        self.source = hanlp_tatoeba.TatoebaExampleSource(replace(self.settings, max_sentences=100), self.http)
        self.respond([(f"我第{i}次刷牙。", str(i)) for i in range(1, 22)])
        with patch.object(self.source, "_get_hanlp", return_value=object()), patch.object(
            self.source, "pos_tag_sentence", return_value=[("刷牙", "VV")],
        ) as tagger:
            rows = self.source.fetch_beginner_candidates("刷牙", "Verb", cache_scope="p1", preserve_script_distinctions=False, deadline_monotonic=1e9).candidates
        self.assertEqual(len(rows), 20)
        self.assertEqual(tagger.call_count, 20)
        self.http.execute.assert_called_once()
        self.assertEqual(self.http.execute.call_args.args[0].params["limit"], 20)

    def test_prior_beginner_cache_cannot_hide_recovered_separated_occurrence(self):
        old_key = hanlp_tatoeba.result_cache_key("搬家", "Verb", cache_scope="p1", language_code="cmn") + "||selection_policy:chinese_beginner_context_v1||limit:20||tag_limit:10"
        self.settings.sentence_cache_path.write_text(json.dumps({old_key: []}))
        self.source = hanlp_tatoeba.TatoebaExampleSource(self.settings, self.http)
        self.respond([("他搬了家。", "He moved home.")])
        with patch.object(self.source, "_get_hanlp", return_value=object()), patch.object(
            self.source, "pos_tag_sentence", return_value=[("他", "PN"), ("搬", "VV"), ("了", "AS"), ("家", "NN"), ("。", "PU")],
        ):
            result = self.source.fetch_beginner_candidates("搬家", "Verb", cache_scope="p1", preserve_script_distinctions=False, deadline_monotonic=1e9).candidates
        self.assertEqual(result, [{"text": "他搬了家。", "translation": "He moved home."}])
        self.http.execute.assert_called_once()

    def test_missing_model_keeps_contiguous_fallback_and_rejects_unproved_split(self):
        self.respond([("他搬了家。", "He moved home."), ("他搬家了。", "He moved home.")])
        with patch.object(self.source, "_get_hanlp", return_value=None):
            result = self.source.fetch_beginner_candidates("搬家", "Verb", cache_scope="p1", preserve_script_distinctions=False, deadline_monotonic=1e9).candidates
        self.assertEqual([r["text"] for r in result], ["他搬家了。"])

    def test_caches_survive_restart_and_do_not_reuse_standard_misses(self):
        self.respond([])
        self.assertIsNone(self.source.fetch_best_example("刷牙", "Unknown", cache_scope="p1", language_code="cmn"))
        self.respond([("我刷牙。", "I brush my teeth.")])
        expected = self.source.fetch_beginner_candidates("刷牙", "Unknown", cache_scope="p1", preserve_script_distinctions=False, deadline_monotonic=1e9).candidates
        self.assertEqual(expected[0]["text"], "我刷牙。")
        self.assertEqual(self.http.execute.call_count, 2)
        self.http.execute.side_effect = AssertionError("must use persisted cache")
        restarted = hanlp_tatoeba.TatoebaExampleSource(self.settings, self.http)
        result = restarted.fetch_beginner_candidates("刷牙", "Unknown", cache_scope="p1", preserve_script_distinctions=False, deadline_monotonic=1e9).candidates
        result[0]["text"] = "changed"
        self.assertEqual(restarted.fetch_beginner_candidates("刷牙", "Unknown", cache_scope="p1", preserve_script_distinctions=False, deadline_monotonic=1e9).candidates, expected)
        self.assertEqual(restarted.fetch_beginner_sentences("刷牙", cache_scope="p1", preserve_script_distinctions=False, deadline_monotonic=1e9), expected)
        self.assertIsNone(restarted.fetch_best_example("刷牙", "Unknown", cache_scope="p1", language_code="cmn"))
        self.assertEqual(restarted.fetch_sentences("刷牙", cache_scope="p1", language_code="cmn"), [])
        self.http.execute.side_effect = None
        self.respond([])
        self.assertEqual(restarted.fetch_beginner_candidates("刷牙", "Unknown", cache_scope="p2", preserve_script_distinctions=False, deadline_monotonic=1e9).candidates, [])
        self.http.execute.side_effect = AssertionError("negative cache must persist")
        again = hanlp_tatoeba.TatoebaExampleSource(self.settings, self.http)
        self.assertEqual(again.fetch_beginner_candidates("刷牙", "Unknown", cache_scope="p2", preserve_script_distinctions=False, deadline_monotonic=1e9).candidates, [])
        self.assertEqual(again.fetch_beginner_candidates("刷牙", "Unknown", cache_scope="p1", preserve_script_distinctions=False, deadline_monotonic=1e9).candidates, expected)

    def test_simplified_query_fallback_keeps_original_and_failures_are_not_cached(self):
        self.http.execute.side_effect = [
            _response({"data": []}),
            _response({"data": [{"text": "我发烧了。", "translations": [{"lang": "eng", "text": "I have a fever."}]}]}),
        ]
        rows = self.source.fetch_beginner_candidates("發燒", "Unknown", cache_scope="p1", preserve_script_distinctions=False, deadline_monotonic=1e9).candidates
        self.assertEqual(rows[0]["text"], "我发烧了。")
        self.assertEqual([call.args[0].params["q"] for call in self.http.execute.call_args_list], ["發燒", "发烧"])
        error = ExternalCallError(provider_id="tatoeba", operation="sentence_lookup",
                                  kind=ExternalCallFailureKind.UNAVAILABLE, message="offline", retryable=True)
        self.http.execute.side_effect = error
        for _ in range(2):
            with self.assertRaises(ExternalCallError):
                self.source.fetch_beginner_candidates("刷牙", "Verb", cache_scope="p1", preserve_script_distinctions=False, deadline_monotonic=1e9)
        self.assertEqual(self.http.execute.call_count, 4)

    def test_standard_language_behavior_stays_separate(self):
        self.respond([("我发烧了。", "I have a fever."), ("我每天都在發燒。", "Traditional."), ("我每天都在发烧。", "Simplified.")])
        rows = self.source.fetch_sentences("发烧", cache_scope="p1", language_code="cmn")
        self.assertEqual([row["text"] for row in rows], ["我每天都在发烧。"])
        self.respond([("水を飲む。", "Drink water."), ("水を毎日飲みます。", "I drink water every day.")])
        rows = self.source.fetch_sentences("水", cache_scope="p1", language_code="jpn")
        self.assertEqual([row["text"] for row in rows], ["水を毎日飲みます。"])


if __name__ == "__main__":
    unittest.main()
