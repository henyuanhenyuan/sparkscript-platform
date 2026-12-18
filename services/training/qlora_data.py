"""Strict source splits and explicit answer-only labels for local QLoRA."""

import json
from pathlib import Path


def load_partitions(train_path: Path, validation_path: Path) -> tuple[list[dict], list[dict]]:
    partitions = []
    for path in (train_path, validation_path):
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
        if not rows:
            raise ValueError(f"Empty dataset: {path}")
        for row in rows:
            messages = row["messages"]
            if len(messages) < 2 or messages[-1]["role"] != "assistant" or not messages[-1]["content"].strip():
                raise ValueError("Every row needs a nonempty final assistant answer")
            if not any(message["role"] == "user" for message in messages[:-1]):
                raise ValueError("Every row needs a user prompt")
            if not row.get("metadata", {}).get("sourceDocument"):
                raise ValueError("Missing source document provenance")
        partitions.append(rows)
    train_documents, validation_documents = ({row["metadata"]["sourceDocument"] for row in rows} for rows in partitions)
    if train_documents & validation_documents:
        raise ValueError("Source document leakage between training and validation")
    return partitions[0], partitions[1]


def encode_row(tokenizer, row: dict, max_length: int) -> dict:
    messages = row["messages"]
    prefix = tokenizer.apply_chat_template(messages[:-1], tokenize=False, add_generation_prompt=True, enable_thinking=False)
    prompt_ids = tokenizer.encode(prefix, add_special_tokens=False)
    answer_ids = tokenizer.encode(messages[-1]["content"], add_special_tokens=False) + [tokenizer.eos_token_id]
    input_ids = prompt_ids + answer_ids
    if len(input_ids) > max_length:
        raise ValueError(f"Sample has {len(input_ids)} tokens; maximum is {max_length}; split explicitly, never truncate")
    if len(answer_ids) < 2:
        raise ValueError("Answer contains no supervised content tokens")
    return {"input_ids": input_ids, "attention_mask": [1] * len(input_ids),
            "labels": [-100] * len(prompt_ids) + answer_ids}
