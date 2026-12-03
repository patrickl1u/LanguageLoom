"""Executable dependency boundaries for the application."""

from __future__ import annotations

import ast
from functools import cache
from collections.abc import Iterable, Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
import tomllib
import unittest
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parents[3]
APP_ROOT = REPO_ROOT / "anki_builder_app"
SCRIPTS_ROOT = REPO_ROOT / "scripts"

EXCLUDED_PACKAGE_DIRS: set[str] = set()
EXCLUDED_FILES: set[Path] = set()
EXCLUDED_SCRIPT_FILES: set[str] = set()

# These baselines are intentionally empty. Keeping the assertions baseline-based
# makes any future exception an explicit architecture decision in code review.
WEB_DISCORD_IMPORT_BASELINE: set[str] = set()

PRIVATE_IMPORT_BASELINE: set[tuple[str, str, str]] = set()

IMPORT_CYCLE_BASELINE: set[frozenset[str]] = set()

# The Activity bootstrap reads only explicitly provided configuration files.
ENVIRONMENT_READER_BASELINE = {"configuration/local_ui.py", "configuration/runtime.py"}

# This exact inventory is a shrink-only migration baseline. Remove a name when
# its module moves into an owning package; do not add new modules at the
# application package root. ``__init__.py`` remains as the package marker.
ROOT_MODULE_MIGRATION_INVENTORY = {
    "__init__.py",
}

ANKI_TRANSPORT_OWNER_SYMBOLS = {
    "AnkiClientFactory",
    "AnkiClientFactoryBuilder",
    "AnkiConnectClient",
    "AnkiConnectSettings",
    "FakeAnkiConnectClient",
}

ANKI_TRANSPORT_MODULES = {
    "anki_builder_app.libs.anki_connect",
    "anki_builder_app.libs.anki_connect.client",
    "anki_builder_app.libs.anki_connect.factory",
}

RUNTIME_DATABASE_MODULE = "anki_builder_app.users.database"

DIRECT_IMPORT_PACKAGE_ROOTS = {
    Path("administration/__init__.py"),
    Path("concurrency/__init__.py"),
    Path("configuration/__init__.py"),
    Path("content/auto_split/__init__.py"),
    Path("content/llm/sense_fallback/__init__.py"),
    Path("deck_content/workflows/editing/__init__.py"),
    Path("external/__init__.py"),
    Path("interfaces/discord/__init__.py"),
    Path("interfaces/discord/edit_callbacks/__init__.py"),
    Path("interfaces/discord/edit_sessions/__init__.py"),
    Path("interfaces/discord/workflows/rebuild_split/__init__.py"),
    Path("interfaces/discord/workflows/selective_add/__init__.py"),
    Path("interfaces/discord/workflows/selective_add_presentation/__init__.py"),
    Path("interfaces/web/__init__.py"),
    Path("interfaces/web/admin/__init__.py"),
    Path("observability/__init__.py"),
    Path("persistence/__init__.py"),
    Path("registration/__init__.py"),
    Path("study_profiles/__init__.py"),
    Path("study_targets/__init__.py"),
    Path("user_onboarding/__init__.py"),
    Path("user_sync/__init__.py"),
}

AUTO_SPLIT_CORE_SYMBOL_OWNERS = {
    "AutoSplitProposalStatus": Path("content/auto_split/models.py"),
    "AutoSplitReasonCode": Path("content/auto_split/models.py"),
    "AutoSplitGateCode": Path("content/auto_split/models.py"),
    "AutoSplitSenseInput": Path("content/auto_split/models.py"),
    "AutoSplitRequest": Path("content/auto_split/models.py"),
    "AutoSplitCorpusCandidate": Path("content/auto_split/models.py"),
    "AutoSplitExampleSuggestion": Path("content/auto_split/models.py"),
    "AutoSplitSenseAbstention": Path("content/auto_split/models.py"),
    "AutoSplitProposal": Path("content/auto_split/models.py"),
    "AutoSplitLinguisticToken": Path("content/auto_split/models.py"),
    "AutoSplitLinguisticRole": Path("content/auto_split/models.py"),
    "AutoSplitLinguisticAnalysis": Path("content/auto_split/models.py"),
    "AutoSplitDeterministicDecision": Path("content/auto_split/models.py"),
    "AutoSplitSentenceQualityDecision": Path("content/auto_split/models.py"),
    "AutoSplitReviewCase": Path("content/auto_split/models.py"),
    "AutoSplitReviewerDecision": Path("content/auto_split/models.py"),
    "AutoSplitCandidateReviewOutcome": Path("content/auto_split/models.py"),
    "AutoSplitSemanticCriticDecision": Path("content/auto_split/models.py"),
    "SenseAutoSplitProvider": Path("content/auto_split/ports.py"),
    "AutoSplitCandidateReviewer": Path("content/auto_split/ports.py"),
    "AutoSplitDeterministicPolicy": Path("content/auto_split/ports.py"),
    "AutoSplitLinguisticAnalyzer": Path("content/auto_split/ports.py"),
    "AutoSplitProposalCache": Path("content/auto_split/ports.py"),
    "AutoSplitWorkCoordinator": Path("content/auto_split/ports.py"),
    "AutoSplitPolicyEvidenceSink": Path("content/auto_split/ports.py"),
    "AutoSplitCorpusLookup": Path("content/auto_split/ports.py"),
    "AutoSplitCorpusReleaseIdentity": Path("content/auto_split/ports.py"),
    "AutoSplitPolicyRelease": Path("content/auto_split/policy_release.py"),
    "INITIAL_AUTO_SPLIT_POLICY_RELEASE": Path(
        "content/auto_split/policy_release.py"
    ),
    "sense_identity": Path("content/auto_split/identity.py"),
    "request_eligibility_reason": Path("content/auto_split/eligibility.py"),
    "validate_corpus_example_metadata": Path("content/auto_split/validation.py"),
    "validate_proposal": Path("content/auto_split/validation.py"),
    "FrozenAutoSplitDeterministicPolicy": Path(
        "content/auto_split/deterministic_policy.py"
    ),
    "evaluate_sentence_quality": Path("content/auto_split/sentence_quality.py"),
    "RankedAutoSplitCandidate": Path("content/auto_split/ranking.py"),
    "choose_candidates_for_senses": Path("content/auto_split/ranking.py"),
    "transformed_review_cases": Path("content/auto_split/metamorphic_policy.py"),
    "parse_review_response": Path("content/auto_split/review_contract.py"),
    "evaluate_reviewer_decision": Path("content/auto_split/review_contract.py"),
    "parse_semantic_critic_response": Path(
        "content/auto_split/semantic_critic_contract.py"
    ),
    "evaluate_semantic_critic_decision": Path(
        "content/auto_split/semantic_critic_contract.py"
    ),
    "SenseAutoSplitConfig": Path("content/auto_split/config.py"),
    "AutoSplitCacheRegistry": Path("content/auto_split/cache.py"),
    "JsonAutoSplitProposalCache": Path("content/auto_split/cache.py"),
    "AutoSplitWorkBusyError": Path("content/auto_split/execution.py"),
    "AutoSplitWorkDeadlineError": Path("content/auto_split/execution.py"),
    "AutoSplitWorkCancelledError": Path("content/auto_split/execution.py"),
    "AutoSplitWorkState": Path("content/auto_split/execution.py"),
    "AutoSplitWorkProgress": Path("content/auto_split/execution.py"),
    "BoundedAutoSplitWorkCoordinator": Path("content/auto_split/execution.py"),
    "VerifiedHanLPAutoSplitAnalyzer": Path(
        "content/auto_split/hanlp_analyzer.py"
    ),
    "OllamaAutoSplitCandidateReviewer": Path(
        "content/auto_split/ollama_reviewer.py"
    ),
    "AutoSplitService": Path("content/auto_split/service.py"),
}

