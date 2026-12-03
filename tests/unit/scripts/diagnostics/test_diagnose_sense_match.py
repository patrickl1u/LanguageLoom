"""Tests for explicit sense-match diagnostic dependencies."""

from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts.diagnostics import diagnose_sense_match


class DiagnoseSenseMatchTests(unittest.TestCase):
    def test_candidate_lookup_passes_complete_replacement_configuration(self) -> None:
        note = Mock()
        config = Mock()
        corpus_args = SimpleNamespace(candidate_source="corpus", limit=3)
        all_args = SimpleNamespace(candidate_source="all", limit=4)

        with patch.object(diagnose_sense_match, "_corpus_candidates", return_value=[]) as corpus:
            self.assertEqual(diagnose_sense_match._candidates(note, config, corpus_args), [])
        corpus.assert_called_once_with(note, limit=3, replacement_config=config)

        with patch.object(diagnose_sense_match, "_replacement_candidates", return_value=[]) as replacement:
            self.assertEqual(diagnose_sense_match._candidates(note, config, all_args), [])
        replacement.assert_called_once_with(note, limit=4, replacement_config=config)


if __name__ == "__main__":
    unittest.main()
