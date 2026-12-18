"""Supervised LoRA training on approved, local conversations with TRL and PEFT."""

import argparse
import hashlib
import json
from pathlib import Path


def examples(path: Path) -> list[dict]:
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
            messages = value["messages"]
            if (not isinstance(messages, list) or len(messages) < 2
                    or messages[-1].get("role") != "assistant"
                    or not any(m.get("role") == "user" for m in messages[:-1])):
                raise ValueError("需要用户输入与最后一条助手回答")
            for message in messages:
                if message["role"] not in ("user", "system", "assistant"):
                    raise ValueError("训练样本应当是脚本编写对话")
                if not isinstance(message["content"], str) or not message["content"].strip():
                    raise ValueError("消息为空")
            rows.append({"prompt": messages[:-1], "completion": messages[-1:]})
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ValueError(f"{path} 第 {number} 行格式无效：{exc}") from exc
    if not rows:
        raise ValueError(f"{path} 中没有训练对话")
    return rows


def fingerprint(row: dict) -> str:
    return hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="本地模型目录或 Hugging Face 模型 ID")
    parser.add_argument("--data", required=True, type=Path, help="准备好的 messages JSONL 文件")
    parser.add_argument("--output", required=True, type=Path, help="新的 LoRA 适配器目录")
    parser.add_argument("--eval-data", type=Path, help="单独留出的验证集")
    parser.add_argument("--rank", type=int, default=16)
    parser.add_argument("--max-length", type=int, default=4096)
    parser.add_argument("--epochs", type=float, default=2.0)
    args = parser.parse_args()
    if args.output.exists() and (not args.output.is_dir() or any(args.output.iterdir())):
        parser.error("输出目录已有内容，请选择新目录")
    if args.rank < 1 or args.max_length < 16 or args.epochs <= 0:
        parser.error("请使用有效的训练参数")
    train_rows = examples(args.data)
    eval_rows = examples(args.eval_data) if args.eval_data else []
    if {fingerprint(row) for row in train_rows}.intersection(map(fingerprint, eval_rows)):
        parser.error("训练集与验证集存在相同对话")

    import torch
    from datasets import Dataset
    from peft import LoraConfig
    from transformers import AutoModelForCausalLM, AutoTokenizer
    from trl import SFTConfig, SFTTrainer

    tokenizer = AutoTokenizer.from_pretrained(args.model)
    if not tokenizer.chat_template:
        parser.error("请选择包含聊天模板、支持工具调用的指令模型")
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token
    for i, row in enumerate([*train_rows, *eval_rows], 1):
        tokens = tokenizer.apply_chat_template(row["prompt"] + row["completion"], tokenize=True)
        if len(tokens) > args.max_length:
            parser.error(f"样本 {i} 长度 {len(tokens)} 超出 --max-length，需拆分或提高上限")

    use_cuda = torch.cuda.is_available()
    bf16 = use_cuda and torch.cuda.is_bf16_supported()
    fp16 = use_cuda and not bf16
    dtype = torch.bfloat16 if bf16 else torch.float16 if fp16 else torch.float32
    model = AutoModelForCausalLM.from_pretrained(args.model, dtype=dtype)
    model.config.use_cache = False
    config = SFTConfig(
        output_dir=str(args.output), num_train_epochs=args.epochs, learning_rate=1e-4,
        per_device_train_batch_size=1, gradient_accumulation_steps=4, max_length=args.max_length,
        completion_only_loss=True, eval_strategy="epoch" if eval_rows else "no",
        save_strategy="no", logging_steps=1, report_to="none", bf16=bf16, fp16=fp16,
        gradient_checkpointing=True, gradient_checkpointing_kwargs={"use_reentrant": False},
        seed=42,
    )
    trainer = SFTTrainer(
        model=model, processing_class=tokenizer, args=config,
        peft_config=LoraConfig(r=args.rank, lora_alpha=2 * args.rank, lora_dropout=0.05,
                               target_modules="all-linear", task_type="CAUSAL_LM"),
        train_dataset=Dataset.from_list(train_rows),
        eval_dataset=Dataset.from_list(eval_rows) if eval_rows else None,
    )
    result = trainer.train()
    trainer.save_model(str(args.output))
    tokenizer.save_pretrained(str(args.output))
    manifest = {"baseModel": args.model, "rank": args.rank, "examples": len(train_rows),
                "dataSha256": hashlib.sha256(args.data.read_bytes()).hexdigest(),
                "metrics": result.metrics, "eval": trainer.evaluate() if eval_rows else {}}
    (args.output / "training_manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
