"""Dataset integrity checks for the local, source-document-held-out SFT run."""

import json
import unittest

from prepare_standard_sft import build_rows


def source(document, identifier):
    return {
        "document": document, "id": identifier, "product": "示例产品",
        "creator": "示例", "title": "标准稿", "referenceUrl": "https://example.com/ref",
        "lines": [
            {"kind": "speech", "paragraph": 1, "section": "开头", "original": "先看这边【近景】", "speech": "先看这边", "direction": "近景"},
            {"kind": "image", "paragraph": 2, "section": "开头", "original": "", "speech": "", "direction": "", "images": ["frame.jpg"]},
            {"kind": "speech", "paragraph": 3, "section": "正文", "original": "这里是下一句", "speech": "这里是下一句", "direction": ""},
            {"kind": "speech", "paragraph": 4, "section": "正文", "original": "保留最后一句", "speech": "保留最后一句", "direction": ""},
        ],
    }


class SourceDatasetTests(unittest.TestCase):
    def test_document_groups_remain_together_and_validation_is_nonempty(self):
        data = build_rows([source("1.docx", "a"), source("1.docx", "b"), source("5.docx", "c")], "5.docx")
        train_docs = {row["metadata"]["sourceDocument"] for row in data["train"]}
        validation_docs = {row["metadata"]["sourceDocument"] for row in data["validation"]}
        self.assertEqual(train_docs, {"1.docx"})
        self.assertEqual(validation_docs, {"5.docx"})
        self.assertTrue(train_docs.isdisjoint(validation_docs))
        self.assertEqual({row["metadata"]["scriptId"] for row in data["train"]}, {"a", "b"})

    def test_gold_rows_preserve_source_order_and_missing_visual(self):
        data = build_rows([source("1.docx", "a"), source("5.docx", "c")], "5.docx")
        full = next(row for row in data["train"] if row["metadata"]["taskType"] == "format_full")
        answer = json.loads(full["messages"][-1]["content"])
        self.assertEqual([line["paragraph"] for line in answer["segments"]], [1, 3, 4])
        self.assertEqual(answer["segments"][0]["speech"], "先看这边")
        self.assertEqual(answer["segments"][0]["visual"], "近景")
        self.assertEqual(answer["segments"][1]["visual"], "")
        self.assertNotIn("frame.jpg", full["messages"][-1]["content"])

    def test_prompt_supplies_all_gold_text_as_an_explicit_extraction_task(self):
        data = build_rows([source("1.docx", "a"), source("5.docx", "c")], "5.docx")
        for rows in data.values():
            for row in rows:
                self.assertIn("原稿整理", row["messages"][1]["content"])
                answer = json.loads(row["messages"][-1]["content"])
                for line in answer["segments"]:
                    self.assertIn(line["speech"], row["messages"][1]["content"])
                self.assertEqual(row["metadata"]["taskType"].split("_")[0], "format")

    def test_missing_holdout_fails_instead_of_silent_training_leakage(self):
        with self.assertRaisesRegex(ValueError, "holdout"):
            build_rows([source("1.docx", "a")], "5.docx")


if __name__ == "__main__":
    unittest.main()
