"""The real Qwen tokenizer must only supervise completion tokens."""

import json
from pathlib import Path
import tempfile
import unittest

from qlora_data import encode_row, load_partitions


class QLoRADataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from transformers import AutoTokenizer
        cls.tokenizer = AutoTokenizer.from_pretrained(str(Path(__file__).resolve().parents[2] / "var/models/Qwen3-8B-bnb-4bit"), local_files_only=True)

    def row(self, document="a.docx"):
        return {"messages": [{"role": "system", "content": "按原文整理。"}, {"role": "user", "content": "请整理第一句"},
                             {"role": "assistant", "content": '{"speech":"第一句"}'}],
                "metadata": {"sourceDocument": document}}

    def test_only_the_answer_and_eos_are_supervised(self):
        feature = encode_row(self.tokenizer, self.row(), 2048)
        supervised = [label for label in feature["labels"] if label != -100]
        self.assertEqual(self.tokenizer.decode(supervised, skip_special_tokens=True), '{"speech":"第一句"}')
        self.assertEqual(supervised[-1], self.tokenizer.eos_token_id)
        first = next(index for index, label in enumerate(feature["labels"]) if label != -100)
        self.assertGreater(first, 0)
        self.assertTrue(all(label == -100 for label in feature["labels"][:first]))
        self.assertEqual(feature["input_ids"][first:], supervised)

    def test_long_answer_is_rejected_instead_of_truncated(self):
        with self.assertRaisesRegex(ValueError, "tokens"):
            encode_row(self.tokenizer, self.row(), 8)

    def test_same_document_in_both_files_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            train = Path(folder) / "train.jsonl"
            validation = Path(folder) / "validation.jsonl"
            train.write_text(json.dumps(self.row()) + "\n", encoding="utf-8")
            validation.write_text(json.dumps(self.row()) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "document"):
                load_partitions(train, validation)


if __name__ == "__main__":
    unittest.main()