AUTO_SPLIT_REVIEW_SYMBOL_OWNERS = {
    "SplitEligibilityCode": Path(
        "deck_content/workflows/selective_add_models.py"
    ),
    "AutoSplitReviewEntryPoint": Path(
        "deck_content/workflows/auto_split_review.py"
    ),
    "AutoSplitExposureState": Path(
        "deck_content/workflows/auto_split_review.py"
    ),
    "AutoSplitExposureReason": Path(
        "deck_content/workflows/auto_split_review.py"
    ),
    "AutoSplitExposureDecision": Path(
        "deck_content/workflows/auto_split_review.py"
    ),
    "AutoSplitReviewProvenance": Path(
        "deck_content/workflows/auto_split_review.py"
    ),
    "AutoSplitReviewResult": Path(
        "deck_content/workflows/auto_split_review.py"
    ),
    "AutoSplitExposurePolicy": Path(
        "deck_content/workflows/auto_split_review.py"
    ),
    "AutoSplitReviewWorkflow": Path(
        "deck_content/workflows/auto_split_review.py"
    ),
    "auto_split_request": Path("deck_content/workflows/auto_split_review.py"),
    "auto_split_review_result": Path(
        "deck_content/workflows/auto_split_review.py"
    ),
    "DiscordAutoSplitReview": Path("interfaces/discord/edit_sessions/models.py"),
    "AutoSplitReviewCallbackGateway": Path(
        "interfaces/discord/edit_callbacks/auto_split_review.py"
    ),
}

AUTO_SPLIT_CORE_ALLOWED_FIRST_PARTY_IMPORTS = {
    "anki_builder_app.content.corpora.example_retrieval",
    "anki_builder_app.content.examples.metadata",
    "anki_builder_app.content.examples.readability",
}

AUTO_SPLIT_PURE_CORE_MODULES = {
    Path("content/auto_split/config.py"),
    Path("content/auto_split/deterministic_policy.py"),
    Path("content/auto_split/eligibility.py"),
    Path("content/auto_split/execution.py"),
    Path("content/auto_split/identity.py"),
    Path("content/auto_split/metamorphic_policy.py"),
    Path("content/auto_split/models.py"),
    Path("content/auto_split/policy_release.py"),
    Path("content/auto_split/ports.py"),
    Path("content/auto_split/ranking.py"),
    Path("content/auto_split/review_contract.py"),
    Path("content/auto_split/semantic_critic_contract.py"),
    Path("content/auto_split/sentence_quality.py"),
    Path("content/auto_split/validation.py"),
}

REMOVED_COMPATIBILITY_MODULES = {
    Path("anki_profile_names.py"),
    Path("anki_user_sync.py"),
    Path("audit.py"),
    Path("blocking_work.py"),
    Path("config.py"),
    Path("content/llm/sense_fallback.py"),
    Path("deck_content/workflows/edit_runtime.py"),
    Path("external_calls.py"),
    Path("http_client.py"),
    Path("interfaces/discord/edit_runtime_provider.py"),
    Path("interfaces/discord/state.py"),
    Path("interfaces/discord/workflows/rebuild_split.py"),
    Path("interfaces/discord/workflows/selective_add_cards.py"),
    Path("interfaces/discord/workflows/selective_add_examples.py"),
    Path("interfaces/discord/workflows/selective_add_presentation.py"),
    Path("interfaces/discord/workflows/selective_add_requests.py"),
    Path("interfaces/discord/workflows/selective_add_session.py"),
    Path("interfaces/web/admin_routes.py"),
    Path("interfaces/web/operator_sessions.py"),
    Path("interfaces/web/profile_identifiers.py"),
    Path("languages/ja/anki/__init__.py"),
    Path("languages/ja/anki/card.py"),
    Path("languages/ja/anki/note_model.py"),
    Path("languages/ja/operations/term_forms.py"),
    Path("languages/ja/rendering/audio_input.py"),
    Path("onboarding.py"),
    Path("observability.py"),
    Path("registration.py"),
    Path("registration_lifecycle.py"),
    Path("study_profile_identifiers.py"),
    Path("study_profiles.py"),
    Path("study_target_lifecycle.py"),
    Path("study_target_provisioning.py"),
    Path("users/repository.py"),
    Path("users/target_repository.py"),
    Path("users/unit_of_work.py"),
}

COMPOSITION_OWNED_ADAPTER_MODULES = {
    "anki_builder_app.registration.sqlite_repository",
    "anki_builder_app.study_profiles.repository",
    "anki_builder_app.study_targets.filesystem",
}

STUDY_TARGET_PERSISTENCE_OWNERS = {
    "SqliteStudyTargetRepository": Path("study_targets/repository.py"),
    "StudyTarget": Path("study_targets/models.py"),
    "StudyTargetRepository": Path("study_targets/ports.py"),
    "target_from_row": Path("study_targets/sqlite_rows.py"),
}

CANONICAL_UNIT_OF_WORK_OWNERS = {
    "CanonicalUnitOfWork": Path("persistence/unit_of_work.py"),
    "CanonicalUnitOfWorkFactory": Path("persistence/unit_of_work.py"),
    "SqliteCanonicalUnitOfWork": Path("persistence/unit_of_work.py"),
    "SqliteCanonicalUnitOfWorkFactory": Path("persistence/unit_of_work.py"),
}

CONCURRENCY_SYMBOL_OWNERS = {
    "BlockingWorkConfig": Path("concurrency/config.py"),
    "BlockingWorkBusyError": Path("concurrency/blocking.py"),
    "BoundedThreadPoolExecutor": Path("concurrency/blocking.py"),
}

BLOCKING_WORK_CONFIG_IMPORTERS = {
    Path("composition/app_provider.py"),
    Path("configuration/runtime.py"),
    Path("interfaces/discord/bot.py"),
    Path("interfaces/web/app.py"),
}

REGISTRATION_CONFIG_SYMBOL_OWNERS = {
    "RegistrationConfig": Path("registration/config.py"),
    "RegistrationInstanceConfig": Path("registration/config.py"),
}

REGISTRATION_CONFIG_IMPORTERS = {
    "RegistrationConfig": {
        Path("composition/registration_reset.py"),
        Path("composition/web_provider.py"),
        Path("configuration/runtime.py"),
        Path("interfaces/onboarding/dependencies.py"),
        Path("interfaces/web/dependencies.py"),
    },
    "RegistrationInstanceConfig": {
        Path("configuration/runtime.py"),
        Path("registration/sqlite_repository.py"),
    },
}

DISCORD_RUNTIME_CONFIG_SYMBOL_OWNERS = {
    "DiscordRuntimeConfig": Path("interfaces/discord/config.py"),
}

DISCORD_RUNTIME_CONFIG_IMPORTERS = {
    Path("configuration/runtime.py"),
    Path("interfaces/discord/bot.py"),
}

OWNED_RUNTIME_CONFIG_SYMBOLS = {
    "OnboardingConfig": Path("user_onboarding/config.py"),
    "RuntimePathConfig": Path("configuration/paths.py"),
    "SenseAutoSplitConfig": Path("content/auto_split/config.py"),
    "WebConfig": Path("interfaces/web/config.py"),
}

OWNED_RUNTIME_CONFIG_IMPORTERS = {
    "OnboardingConfig": {
        Path("composition/app_provider.py"),
        Path("composition/profile_provider.py"),
        Path("configuration/runtime.py"),
        Path("interfaces/onboarding/dependencies.py"),
        Path("user_onboarding/service.py"),
    },
    "RuntimePathConfig": {
        Path("configuration/runtime.py"),
        Path("study_targets/filesystem.py"),
    },
    "SenseAutoSplitConfig": {
        Path("composition/auto_split_provider.py"),
        Path("configuration/runtime.py"),
        Path("content/auto_split/service.py"),
        Path("deck_content/workflows/auto_split_review.py"),
    },
    "WebConfig": {
        Path("composition/web_provider.py"),
        Path("configuration/runtime.py"),
        Path("interfaces/web/app.py"),
        Path("interfaces/web/dependencies.py"),
        Path("interfaces/web/session.py"),
    },
}

OWNED_RUNTIME_CONFIG_ALIASES = {
    "OnboardingConfig": "_OnboardingConfig",
    "RuntimePathConfig": "_RuntimePathConfig",
    "SenseAutoSplitConfig": "_SenseAutoSplitConfig",
    "WebConfig": "_WebConfig",
}

