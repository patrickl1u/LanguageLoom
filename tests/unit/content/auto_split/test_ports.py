from __future__ import annotations

import unittest

from anki_builder_app.content.auto_split import ports


class AutoSplitPortTests(unittest.TestCase):
    def test_port_surface_is_explicit_and_import_only(self) -> None:
        expected = {
            "SenseAutoSplitProvider",
            "AutoSplitCandidateReviewer",
            "AutoSplitDeterministicPolicy",
            "AutoSplitLinguisticAnalyzer",
            "AutoSplitProposalCache",
            "AutoSplitWorkCoordinator",
            "AutoSplitPolicyEvidenceSink",
            "AutoSplitQualificationTraceSink",
            "NoOpAutoSplitQualificationTraceSink",
            "AutoSplitCorpusLookup",
            "AutoSplitCorpusReleaseIdentity",
        }

        self.assertTrue(all(hasattr(ports, name) for name in expected))


if __name__ == "__main__":
    unittest.main()
