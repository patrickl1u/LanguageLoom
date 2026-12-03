"""Tests for canonical Anki note-type provisioning."""

from __future__ import annotations

import unittest

from anki_builder_app.external.calls import ExternalCallFailureKind
from anki_builder_app.libs.anki_connect import AnkiConnectError
from anki_builder_app.deck_content.note_types import (
    MODEL_CREATE_MAX_ATTEMPTS,
    default_anki_note_type_registry,
)
from anki_builder_app.deck_content.templates import (
    ChineseVocabTemplate,
    JapaneseVocabTemplate,
)


class AnkiNoteTypeDefinitionTests(unittest.TestCase):
    def test_registry_rejects_unknown_template(self) -> None:
        registry = default_anki_note_type_registry()

        self.assertTrue(registry.contains("japanese-vocab-v1"))
        self.assertFalse(registry.contains("unknown"))
        with self.assertRaisesRegex(ValueError, "no Anki note-type"):
            registry.get("unknown")

    def test_creates_canonical_models_without_copying_collection_content(self) -> None:
        registry = default_anki_note_type_registry()
        scenarios = (
            ("chinese-vocab-v1", "Chinese Custom", ChineseVocabTemplate()),
            ("japanese-vocab-v1", "Japanese Custom", JapaneseVocabTemplate()),
        )
        for template_id, model_name, template in scenarios:
            with self.subTest(template_id=template_id):
                client = _RecordingClient()

                created = registry.get(template_id).ensure_model(
                    client,
                    model_name=model_name,
                    required_fields=template.required_fields,
                )

                self.assertTrue(created)
                self.assertEqual(
                    client.invoke(
                        "modelFieldNames",
                        {"modelName": model_name},
                    ),
                    list(template.required_fields),
                )
                actions = [action for action, _params in client.calls]
                self.assertEqual(actions.count("createModel"), 1)
                self.assertFalse(
                    {
                        "findNotes",
                        "findCards",
                        "notesInfo",
                        "cardsInfo",
                        "addNote",
                        "addNotes",
                        "importPackage",
                        "storeMediaFile",
                    }
                    & set(actions)
                )

    def test_migrates_existing_japanese_model_without_overwriting_layout(self) -> None:
        definition = default_anki_note_type_registry().get(
            "japanese-vocab-v1"
        )
        client = _RecordingClient()
        params = definition.create_model_params("Existing")
        params["inOrderFields"] = [
            field
            for field in params["inOrderFields"]
            if field != "ExampleTranslation"
        ]
        params["cardTemplates"] = [
            {
                "Name": "Custom Card",
                "Front": "<div>custom front</div>",
                "Back": "<div>custom back</div>",
            }
        ]
        client.invoke("createModel", params)
        client.calls.clear()

        created = definition.ensure_model(
            client,
            model_name="Existing",
            required_fields=JapaneseVocabTemplate().required_fields,
        )

        self.assertFalse(created)
        self.assertNotIn("createModel", [action for action, _params in client.calls])
        self.assertEqual(
            client.models["Existing"],
            list(JapaneseVocabTemplate().required_fields),
        )
        self.assertEqual(
            client.templates["Existing"]["Custom Card"]["Front"],
            "<div>custom front</div>",
        )
        self.assertTrue(
            client.templates["Existing"]["Custom Card"]["Back"].startswith(
                "<div>custom back</div>"
            )
        )
        self.assertIn(
            "{{#ExampleTranslation}}",
            client.templates["Existing"]["Custom Card"]["Back"],
        )
        actions = [action for action, _params in client.calls]
        self.assertEqual(actions.count("modelFieldAdd"), 1)
        self.assertEqual(actions.count("updateModelTemplates"), 1)

        client.calls.clear()
        definition.ensure_model(
            client,
            model_name="Existing",
            required_fields=JapaneseVocabTemplate().required_fields,
        )
        actions = [action for action, _params in client.calls]
        self.assertNotIn("modelFieldAdd", actions)
        self.assertNotIn("updateModelTemplates", actions)

    def test_rejects_incompatible_existing_model_without_mutating_it(self) -> None:
        definition = default_anki_note_type_registry().get(
            "chinese-vocab-v1"
        )
        client = _RecordingClient()
        client.invoke(
            "createModel",
            {
                "modelName": "Incompatible",
                "inOrderFields": ["Traditional"],
                "css": ".card {}",
                "cardTemplates": [
                    {"Name": "Card 1", "Front": "{{Traditional}}", "Back": ""}
                ],
            },
        )
        client.calls.clear()

        with self.assertRaisesRegex(LookupError, "missing required fields"):
            definition.ensure_model(
                client,
                model_name="Incompatible",
                required_fields=ChineseVocabTemplate().required_fields,
            )

        actions = [action for action, _params in client.calls]
        self.assertNotIn("createModel", actions)
        self.assertNotIn("modelFieldAdd", actions)
        self.assertNotIn("updateModelTemplates", actions)
        self.assertNotIn("updateModelStyling", actions)

    def test_create_model_transport_failure_reobserves_committed_model(self) -> None:
        definition = default_anki_note_type_registry().get("japanese-vocab-v1")
        client = _AmbiguousCreateClient(commit_failures=1)

        created = definition.ensure_model(
            client,
            model_name="Japanese Ambiguous Commit",
            required_fields=JapaneseVocabTemplate().required_fields,
        )

        self.assertTrue(created)
        actions = [action for action, _params in client.calls]
        self.assertEqual(actions.count("createModel"), 1)
        self.assertEqual(actions.count("modelNames"), 2)

    def test_create_model_transport_failure_retries_only_while_absent(self) -> None:
        definition = default_anki_note_type_registry().get("chinese-vocab-v1")
        client = _AmbiguousCreateClient(pre_commit_failures=1)

        created = definition.ensure_model(
            client,
            model_name="Chinese Retry",
            required_fields=ChineseVocabTemplate().required_fields,
        )

        self.assertTrue(created)
        actions = [action for action, _params in client.calls]
        self.assertEqual(actions.count("createModel"), 2)
        self.assertEqual(actions.count("modelNames"), 2)

    def test_create_model_retry_exhaustion_preserves_original_failure(self) -> None:
        definition = default_anki_note_type_registry().get("chinese-vocab-v1")
        client = _AmbiguousCreateClient(
            pre_commit_failures=MODEL_CREATE_MAX_ATTEMPTS
        )

        with self.assertRaises(AnkiConnectError) as raised:
            definition.ensure_model(
                client,
                model_name="Chinese Unavailable",
                required_fields=ChineseVocabTemplate().required_fields,
            )

        self.assertTrue(raised.exception.retryable)
        actions = [action for action, _params in client.calls]
        self.assertEqual(
            actions.count("createModel"),
            MODEL_CREATE_MAX_ATTEMPTS,
        )
        self.assertEqual(
            actions.count("modelNames"),
            MODEL_CREATE_MAX_ATTEMPTS + 1,
        )

    def test_create_model_rejection_is_not_retried(self) -> None:
        definition = default_anki_note_type_registry().get("chinese-vocab-v1")
        client = _AmbiguousCreateClient(non_retryable_failures=1)

        with self.assertRaises(AnkiConnectError) as raised:
            definition.ensure_model(
                client,
                model_name="Chinese Rejected",
                required_fields=ChineseVocabTemplate().required_fields,
            )

        self.assertFalse(raised.exception.retryable)
        actions = [action for action, _params in client.calls]
        self.assertEqual(actions.count("createModel"), 1)
        self.assertEqual(actions.count("modelNames"), 1)