CONFIGURATION_SYMBOL_OWNERS = {
    "WORKSPACE_ROOT": Path("configuration/runtime.py"),
    "RuntimeEnvironmentConfig": Path("configuration/runtime.py"),
    "AdditionalAnkiRuntimeConfig": Path("configuration/runtime.py"),
    "BotConfig": Path("configuration/runtime.py"),
    "SenseFallbackProviderConfig": Path("configuration/runtime.py"),
    "CorpusConfig": Path("configuration/runtime.py"),
    "CorpusServiceConfig": Path("configuration/runtime.py"),
    "DefinitionLookupConfig": Path("configuration/runtime.py"),
    "DictionaryConfig": Path("configuration/runtime.py"),
    "TatoebaConfig": Path("configuration/runtime.py"),
    "SenseMatchConfig": Path("configuration/runtime.py"),
    "TtsConfig": Path("configuration/runtime.py"),
    "AppConfig": Path("configuration/runtime.py"),
    "load_app_config": Path("configuration/runtime.py"),
    "load_bot_config": Path("configuration/runtime.py"),
    "load_release_revision": Path("configuration/runtime.py"),
}

# The Discord entrypoint has a separate bootstrap helper with the generic name
# ``load_runtime_environment``. Its configuration counterpart is still part of
# the exact runtime surface below, but is not globally name-unique.
CONFIGURATION_RUNTIME_PUBLIC_SYMBOLS = {
    *CONFIGURATION_SYMBOL_OWNERS,
    "load_runtime_environment",
}

STUDY_TARGET_DEFAULT_SYMBOL_OWNERS = {
    "LanguageProfileDefaults": Path("study_targets/defaults.py"),
    "StudyTargetDefaults": Path("study_targets/defaults.py"),
    "default_study_target_defaults": Path("study_targets/defaults.py"),
}

REMOVED_STUDY_TARGET_DEFAULT_SYMBOLS = {
    "LANGUAGE_DEFAULTS",
    "language_defaults",
}

DEFAULT_STUDY_TARGET_DEFAULTS_FACTORY_IMPORTERS = {
    Path("configuration/runtime.py"),
}

EXTERNAL_CALL_SYMBOL_OWNERS = {
    "ExternalCallFailureKind": Path("external/calls.py"),
    "ExternalCallFailureCode": Path("external/calls.py"),
    "ExternalCallError": Path("external/calls.py"),
    "resolve_external_call_timeout": Path("external/calls.py"),
    "external_call_failure_details": Path("external/calls.py"),
    "ExternalHttpRequest": Path("external/http.py"),
    "ExternalHttpResponse": Path("external/http.py"),
    "ExternalHttpByteStream": Path("external/http.py"),
    "ExternalHttpClient": Path("external/http.py"),
    "RequestsHttpClient": Path("external/requests_http.py"),
    "is_retryable_http_status": Path("external/http.py"),
}

REMOVED_EXTERNAL_CALL_SYMBOLS = {
    "classify_requests_exception",
}

REQUESTS_HTTP_CLIENT_PRODUCTION_IMPORTERS = {
    Path("anki_runtime/app.py"),
    Path("composition/content_provider.py"),
    Path("composition/local_ui.py"),
}

REQUESTS_HTTP_CLIENT_SCRIPT_IMPORTERS = {
    "audit_anki_usage_notes.py",
    "backfill_anki_sentence_audio.py",
    "evaluation/benchmark_sense_split_pipeline.py",
    "check_anki_duplicates.py",
    "check_anki_missing_media.py",
    "diagnostics/diagnose_sense_match.py",
    "diagnostics/diagnose_word_candidate.py",
    "evaluation/preview_sense_split.py",
    "propose_new_card_frequency_order.py",
    "evaluation/rate_sense_split_examples.py",
    "repair_anki_missing_media.py",
    "repair_anki_usage_notes.py",
    "repair_llm_examples.py",
    "synthesize_definition_from_zhwiki.py",
}

REQUESTS_PRODUCTION_IMPORTERS = {
    Path("anki_runtime/app.py"),
    Path("composition/content_provider.py"),
    Path("composition/local_ui.py"),
    Path("external/requests_http.py"),
}

OLLAMA_TRANSPORT_SYMBOL_OWNERS = {
    "OllamaChatClient": Path("content/llm/ollama.py"),
    "OllamaModelIdentity": Path("content/llm/ollama.py"),
    "ExternalHttpOllamaClient": Path("content/llm/ollama.py"),
}

REMOVED_OLLAMA_TRANSPORT_SYMBOLS = {
    "RequestsOllamaChatClient",
}

OBSERVABILITY_SYMBOL_OWNERS = {
    "AuditOutcome": Path("observability/audit.py"),
    "AuditContext": Path("observability/audit.py"),
    "AuditEventSink": Path("observability/audit.py"),
    "SqliteAuditEventStore": Path("observability/audit_store.py"),
    "ProviderEventContext": Path("observability/provider_events.py"),
    "ProviderEventSink": Path("observability/provider_events.py"),
    "elapsed_ms": Path("observability/provider_events.py"),
    "JsonStdoutProviderEventSink": Path("observability/provider_stdout.py"),
}

REMOVED_OBSERVABILITY_SYMBOLS = {
    "AuditEvent",
    "AuditLogger",
    "JsonStdoutProviderEventLogger",
    "ProviderEventLogger",
    "ProviderLogContext",
    "SqliteAuditLogger",
}

OBSERVABILITY_ADAPTER_IMPORTERS = {
    "anki_builder_app.observability.audit_store": {
        Path("composition/app_provider.py"),
        Path("persistence/unit_of_work.py"),
    },
    "anki_builder_app.observability.provider_stdout": {
        Path("composition/app_provider.py"),
    },
}

OBSERVABILITY_SCRIPT_ADAPTER_IMPORTERS = {
    "anki_builder_app.observability.provider_stdout": {
        "diagnostics/diagnose_word_candidate.py",
    },
}

CANONICAL_SQLITE_ADAPTER_MODULES = {
    "anki_builder_app.observability.audit_store",
    "anki_builder_app.persistence.unit_of_work",
    "anki_builder_app.registration.sqlite_repository",
    "anki_builder_app.study_targets.repository",
    "anki_builder_app.user_onboarding.repository",
    "anki_builder_app.user_sync.repository",
    "anki_builder_app.users.account_repository",
    "anki_builder_app.users.database",
    "anki_builder_app.users.identity_repository",
    "anki_builder_app.users.runtime_repository",
}

CANONICAL_MIGRATION_MODULES = {
    "anki_builder_app.persistence.bootstrap",
    "anki_builder_app.persistence.sqlite",
    "anki_builder_app.users.schema",
}

LOCAL_CORPUS_CONFIG_FIELDS = {
    "data_dir",
    "general_index_path",
    "literary_index_path",
    "mnbvc_index_path",
    "opus_local_index_path",
    "wmt_index_path",
    "word_frequency_db_path",
    "zhwiki_index_path",
}


