"""Export source-grounded formatting SFT, with whole documents held out."""

import argparse
import hashlib
import json
from pathlib import Path


SYSTEM = (
    "你是短视频编导助手。只依据本次给出的原稿整理口播和画面，保持原意与制作顺序。"
    "原稿中的价格、功效、比较和个人体验只是该来源的历史表述，不代表已核验事实，不能迁移为其他商品事实。"
    "缺少画面备注时保留空字符串，不从图片文件名推测画面。只输出要求的 JSON。"
)


def build_rows(catalog: list[dict], holdout_document: str) -> dict[str, list[dict]]:
    documents = {script["document"] for script in catalog}
    if holdout_document not in documents or len(documents) < 2:
        raise ValueError("holdout document must exist and leave separate training documents")
    partitions = {"train": [], "validation": []}
    for script in catalog:
        lines = [line for line in script["lines"] if line["kind"] == "speech" and line.get("speech", "").strip()]
        if not lines:
            raise ValueError(f"Empty source script: {script['id']}")
        groups = [("format_full", lines)]
        groups.extend(("format_chunk", lines[start:start + 3]) for start in range(0, len(lines), 3))
        for task_type, group in groups:
            raw = "\n".join(f"第{line['paragraph']}段（{line['section']}）：{line.get('original') or line['speech']}" for line in group)
            prompt = (
                f"原稿整理任务。来源：{script['document']} / {script['id']}；对应产品：{script['product']}。\n"
                "把下面原文整理为 {\"segments\":[{\"paragraph\":原段号,\"section\":分区,"
                "\"speech\":口播原文,\"visual\":原文中明确写出的画面备注}]}。"
                "括号内的制作备注单独放入 visual；无备注则填空字符串。保留原句和顺序，不新增商品效果。\n"
                + raw
            )
            answer = {"segments": [{"paragraph": line["paragraph"], "section": line["section"],
                                     "speech": line["speech"], "visual": line.get("direction", "")} for line in group]}
            row = {
                "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt},
                             {"role": "assistant", "content": json.dumps(answer, ensure_ascii=False, separators=(",", ":"))}],
                "metadata": {"sourceDocument": script["document"], "scriptId": script["id"],
                             "paragraphs": [line["paragraph"] for line in group], "taskType": task_type,
                             "referenceUrl": script.get("referenceUrl", ""), "goldOrigin": "user_designated_standard_script"},
            }
            partitions["validation" if script["document"] == holdout_document else "train"].append(row)
    return partitions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=Path("services/api/app/standard_scripts/catalog.json"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--holdout-document", default="5.docx")
    parser.add_argument("--reference-extracts", type=Path)
    parser.add_argument("--curriculum", type=Path, default=Path("services/training/desktop_curriculum.json"))
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        parser.error("Output must be a new or empty directory")
    catalog = json.loads(args.catalog.read_text(encoding="utf-8-sig"))
    partitions = build_rows(catalog, args.holdout_document)
    reference_sources = {}
    if args.reference_extracts:
        extracts = {record["fileName"]: record for record in json.loads(args.reference_extracts.read_text(encoding="utf-8"))}
        curriculum = json.loads(args.curriculum.read_text(encoding="utf-8"))
        for item in curriculum:
            source = extracts[item["file"]]
            paragraphs = {paragraph["index"]: paragraph["text"] for paragraph in source["paragraphs"]}
            answer = "\n".join(paragraphs[index] for index in item["paragraphs"])
            partitions["train"].append({"messages": [
                {"role": "system", "content": "你是编导助手。只回答指定历史文档中的规范，保留其品牌和场景边界；不把文档建议表述为实时事实，不补充缺乏依据的效果和数字。"},
                {"role": "user", "content": f"依据用户提供的历史资料《{item['file']}》，{item['question']}"},
                {"role": "assistant", "content": answer}],
                "metadata": {"sourceDocument": "desktop/" + item["file"], "sourcePath": source["path"],
                             "sourceSha256": source["sha256"], "paragraphs": item["paragraphs"],
                             "taskType": "source_policy_qa", "goldOrigin": "verbatim_user_reference_paragraphs"}})
            reference_sources[item["file"]] = {"path": source["path"], "sha256": source["sha256"]}
    args.output.mkdir(parents=True, exist_ok=True)
    manifest = {"sourceCatalog": str(args.catalog), "catalogSha256": hashlib.sha256(args.catalog.read_bytes()).hexdigest(),
                "sourceDocuments": len({script["document"] for script in catalog}), "sourceScripts": len(catalog),
                "holdoutDocument": args.holdout_document, "partitions": {}, "referenceSources": reference_sources,
                "limitation": "Source-grounded formatting adaptation; derived rows are not independent gold scripts."}
    for name, rows in partitions.items():
        target = args.output / f"{name}.jsonl"
        target.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
        manifest["partitions"][name] = {"rows": len(rows), "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                                        "sourceDocuments": sorted({row["metadata"]["sourceDocument"] for row in rows})}
    (args.output / "data_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
