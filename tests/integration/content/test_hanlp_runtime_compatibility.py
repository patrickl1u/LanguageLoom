from __future__ import annotations

import unittest

from transformers import BertTokenizer


class HanLPRuntimeCompatibilityTests(unittest.TestCase):
    def test_pinned_transformers_retains_the_tokenizer_api_hanlp_uses(self) -> None:
        self.assertTrue(callable(getattr(BertTokenizer, "encode_plus", None)))


if __name__ == "__main__":
    unittest.main()