class ArchitectureBoundaryTests(unittest.TestCase):
    """Keep dependency direction explicit while existing debt is removed."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        # One immutable source tree per class. Restore the helpers and release
        # all cached trees/facts on teardown, including assertion failures.
        app_root, scripts_root = APP_ROOT, SCRIPTS_ROOT
        excluded_dirs, excluded_files = set(EXCLUDED_PACKAGE_DIRS), set(EXCLUDED_FILES)
        excluded_scripts = set(EXCLUDED_SCRIPT_FILES)
        discover_app, discover_scripts = _production_python_files, _script_python_files
        production, scripts = tuple(discover_app()), tuple(discover_scripts())
        snapshot_paths = frozenset((*production, *scripts))

        def production_files() -> list[Path]:
            if (APP_ROOT == app_root and EXCLUDED_PACKAGE_DIRS == excluded_dirs
                    and EXCLUDED_FILES == excluded_files):
                return list(production)
            return discover_app()

        def script_files() -> list[Path]:
            if SCRIPTS_ROOT == scripts_root and EXCLUDED_SCRIPT_FILES == excluded_scripts:
                return list(scripts)
            return discover_scripts()

        cls.enterClassContext(patch(__name__ + "._production_python_files", production_files))
        cls.enterClassContext(patch(__name__ + "._script_python_files", script_files))
        parse = _syntax_tree
        parsed = cache(parse)
        cls.addClassCleanup(parsed.cache_clear)

        def syntax_tree(path: Path) -> ast.Module:
            return parsed(path) if path in snapshot_paths else parse(path)

        cls.enterClassContext(patch(__name__ + "._syntax_tree", syntax_tree))
        for name in ("_imported_modules", "_import_candidates", "_absolute_import_candidates"):
            original = globals()[name]

            @cache
            def facts(path: Path, original=original) -> tuple[str, ...]:
                return tuple(original(path))

            def imports(path: Path, facts=facts, original=original) -> Iterator[str]:
                return iter(facts(path)) if path in snapshot_paths else original(path)

            cls.addClassCleanup(facts.cache_clear)
            cls.enterClassContext(patch(__name__ + "." + name, imports))

    def test_application_root_module_inventory_only_shrinks(self) -> None:
        actual = sorted(path.name for path in APP_ROOT.glob("*.py"))

        self.assertEqual(
            actual,
            sorted(ROOT_MODULE_MIGRATION_INVENTORY),
            "move root modules into owning packages and shrink the inventory; "
            "do not add flat application modules",
        )

    def test_lower_level_packages_do_not_import_interfaces_or_composition(self) -> None:
        roots = (
            APP_ROOT / "audio",
            APP_ROOT / "content",
            APP_ROOT / "deck_content",
            APP_ROOT / "languages",
            APP_ROOT / "libs",
            APP_ROOT / "practice" / "domain",
        )
        offenders: list[str] = []
        for path in _python_files(roots):
            for imported in _imported_modules(path):
                if imported.startswith(
                    (
                        "anki_builder_app.composition",
                        "anki_builder_app.interfaces",
                    )
                ):
                    offenders.append(f"{_relative(path)} imports {imported}")

        self.assertEqual(offenders, [])

    def test_dishka_is_confined_to_the_composition_root(self) -> None:
        offenders: list[str] = []
        for path in _production_python_files():
            if _relative(path).parts[0] == "composition":
                continue
            for imported in _imported_modules(path):
                if imported == "dishka" or imported.startswith("dishka."):
                    offenders.append(f"{_relative(path)} imports {imported}")

        self.assertEqual(offenders, [])

    def test_web_does_not_add_discord_dependencies(self) -> None:
        actual = {
            imported
            for path in _python_files((APP_ROOT / "interfaces" / "web",))
            for imported in _imported_modules(path)
            if imported.startswith("anki_builder_app.interfaces.discord")
        }

        self.assertEqual(sorted(actual - WEB_DISCORD_IMPORT_BASELINE), [])

    def test_web_does_not_use_application_state_as_a_service_locator(self) -> None:
        offenders: list[str] = []
        for path in _python_files((APP_ROOT / "interfaces" / "web",)):
            for node in ast.walk(_syntax_tree(path)):
                if not isinstance(node, ast.Attribute) or node.attr != "state":
                    continue
                owner = node.value
                if isinstance(owner, ast.Attribute) and owner.attr == "app":
                    offenders.append(_relative(path).as_posix())

        self.assertEqual(sorted(set(offenders)), [])

    def test_modules_do_not_add_cross_module_private_imports(self) -> None:
        actual: set[tuple[str, str, str]] = set()
        for path in _production_python_files():
            module_name = _module_name(path)
            tree = _syntax_tree(path)
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom):
                    continue
                imported_module = _resolve_import_from(module_name, path, node)
                if not imported_module.startswith("anki_builder_app."):
                    continue
                for alias in node.names:
                    if alias.name.startswith("_"):
                        actual.add(
                            (_relative(path).as_posix(), imported_module, alias.name)
                        )

        unexpected = actual - PRIVATE_IMPORT_BASELINE
        self.assertEqual(sorted(unexpected), [])

    def test_split_package_roots_do_not_reexport_compatibility_apis(self) -> None:
        offenders: list[str] = []
        for relative in sorted(DIRECT_IMPORT_PACKAGE_ROOTS):
            path = APP_ROOT / relative
            statements = _syntax_tree(path).body
            if len(statements) != 1 or not _is_docstring_statement(statements[0]):
                offenders.append(relative.as_posix())

        self.assertEqual(offenders, [])

    def test_auto_split_core_symbols_have_exact_direct_owners(self) -> None:
        actual = {symbol: [] for symbol in AUTO_SPLIT_CORE_SYMBOL_OWNERS}
        for path in _production_python_files():
            relative = _relative(path)
            for statement in _syntax_tree(path).body:
                for name in _top_level_declared_names(statement):
                    if name in actual:
                        actual[name].append(relative)
                if not (
                    path.name == "__init__.py"
                    and isinstance(statement, ast.ImportFrom)
                ):
                    continue
                for alias in statement.names:
                    if alias.name in actual:
                        actual[alias.name].append(relative)

        self.assertEqual(
            actual,
            {
                symbol: [owner]
                for symbol, owner in AUTO_SPLIT_CORE_SYMBOL_OWNERS.items()
            },
        )

    def test_auto_split_review_symbols_have_exact_direct_owners(self) -> None:
        actual = {symbol: [] for symbol in AUTO_SPLIT_REVIEW_SYMBOL_OWNERS}
        for path in _production_python_files():
            relative = _relative(path)
            for statement in _syntax_tree(path).body:
                for name in _top_level_declared_names(statement):
                    if name in actual:
                        actual[name].append(relative)

        self.assertEqual(
            actual,
            {
                symbol: [owner]
                for symbol, owner in AUTO_SPLIT_REVIEW_SYMBOL_OWNERS.items()
            },
        )

    def test_auto_split_review_uses_typed_eligibility_and_has_no_anki_boundary(
        self,
    ) -> None:
        path = APP_ROOT / "deck_content" / "workflows" / "auto_split_review.py"
        source = path.read_text(encoding="utf-8")
        imports = _imported_modules(path)

        self.assertNotIn("disabled_reason", source)
        self.assertFalse(
            any(
                imported.startswith("anki_builder_app.anki_runtime")
                or imported.startswith("anki_builder_app.libs.anki_connect")
                for imported in imports
            )
        )

    def test_auto_split_core_has_only_its_narrow_content_dependencies(self) -> None:
        actual = {
            imported
            for relative in AUTO_SPLIT_PURE_CORE_MODULES
            for path in (APP_ROOT / relative,)
            for imported in _imported_modules(path)
            if imported.startswith("anki_builder_app.")
            and not imported.startswith("anki_builder_app.content.auto_split")
        }

        self.assertEqual(actual, AUTO_SPLIT_CORE_ALLOWED_FIRST_PARTY_IMPORTS)

    def test_auto_split_runtime_has_no_upper_layer_or_requests_dependency(self) -> None:
        forbidden_prefixes = (
            "anki_builder_app.anki_runtime",
            "anki_builder_app.deck_content",
            "anki_builder_app.interfaces",
            "requests",
        )
        offenders = [
            f"{_relative(path).as_posix()} imports {imported}"
            for path in _python_files((APP_ROOT / "content" / "auto_split",))
            for imported in _imported_modules(path)
            if imported.startswith(forbidden_prefixes)
        ]

        self.assertEqual(offenders, [])

    def test_superseded_modules_stay_deleted(self) -> None:
        existing = sorted(
            relative.as_posix()
            for relative in REMOVED_COMPATIBILITY_MODULES
            if (APP_ROOT / relative).exists()
        )

        self.assertEqual(existing, [])

    def test_study_target_persistence_has_one_owner_per_symbol(self) -> None:
        actual = {symbol: [] for symbol in STUDY_TARGET_PERSISTENCE_OWNERS}
        for path in _production_python_files():
            for statement in _syntax_tree(path).body:
                if not isinstance(
                    statement,
                    (ast.AsyncFunctionDef, ast.ClassDef, ast.FunctionDef),
                ):
                    continue
                if statement.name in actual:
                    actual[statement.name].append(_relative(path))
        users_root = APP_ROOT / "users" / "__init__.py"
        for statement in _syntax_tree(users_root).body:
            if not isinstance(statement, ast.ImportFrom):
                continue
            for alias in statement.names:
                if alias.name in actual:
                    actual[alias.name].append(_relative(users_root))

        expected = {
            symbol: [owner]
            for symbol, owner in STUDY_TARGET_PERSISTENCE_OWNERS.items()
        }
        self.assertEqual(actual, expected)

    def test_canonical_unit_of_work_has_one_owner_per_symbol(self) -> None:
        actual = {symbol: [] for symbol in CANONICAL_UNIT_OF_WORK_OWNERS}
        for path in _production_python_files():
            for statement in _syntax_tree(path).body:
                if isinstance(statement, ast.ClassDef) and statement.name in actual:
                    actual[statement.name].append(_relative(path))
                    continue
                if not (
                    path.name == "__init__.py"
                    and isinstance(statement, ast.ImportFrom)
                ):
                    continue
                for alias in statement.names:
                    if alias.name in actual:
                        actual[alias.name].append(_relative(path))

        expected = {
            symbol: [owner]
            for symbol, owner in CANONICAL_UNIT_OF_WORK_OWNERS.items()
        }
        self.assertEqual(actual, expected)

    def test_observability_symbols_have_one_owner_without_legacy_aliases(
        self,
    ) -> None:
        actual = {symbol: [] for symbol in OBSERVABILITY_SYMBOL_OWNERS}
        removed: list[tuple[str, Path]] = []
        for path in _production_python_files():
            relative = _relative(path)
            for statement in _syntax_tree(path).body:
                for name in _top_level_declared_names(statement):
                    if name in actual:
                        actual[name].append(relative)
                    if name in REMOVED_OBSERVABILITY_SYMBOLS:
                        removed.append((name, relative))
                if not (
                    path.name == "__init__.py"
                    and isinstance(statement, ast.ImportFrom)
                ):
                    continue
                for alias in statement.names:
                    if alias.name in actual:
                        actual[alias.name].append(relative)
                    if alias.name in REMOVED_OBSERVABILITY_SYMBOLS:
                        removed.append((alias.name, relative))

        expected = {
            symbol: [owner]
            for symbol, owner in OBSERVABILITY_SYMBOL_OWNERS.items()
        }
        self.assertEqual(actual, expected)
        self.assertEqual(removed, [])

    def test_concurrency_symbols_have_one_owner_without_reexports(self) -> None:
        actual = {symbol: [] for symbol in CONCURRENCY_SYMBOL_OWNERS}
        for path in _production_python_files():
            relative = _relative(path)
            for statement in _syntax_tree(path).body:
                for name in _top_level_declared_names(statement):
                    if name in actual:
                        actual[name].append(relative)
                if not (
                    path.name == "__init__.py"
                    and isinstance(statement, ast.ImportFrom)
                ):
                    continue
                for alias in statement.names:
                    if alias.name in actual:
                        actual[alias.name].append(relative)

        expected = {
            symbol: [owner]
            for symbol, owner in CONCURRENCY_SYMBOL_OWNERS.items()
        }
        self.assertEqual(actual, expected)

    def test_blocking_work_config_importers_and_old_owner_alias_are_explicit(
        self,
    ) -> None:
        actual = {
            _relative(path)
            for path in _production_python_files()
            if _imports_absolute_symbol(
                path,
                "anki_builder_app.concurrency.config",
                "BlockingWorkConfig",
            )
        }
        runtime = APP_ROOT / "configuration" / "runtime.py"
        runtime_aliases = [
            alias.asname
            for node in ast.walk(_syntax_tree(runtime))
            if isinstance(node, ast.ImportFrom)
            and node.module == "anki_builder_app.concurrency.config"
            for alias in node.names
            if alias.name == "BlockingWorkConfig"
        ]

        self.assertEqual(actual, BLOCKING_WORK_CONFIG_IMPORTERS)
        self.assertEqual(runtime_aliases, ["_BlockingWorkConfig"])

    def test_registration_config_symbols_have_one_owner_without_reexports(
        self,
    ) -> None:
        actual = {symbol: [] for symbol in REGISTRATION_CONFIG_SYMBOL_OWNERS}
        for path in _production_python_files():
            relative = _relative(path)
            for statement in _syntax_tree(path).body:
                for name in _top_level_declared_names(statement):
                    if name in actual:
                        actual[name].append(relative)
                if not (
                    path.name == "__init__.py"
                    and isinstance(statement, ast.ImportFrom)
                ):
                    continue
                for alias in statement.names:
                    if alias.name in actual:
                        actual[alias.name].append(relative)

        expected = {
            symbol: [owner]
            for symbol, owner in REGISTRATION_CONFIG_SYMBOL_OWNERS.items()
        }
        self.assertEqual(actual, expected)

    def test_registration_config_importers_and_old_owner_aliases_are_explicit(
        self,
    ) -> None:
        actual = {
            symbol: {
                _relative(path)
                for path in _production_python_files()
                if _imports_absolute_symbol(
                    path,
                    "anki_builder_app.registration.config",
                    symbol,
                )
            }
            for symbol in REGISTRATION_CONFIG_SYMBOL_OWNERS
        }
        runtime = APP_ROOT / "configuration" / "runtime.py"
        runtime_aliases = sorted(
            (alias.name, alias.asname)
            for node in ast.walk(_syntax_tree(runtime))
            if isinstance(node, ast.ImportFrom)
            and node.module == "anki_builder_app.registration.config"
            for alias in node.names
            if alias.name in REGISTRATION_CONFIG_SYMBOL_OWNERS
        )

        self.assertEqual(actual, REGISTRATION_CONFIG_IMPORTERS)
        self.assertEqual(
            runtime_aliases,
            [
                ("RegistrationConfig", "_RegistrationConfig"),
                (
                    "RegistrationInstanceConfig",
                    "_RegistrationInstanceConfig",
                ),
            ],
        )

    def test_discord_runtime_config_has_one_owner_and_explicit_importers(
        self,
    ) -> None:
        symbol = "DiscordRuntimeConfig"
        owners: list[Path] = []
        for path in _production_python_files():
            relative = _relative(path)
            for statement in _syntax_tree(path).body:
                if symbol in _top_level_declared_names(statement):
                    owners.append(relative)
                if not (
                    path.name == "__init__.py"
                    and isinstance(statement, ast.ImportFrom)
                ):
                    continue
                if any(alias.name == symbol for alias in statement.names):
                    owners.append(relative)

        importers = {
            _relative(path)
            for path in _production_python_files()
            if _imports_absolute_symbol(
                path,
                "anki_builder_app.interfaces.discord.config",
                symbol,
            )
        }
        runtime = APP_ROOT / "configuration" / "runtime.py"
        runtime_aliases = [
            alias.asname
            for node in ast.walk(_syntax_tree(runtime))
            if isinstance(node, ast.ImportFrom)
            and node.module == "anki_builder_app.interfaces.discord.config"
            for alias in node.names
            if alias.name == symbol
        ]

        self.assertEqual(
            owners,
            [DISCORD_RUNTIME_CONFIG_SYMBOL_OWNERS[symbol]],
        )
        self.assertEqual(importers, DISCORD_RUNTIME_CONFIG_IMPORTERS)
        self.assertEqual(runtime_aliases, ["_DiscordRuntimeConfig"])

    def test_feature_runtime_configs_have_exact_owners_and_importers(
        self,
    ) -> None:
        owners = {symbol: [] for symbol in OWNED_RUNTIME_CONFIG_SYMBOLS}
        for path in _production_python_files():
            relative = _relative(path)
            for statement in _syntax_tree(path).body:
                for name in _top_level_declared_names(statement):
                    if name in owners:
                        owners[name].append(relative)
                if not (
                    path.name == "__init__.py"
                    and isinstance(statement, ast.ImportFrom)
                ):
                    continue
                for alias in statement.names:
                    if alias.name in owners:
                        owners[alias.name].append(relative)

        importers = {
            symbol: {
                _relative(path)
                for path in _production_python_files()
                if _imports_symbol(path, module, symbol)
            }
            for symbol, module in {
                "OnboardingConfig": "anki_builder_app.user_onboarding.config",
                "RuntimePathConfig": "anki_builder_app.configuration.paths",
                "SenseAutoSplitConfig": "anki_builder_app.content.auto_split.config",
                "WebConfig": "anki_builder_app.interfaces.web.config",
            }.items()
        }
        runtime = APP_ROOT / "configuration" / "runtime.py"
        runtime_aliases = {
            alias.name: alias.asname
            for node in ast.walk(_syntax_tree(runtime))
            if isinstance(node, ast.ImportFrom)
            for alias in node.names
            if alias.name in OWNED_RUNTIME_CONFIG_SYMBOLS
        }
        path_component_owners = [
            _relative(path)
            for path in _production_python_files()
            for statement in _syntax_tree(path).body
            if "_path_component" in _top_level_declared_names(statement)
        ]

        self.assertEqual(
            owners,
            {
                symbol: [owner]
                for symbol, owner in OWNED_RUNTIME_CONFIG_SYMBOLS.items()
            },
        )
        self.assertEqual(importers, OWNED_RUNTIME_CONFIG_IMPORTERS)
        self.assertEqual(runtime_aliases, OWNED_RUNTIME_CONFIG_ALIASES)
        self.assertEqual(
            path_component_owners,
            [Path("configuration/paths.py")],
        )

    def test_configuration_symbols_have_one_owner_without_reexports(self) -> None:
        actual = {symbol: [] for symbol in CONFIGURATION_SYMBOL_OWNERS}
        for path in _production_python_files():
            relative = _relative(path)
            for statement in _syntax_tree(path).body:
                for name in _top_level_declared_names(statement):
                    if name in actual:
                        actual[name].append(relative)
                if not (
                    path.name == "__init__.py"
                    and isinstance(statement, ast.ImportFrom)
                ):
                    continue
                for alias in statement.names:
                    if alias.name in actual:
                        actual[alias.name].append(relative)

        expected = {
            symbol: [owner]
            for symbol, owner in CONFIGURATION_SYMBOL_OWNERS.items()
        }
        self.assertEqual(actual, expected)

    def test_configuration_runtime_declares_its_exact_public_surface(self) -> None:
        runtime = APP_ROOT / "configuration" / "runtime.py"
        actual = {
            name
            for statement in _syntax_tree(runtime).body
            for name in _top_level_declared_names(statement)
            if not name.startswith("_")
        }

        self.assertEqual(actual, CONFIGURATION_RUNTIME_PUBLIC_SYMBOLS)

    def test_study_target_default_symbols_have_one_owner_without_reexports(
        self,
    ) -> None:
        actual = {symbol: [] for symbol in STUDY_TARGET_DEFAULT_SYMBOL_OWNERS}
        removed: list[tuple[str, Path]] = []
        for path in _production_python_files():
            relative = _relative(path)
            tree = _syntax_tree(path)
            for statement in tree.body:
                for name in _top_level_declared_names(statement):
                    if name in actual:
                        actual[name].append(relative)
                    if name in REMOVED_STUDY_TARGET_DEFAULT_SYMBOLS:
                        removed.append((name, relative))
                if not (
                    path.name == "__init__.py"
                    and isinstance(statement, ast.ImportFrom)
                ):
                    continue
                for alias in statement.names:
                    if alias.name in actual:
                        actual[alias.name].append(relative)
            for statement in ast.walk(tree):
                if not isinstance(statement, ast.ImportFrom):
                    continue
                for alias in statement.names:
                    if alias.name in REMOVED_STUDY_TARGET_DEFAULT_SYMBOLS:
                        removed.append((alias.name, relative))

        expected = {
            symbol: [owner]
            for symbol, owner in STUDY_TARGET_DEFAULT_SYMBOL_OWNERS.items()
        }
        self.assertEqual(actual, expected)
        self.assertEqual(removed, [])

    def test_default_study_target_catalog_factory_is_bootstrap_only(self) -> None:
        actual = {
            _relative(path)
            for path in _production_python_files()
            if _imports_absolute_symbol(
                path,
                "anki_builder_app.study_targets.defaults",
                "default_study_target_defaults",
            )
        }

        self.assertEqual(
            actual,
            DEFAULT_STUDY_TARGET_DEFAULTS_FACTORY_IMPORTERS,
        )

    def test_external_call_symbols_have_one_owner_without_reexports(self) -> None:
        actual = {symbol: [] for symbol in EXTERNAL_CALL_SYMBOL_OWNERS}
        removed: list[tuple[str, Path]] = []
        for path in _production_python_files():
            relative = _relative(path)
            tree = _syntax_tree(path)
            for statement in tree.body:
                for name in _top_level_declared_names(statement):
                    if name in actual:
                        actual[name].append(relative)
                    if name in REMOVED_EXTERNAL_CALL_SYMBOLS:
                        removed.append((name, relative))
                if not (
                    path.name == "__init__.py"
                    and isinstance(statement, ast.ImportFrom)
                ):
                    continue
                for alias in statement.names:
                    if alias.name in actual:
                        actual[alias.name].append(relative)
            for statement in ast.walk(tree):
                if not isinstance(statement, ast.ImportFrom):
                    continue
                for alias in statement.names:
                    if alias.name in REMOVED_EXTERNAL_CALL_SYMBOLS:
                        removed.append((alias.name, relative))

        expected = {
            symbol: [owner]
            for symbol, owner in EXTERNAL_CALL_SYMBOL_OWNERS.items()
        }
        self.assertEqual(actual, expected)
        self.assertEqual(removed, [])

    def test_requests_http_client_importers_are_explicit(self) -> None:
        production_importers = {
            _relative(path)
            for path in _production_python_files()
            if any(_imports_absolute_symbol(
                path,
                "anki_builder_app.external.requests_http",
                symbol,
            ) for symbol in ("RequestsHttpClient", "WorkerRequestsHttpClient"))
        }
        script_importers = {
            path.relative_to(SCRIPTS_ROOT).as_posix()
            for path in _script_python_files()
            if _imports_absolute_symbol(
                path,
                "anki_builder_app.external.requests_http",
                "RequestsHttpClient",
            )
        }

        self.assertEqual(
            production_importers,
            REQUESTS_HTTP_CLIENT_PRODUCTION_IMPORTERS,
        )
        self.assertEqual(
            script_importers,
            REQUESTS_HTTP_CLIENT_SCRIPT_IMPORTERS,
        )

    def test_requests_dependency_is_confined_to_explicit_adapters(self) -> None:
        actual = {
            _relative(path)
            for path in _production_python_files()
            if any(
                imported == "requests" or imported.startswith("requests.")
                for imported in _imported_modules(path)
            )
        }

        self.assertEqual(actual, REQUESTS_PRODUCTION_IMPORTERS)

    def test_ollama_transport_has_one_neutral_owner_without_retired_names(
        self,
    ) -> None:
        owners = {symbol: [] for symbol in OLLAMA_TRANSPORT_SYMBOL_OWNERS}
        retired: list[tuple[str, Path]] = []
        for path in (*_production_python_files(), *_script_python_files()):
            relative = (
                _relative(path)
                if path.is_relative_to(APP_ROOT)
                else path.relative_to(REPO_ROOT)
            )
            tree = _syntax_tree(path)
            for statement in tree.body:
                for name in _top_level_declared_names(statement):
                    if name in owners:
                        owners[name].append(relative)
                    if name in REMOVED_OLLAMA_TRANSPORT_SYMBOLS:
                        retired.append((name, relative))
            for statement in ast.walk(tree):
                if not isinstance(statement, ast.ImportFrom):
                    continue
                for alias in statement.names:
                    if alias.name in REMOVED_OLLAMA_TRANSPORT_SYMBOLS:
                        retired.append((alias.name, relative))

        self.assertEqual(
            owners,
            {
                symbol: [owner]
                for symbol, owner in OLLAMA_TRANSPORT_SYMBOL_OWNERS.items()
            },
        )
        self.assertEqual(retired, [])

    def test_concrete_observability_adapters_stay_at_explicit_boundaries(
        self,
    ) -> None:
        offenders: list[str] = []
        for path in _production_python_files():
            relative = _relative(path)
            imported = set(_import_candidates(path))
            for adapter, allowed in OBSERVABILITY_ADAPTER_IMPORTERS.items():
                if adapter in imported and relative not in allowed:
                    offenders.append(f"{relative.as_posix()} imports {adapter}")

        for path in _script_python_files():
            imported = set(_absolute_import_candidates(path))
            for adapter in OBSERVABILITY_ADAPTER_IMPORTERS:
                allowed = OBSERVABILITY_SCRIPT_ADAPTER_IMPORTERS.get(adapter, set())
                relative = path.relative_to(SCRIPTS_ROOT).as_posix()
                if adapter in imported and relative not in allowed:
                    offenders.append(f"scripts/{relative} imports {adapter}")

        self.assertEqual(offenders, [])

    def test_import_graph_does_not_add_cycles(self) -> None:
        graph = _application_import_graph()
        cycles = {
            frozenset(component) for component in _strongly_connected_components(graph)
        }

        unexpected = cycles - IMPORT_CYCLE_BASELINE
        self.assertEqual(sorted((sorted(cycle) for cycle in unexpected)), [])

    def test_environment_access_does_not_spread_to_new_modules(self) -> None:
        actual = {
            _relative(path).as_posix()
            for path in _production_python_files()
            if _reads_environment(path)
        }

        self.assertEqual(sorted(actual - ENVIRONMENT_READER_BASELINE), [])

    def test_live_corpus_paths_are_owned_only_by_the_corpus_runtime(self) -> None:
        offenders: list[str] = []
        for path in _production_python_files():
            relative = _relative(path)
            if (
                relative == Path("configuration/runtime.py")
                or relative.parts[0] == "corpus_runtime"
            ):
                continue
            for node in ast.walk(_syntax_tree(path)):
                if not isinstance(node, ast.Attribute):
                    continue
                owner = node.value
                if (
                    node.attr in LOCAL_CORPUS_CONFIG_FIELDS
                    and isinstance(owner, ast.Attribute)
                    and owner.attr == "corpus"
                ):
                    offenders.append(relative.as_posix())

        self.assertEqual(sorted(set(offenders)), [])

    def test_only_gateway_owns_direct_ankiconnect_transport(
        self,
    ) -> None:
        offenders: list[str] = []
        for path in sorted(APP_ROOT.rglob("*.py")):
            relative = _relative(path)
            if relative.parts[0] == "anki_runtime" or relative.parts[:2] == (
                "libs",
                "anki_connect",
            ):
                continue
            tree = _syntax_tree(path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported_modules = sorted(
                        alias.name
                        for alias in node.names
                        if alias.name in ANKI_TRANSPORT_MODULES
                    )
                    if imported_modules:
                        offenders.append(
                            f"{relative.as_posix()} imports "
                            f"{', '.join(imported_modules)} as modules"
                        )
                    continue
                if not isinstance(node, ast.ImportFrom):
                    continue
                imported_module = _resolve_import_from(
                    _module_name(path),
                    path,
                    node,
                )
                imported_package_modules = sorted(
                    alias.name
                    for alias in node.names
                    if (
                        imported_module == "anki_builder_app.libs"
                        and alias.name == "anki_connect"
                    )
                    or (
                        imported_module == "anki_builder_app.libs.anki_connect"
                        and alias.name in {"client", "factory"}
                    )
                )
                if imported_package_modules:
                    offenders.append(
                        f"{relative.as_posix()} imports "
                        f"{', '.join(imported_package_modules)} as modules"
                    )
                    continue
                if imported_module not in ANKI_TRANSPORT_MODULES:
                    continue
                owned = sorted(
                    alias.name
                    for alias in node.names
                    if alias.name in ANKI_TRANSPORT_OWNER_SYMBOLS
                )
                if owned:
                    offenders.append(
                        f"{relative.as_posix()} imports {', '.join(owned)}"
                    )

        self.assertEqual(offenders, [])

    def test_interface_adapters_do_not_import_canonical_sqlite_adapters(
        self,
    ) -> None:
        offenders: list[str] = []
        roots = (APP_ROOT / "interfaces",)
        for path in _python_files(roots):
            for imported in _import_candidates(path):
                if (
                    imported in CANONICAL_SQLITE_ADAPTER_MODULES
                    or imported in CANONICAL_MIGRATION_MODULES
                    or imported.startswith("anki_builder_app.users.legacy_")
                ):
                    offenders.append(f"{_relative(path)} imports {imported}")

        self.assertEqual(offenders, [])

    def test_application_adapters_are_confined_to_composition(self) -> None:
        offenders: list[str] = []
        for path in _production_python_files():
            relative = _relative(path)
            if relative.parts[0] == "composition":
                continue
            imported_adapters = sorted(
                COMPOSITION_OWNED_ADAPTER_MODULES.intersection(
                    _import_candidates(path)
                )
            )
            if imported_adapters:
                offenders.append(
                    f"{relative.as_posix()} imports {', '.join(imported_adapters)}"
                )

        self.assertEqual(offenders, [])

    def test_study_target_consumers_do_not_own_runtime_policy(self) -> None:
        consumers = (
            APP_ROOT / "administration" / "users.py",
            APP_ROOT / "study_targets" / "lifecycle.py",
        )
        forbidden = {"anki_builder_app.configuration.runtime", "shutil"}
        offenders = [
            f"{_relative(path).as_posix()} imports {imported}"
            for path in consumers
            for imported in _import_candidates(path)
            if imported in forbidden
        ]

        self.assertEqual(offenders, [])

    def test_canonical_database_connections_stay_in_persistence_owners(
        self,
    ) -> None:
        allowed = {
            Path("administration/operator_sessions.py"),
            Path("observability/audit_store.py"),
            Path("persistence/bootstrap.py"),
            Path("persistence/unit_of_work.py"),
            Path("registration/sqlite_repository.py"),
            Path("user_onboarding/repository.py"),
            Path("user_sync/repository.py"),
            Path("users/database.py"),
            Path("users/sqlite_base.py"),
        }
        offenders: list[str] = []
        for path in _production_python_files():
            relative = _relative(path)
            if relative in allowed:
                continue
            tree = _syntax_tree(path)
            imports_runtime_database = _imports_runtime_database(path, tree)
            for node in ast.walk(tree):
                if _opens_runtime_database(
                    node,
                    imports_runtime_database=imports_runtime_database,
                ):
                    offenders.append(relative.as_posix())

        self.assertEqual(sorted(set(offenders)), [])

    def test_quality_configuration_covers_the_application(
        self,
    ) -> None:
        pyproject = tomllib.loads(
            (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        )
        self.assertEqual(pyproject["project"]["requires-python"], ">=3.11,<3.12")
        uv_lock = tomllib.loads(
            (REPO_ROOT / "uv.lock").read_text(encoding="utf-8")
        )
        self.assertEqual(uv_lock["requires-python"], "==3.11.*")
        self.assertEqual(
            (REPO_ROOT / ".python-version").read_text(encoding="utf-8").strip(),
            "3.11",
        )
        mypy = pyproject["tool"]["mypy"]
        self.assertEqual(mypy["python_version"], "3.11")
        self.assertEqual(mypy["files"], ["anki_builder_app"])
        self.assertNotIn("follow_imports", mypy)
        self.assertEqual(mypy.get("exclude", []), [])
        self.assertEqual(mypy.get("overrides", []), [])
        self.assertEqual(pyproject["tool"]["ruff"].get("extend-exclude", []), [])
        self.assertEqual(pyproject["tool"]["ruff"]["target-version"], "py311")
        self.assertIn("B", pyproject["tool"]["ruff"]["lint"]["select"])
        coverage_omit = pyproject["tool"]["coverage"]["run"]["omit"]
        self.assertNotIn("scripts/*", coverage_omit)
        self.assertFalse(
            any(path.startswith("anki_builder_app/") for path in coverage_omit)
        )
        self.assertNotIn("fail_under", pyproject["tool"]["coverage"]["report"])

    def test_first_party_scripts_use_package_entrypoints(self) -> None:
        self.assertTrue((SCRIPTS_ROOT / "__init__.py").is_file())
        pyproject = tomllib.loads(
            (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        )
        configured_exclusions = {
            Path(value).relative_to("scripts").as_posix()
            for value in pyproject["tool"]["ruff"].get("extend-exclude", [])
            if Path(value).parts[0] == "scripts"
        }
        self.assertEqual(configured_exclusions, EXCLUDED_SCRIPT_FILES)
        self.assertEqual(
            {
                path.relative_to(SCRIPTS_ROOT).as_posix()
                for path in SCRIPTS_ROOT.rglob("*.py")
            } & EXCLUDED_SCRIPT_FILES,
            EXCLUDED_SCRIPT_FILES,
        )
        offenders = [
            path.relative_to(SCRIPTS_ROOT).as_posix()
            for path in _script_python_files()
            if any(
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "sys"
                and node.attr == "path"
                for node in ast.walk(_syntax_tree(path))
            )
        ]

        self.assertEqual(offenders, [])

    def test_production_never_imports_offline_evidence_scripts(self) -> None:
        offenders = [
            _relative(path).as_posix()
            for path in _production_python_files()
            if any(
                imported == "scripts" or imported.startswith("scripts.")
                for imported in _imported_modules(path)
            )
        ]

        self.assertEqual(offenders, [])


class ArchitectureSnapshotTests(unittest.TestCase):
    def test_fresh_class_scopes_discover_changes_and_restore_fixture_readers(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            app, scripts = root / "app", root / "scripts"
            app.mkdir()
            scripts.mkdir()
            source = app / "example.py"
            fixture = root / "fixture.py"
            original_parse = _syntax_tree
            original_inventory = _production_python_files
            with patch(__name__ + ".APP_ROOT", app), patch(__name__ + ".SCRIPTS_ROOT", scripts):
                for imported in ("os", "sys"):
                    source.write_text(f"import {imported}\n", encoding="utf-8")
                    ArchitectureBoundaryTests.setUpClass()
                    try:
                        self.assertEqual(_production_python_files(), [source])
                        self.assertEqual(tuple(_imported_modules(source)), (imported,))
                        for value in (1, 2):
                            fixture.write_text(f"value = {value}\n", encoding="utf-8")
                            self.assertEqual(_syntax_tree(fixture).body[0].value.value, value)
                    finally:
                        ArchitectureBoundaryTests.doClassCleanups()
                    self.assertIs(_syntax_tree, original_parse)
                    self.assertIs(_production_python_files, original_inventory)


def _production_python_files() -> list[Path]:
    paths: list[Path] = []
    for path in APP_ROOT.rglob("*.py"):
        relative = _relative(path)
        if relative.parts[0] in EXCLUDED_PACKAGE_DIRS or relative in EXCLUDED_FILES:
            continue
        paths.append(path)
    return sorted(paths)


def _script_python_files() -> list[Path]:
    return sorted(
        path
        for path in SCRIPTS_ROOT.rglob("*.py")
        if path.relative_to(SCRIPTS_ROOT).as_posix() not in EXCLUDED_SCRIPT_FILES
    )


def _python_files(roots: Iterable[Path]) -> list[Path]:
    selected_roots = tuple(roots)
    return [
        path for path in _production_python_files()
        if any(path.is_relative_to(root) for root in selected_roots)
    ]


def _relative(path: Path) -> Path:
    return path.relative_to(APP_ROOT)


def _module_name(path: Path) -> str:
    parts = list(_relative(path).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(("anki_builder_app", *parts))


def _syntax_tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))


def _imported_modules(path: Path) -> Iterator[str]:
    module_name = _module_name(path)
    for node in ast.walk(_syntax_tree(path)):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported = _resolve_import_from(module_name, path, node)
            if imported:
                yield imported


def _resolve_import_from(module_name: str, path: Path, node: ast.ImportFrom) -> str:
    if node.level == 0:
        return node.module or ""

    package_parts = module_name.split(".")
    if path.name != "__init__.py":
        package_parts.pop()
    parent_count = node.level - 1
    if parent_count:
        package_parts = package_parts[:-parent_count]
    if node.module:
        package_parts.extend(node.module.split("."))
    return ".".join(package_parts)


def _is_docstring_statement(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def _top_level_declared_names(statement: ast.stmt) -> Iterator[str]:
    if isinstance(
        statement,
        (ast.AsyncFunctionDef, ast.ClassDef, ast.FunctionDef),
    ):
        yield statement.name
        return
    if isinstance(statement, ast.Assign):
        for target in statement.targets:
            if isinstance(target, ast.Name):
                yield target.id
        return
    if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
        yield statement.target.id


def _application_import_graph() -> dict[str, set[str]]:
    modules = {_module_name(path): path for path in _production_python_files()}
    graph = {module: set() for module in modules}
    ordered_modules = sorted(modules, key=len, reverse=True)

    for module, path in modules.items():
        for imported in _import_candidates(path):
            target = next(
                (
                    candidate
                    for candidate in ordered_modules
                    if imported == candidate or imported.startswith(f"{candidate}.")
                ),
                None,
            )
            if target is not None and target != module:
                graph[module].add(target)
    return graph


def _import_candidates(path: Path) -> Iterator[str]:
    """Yield module candidates, including `from package import module` aliases."""

    module_name = _module_name(path)
    for node in ast.walk(_syntax_tree(path)):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
            continue
        if not isinstance(node, ast.ImportFrom):
            continue
        imported = _resolve_import_from(module_name, path, node)
        if not imported:
            continue
        yield imported
        for alias in node.names:
            if alias.name != "*":
                yield f"{imported}.{alias.name}"


def _absolute_import_candidates(path: Path) -> Iterator[str]:
    """Yield absolute import candidates for standalone Python files."""

    for node in ast.walk(_syntax_tree(path)):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
            continue
        if not isinstance(node, ast.ImportFrom) or node.level != 0 or not node.module:
            continue
        yield node.module
        for alias in node.names:
            if alias.name != "*":
                yield f"{node.module}.{alias.name}"


def _imports_absolute_symbol(path: Path, module: str, symbol: str) -> bool:
    return any(
        isinstance(node, ast.ImportFrom)
        and node.level == 0
        and node.module == module
        and any(alias.name == symbol for alias in node.names)
        for node in ast.walk(_syntax_tree(path))
    )


def _imports_symbol(path: Path, module: str, symbol: str) -> bool:
    module_name = _module_name(path)
    return any(
        isinstance(node, ast.ImportFrom)
        and _resolve_import_from(module_name, path, node) == module
        and any(alias.name == symbol for alias in node.names)
        for node in ast.walk(_syntax_tree(path))
    )


def _strongly_connected_components(
    graph: dict[str, set[str]],
) -> list[tuple[str, ...]]:
    index = 0
    indices: dict[str, int] = {}
    lowlinks: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    components: list[tuple[str, ...]] = []

    def visit(node: str) -> None:
        nonlocal index
        indices[node] = index
        lowlinks[node] = index
        index += 1
        stack.append(node)
        on_stack.add(node)

        for dependency in graph[node]:
            if dependency not in indices:
                visit(dependency)
                lowlinks[node] = min(lowlinks[node], lowlinks[dependency])
            elif dependency in on_stack:
                lowlinks[node] = min(lowlinks[node], indices[dependency])

        if lowlinks[node] != indices[node]:
            return
        component: list[str] = []
        while True:
            dependency = stack.pop()
            on_stack.remove(dependency)
            component.append(dependency)
            if dependency == node:
                break
        if len(component) > 1:
            components.append(tuple(sorted(component)))

    for node in graph:
        if node not in indices:
            visit(node)
    return components


def _reads_environment(path: Path) -> bool:
    tree = _syntax_tree(path)
    os_aliases = {"os"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "os":
                    os_aliases.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            if any(alias.name in {"environ", "getenv"} for alias in node.names):
                return True

    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in {"load_dotenv", "dotenv_values"}:
            return True
        if not isinstance(node, ast.Attribute):
            continue
        if isinstance(node.value, ast.Name) and node.value.id in os_aliases:
            if node.attr in {"environ", "getenv"}:
                return True
    return False


def _imports_runtime_database(path: Path, tree: ast.Module) -> bool:
    module_name = _module_name(path)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(
                alias.name == RUNTIME_DATABASE_MODULE
                for alias in node.names
            ):
                return True
            continue
        if not isinstance(node, ast.ImportFrom):
            continue
        imported_module = _resolve_import_from(module_name, path, node)
        if imported_module == RUNTIME_DATABASE_MODULE and any(
            alias.name == "RuntimeDatabase" for alias in node.names
        ):
            return True
        if (
            imported_module == "anki_builder_app.users"
            and any(alias.name == "database" for alias in node.names)
        ):
            return True
    return False


def _opens_runtime_database(
    node: ast.AST,
    *,
    imports_runtime_database: bool,
) -> bool:
    if (
        not isinstance(node, ast.Call)
        or not isinstance(node.func, ast.Attribute)
        or node.func.attr != "connect"
    ):
        return False
    if imports_runtime_database:
        return True
    owner = node.func.value
    if isinstance(owner, ast.Name):
        return owner.id in {"database", "runtime_database"}
    return isinstance(owner, ast.Attribute) and owner.attr in {
        "database",
        "runtime_database",
    }


if __name__ == "__main__":
    unittest.main()
