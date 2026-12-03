"""Tests for split-rebuild stage composition."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.interfaces.discord.workflows.rebuild_split.examples import (
    RebuildSplitExampleSelectionView,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_split.modals import (
    RebuildCustomDefinitionModal,
    RebuildCustomExampleModal,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_split.pronunciation import (
    RebuildSensePronunciationMenu,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_split.schedule import (
    RebuildScheduleSelectionView,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_split.sense_selection import (
    RebuildSplitSenseSelectionView,
)
from tests.helpers.edit_card_views import FakeRebuildSplitRuntime, _sample_state, _store_rebuild_session
from tests.helpers.rebuild_split_views import (
    _candidate,
    _navigator,
)


class RebuildSplitNavigationTests(unittest.TestCase):
    def test_builds_each_stage_for_one_bound_session(self) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeRebuildSplitRuntime(Path(temp_dir) / "media")
            candidate = _candidate("b0:s1")
            session_id, sessions = _store_rebuild_session(
                _sample_state(),
                preview=runtime.split_preview,
                schedule_summary=runtime.schedule_summary,
                selected_option_ids=("b0:s1",),
                examples_by_option={"b0:s1": (candidate,)},
                selected_examples={"b0:s1": candidate},
                preserve_option_id="b0:s1",
            )
            navigator = _navigator(session_id, sessions, runtime)

            views = (
                navigator.sense_selection_view(),
                navigator.schedule_selection_view(),
                navigator.example_selection_view(),
            )
            self.assertIsInstance(
                views[0],
                RebuildSplitSenseSelectionView,
            )
            self.assertIsInstance(
                views[1],
                RebuildScheduleSelectionView,
            )
            self.assertIsInstance(
                views[2],
                RebuildSplitExampleSelectionView,
            )
            self.assertIsInstance(
                navigator.pronunciation_menu(),
                RebuildSensePronunciationMenu,
            )
            self.assertIsInstance(
                navigator.custom_example_modal(),
                RebuildCustomExampleModal,
            )
            self.assertIsInstance(
                navigator.custom_definition_modal(
                    default_definition="definition",
                    default_source="custom",
                ),
                RebuildCustomDefinitionModal,
            )

            for view in views:
                view.stop()


if __name__ == "__main__":
    unittest.main()