class _RecordingClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.models: dict[str, list[str]] = {}
        self.templates: dict[str, dict[str, dict[str, str]]] = {}

    def invoke(
        self,
        action: str,
        params: dict[str, object] | None = None,
        *,
        timeout_seconds: float | None = None,
        deadline_monotonic: float | None = None,
    ):
        del timeout_seconds, deadline_monotonic
        self.calls.append((action, dict(params or {})))
        payload = params or {}
        if action == "modelNames":
            return list(self.models)
        if action == "createModel":
            model_name = str(payload["modelName"])
            self.models[model_name] = [
                str(field) for field in payload["inOrderFields"]
            ]
            self.templates[model_name] = {
                str(template["Name"]): {
                    "Front": str(template["Front"]),
                    "Back": str(template["Back"]),
                }
                for template in payload["cardTemplates"]
            }
            return None
        if action == "modelFieldNames":
            return list(self.models[str(payload["modelName"])])
        if action == "modelTemplates":
            return {
                name: dict(template)
                for name, template in self.templates[
                    str(payload["modelName"])
                ].items()
            }
        if action == "modelFieldAdd":
            model_name = str(payload["modelName"])
            self.models[model_name].insert(
                int(payload["index"]),
                str(payload["fieldName"]),
            )
            return None
        if action == "updateModelTemplates":
            model = payload["model"]
            model_name = str(model["name"])
            self.templates[model_name] = {
                str(name): {
                    "Front": str(template["Front"]),
                    "Back": str(template["Back"]),
                }
                for name, template in model["templates"].items()
            }
            return None
        raise AssertionError(f"unexpected action: {action}")


class _AmbiguousCreateClient(_RecordingClient):
    def __init__(
        self,
        *,
        pre_commit_failures: int = 0,
        commit_failures: int = 0,
        non_retryable_failures: int = 0,
    ) -> None:
        super().__init__()
        self.pre_commit_failures = pre_commit_failures
        self.commit_failures = commit_failures
        self.non_retryable_failures = non_retryable_failures

    def invoke(
        self,
        action: str,
        params: dict[str, object] | None = None,
        *,
        timeout_seconds: float | None = None,
        deadline_monotonic: float | None = None,
    ):
        if action != "createModel":
            return super().invoke(
                action,
                params,
                timeout_seconds=timeout_seconds,
                deadline_monotonic=deadline_monotonic,
            )
        if self.non_retryable_failures:
            self.non_retryable_failures -= 1
            self.calls.append((action, dict(params or {})))
            raise _anki_failure(retryable=False)
        if self.pre_commit_failures:
            self.pre_commit_failures -= 1
            self.calls.append((action, dict(params or {})))
            raise _anki_failure(retryable=True)
        result = super().invoke(
            action,
            params,
            timeout_seconds=timeout_seconds,
            deadline_monotonic=deadline_monotonic,
        )
        if self.commit_failures:
            self.commit_failures -= 1
            raise _anki_failure(retryable=True)
        return result


def _anki_failure(*, retryable: bool) -> AnkiConnectError:
    return AnkiConnectError(
        action="createModel",
        kind=(
            ExternalCallFailureKind.TRANSPORT
            if retryable
            else ExternalCallFailureKind.REJECTED
        ),
        message="ambiguous createModel failure",
        retryable=retryable,
    )


if __name__ == "__main__":
    unittest.main()
