"""Local, answer-only QLoRA SFT with real update and reload evidence."""

import argparse
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import time

from qlora_data import encode_row, load_partitions


def warmup_steps_for_run(total_steps: int) -> int:
    if total_steps < 1:
        raise ValueError("Optimizer step count must be positive")
    return min(total_steps - 1, math.ceil(total_steps * 0.1))


def validate_run_evidence(evidence: dict, metrics: dict, validation: dict) -> None:
    for key in ("maxObservedGradientNorm", "maxParameterChange"):
        value = float(evidence[key])
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"Invalid update evidence {key}: {value}")
    for values, key in ((metrics, "train_loss"), (validation, "eval_loss")):
        if not math.isfinite(float(values[key])):
            raise ValueError(f"Nonfinite {key}: {values[key]}")


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--eval-data", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--max-steps", type=int, default=-1)
    parser.add_argument("--epochs", type=float, default=1.0)
    parser.add_argument("--max-length", type=int, default=2048)
    parser.add_argument("--rank", type=int, default=8)
    parser.add_argument("--evaluate-adapter", type=Path)
    parser.add_argument("--eval-samples", type=int, default=2)
    parser.add_argument("--attention-only", action="store_true")
    parser.add_argument("--offload-embedding", action="store_true")
    args = parser.parse_args()
    if args.rank < 1 or args.max_length < 16 or args.epochs <= 0:
        parser.error("Invalid rank, context length, or epochs")
    if args.output.exists() and any(args.output.iterdir()):
        parser.error("Output directory must be new or empty")
    return args


def main():
    args = arguments()
    args.output.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    manifest = {"status": "starting", "baseModel": str(args.model.resolve()),
                "datasetSha256": hashlib.sha256(args.data.read_bytes()).hexdigest(),
                "validationSha256": hashlib.sha256(args.eval_data.read_bytes()).hexdigest(),
                "arguments": {key: str(value) if isinstance(value, Path) else value for key, value in vars(args).items()},
                "trainingMethod": "SFT: frozen NF4 base + answer-only LoRA updates", "scope": "small local pilot"}

    def save_manifest():
        manifest["elapsedSeconds"] = round(time.monotonic() - started, 3)
        (args.output / "training_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    save_manifest()
    try:
        # Import Unsloth first so its memory-efficient kernels are installed.
        from unsloth import FastLanguageModel
        import torch
        from datasets import Dataset
        from transformers import DataCollatorForSeq2Seq, Trainer, TrainerCallback, TrainingArguments

        torch.set_num_threads(8)
        if not torch.cuda.is_available():
            raise RuntimeError("CUDA is required; do not silently train this model on CPU")
        torch.cuda.reset_peak_memory_stats()
        manifest["phase"] = "loading_model"
        manifest["versions"] = {name: importlib.metadata.version(name) for name in
                                ("torch", "unsloth", "unsloth_zoo", "transformers", "peft", "trl", "bitsandbytes", "datasets")}
        manifest["gpu"] = {"name": torch.cuda.get_device_name(0), "freeAndTotalBytes": list(torch.cuda.mem_get_info())}
        download_manifest = args.model / "download_manifest.json"
        if download_manifest.exists():
            manifest["baseDownload"] = json.loads(download_manifest.read_text(encoding="utf-8"))
        train_rows, eval_rows = load_partitions(args.data, args.eval_data)
        manifest["trainRows"], manifest["validationRows"] = len(train_rows), len(eval_rows)
        manifest["sourceDocuments"] = {"train": sorted({row["metadata"]["sourceDocument"] for row in train_rows}),
                                        "validation": sorted({row["metadata"]["sourceDocument"] for row in eval_rows})}
        loader = {"model_name": str(args.model.resolve()), "max_seq_length": args.max_length,
                  "load_in_4bit": True, "dtype": torch.bfloat16, "local_files_only": True}
        if args.offload_embedding:
            loader["offload_embedding"] = True
        print("LOADING_MODEL", json.dumps(loader, default=str), flush=True)
        model, tokenizer = FastLanguageModel.from_pretrained(**loader)
        manifest["afterLoadAllocatedBytes"] = torch.cuda.memory_allocated()
        manifest["afterLoadReservedBytes"] = torch.cuda.memory_reserved()
        manifest["phase"] = "tokenizing_data"
        save_manifest()
        if not getattr(model, "is_loaded_in_4bit", False):
            raise RuntimeError("Model was not actually loaded in 4-bit")
        manifest["isLoadedIn4bit"] = True
        manifest["embeddingDevice"] = str(model.get_input_embeddings().weight.device)
        model.config.use_cache = False
        if tokenizer.pad_token_id is None:
            tokenizer.pad_token = tokenizer.eos_token
        encoded_train = [encode_row(tokenizer, row, args.max_length) for row in train_rows]
        encoded_eval = [encode_row(tokenizer, row, args.max_length) for row in eval_rows]
        manifest["tokenLengths"] = {"trainMax": max(len(row["input_ids"]) for row in encoded_train),
                                   "validationMax": max(len(row["input_ids"]) for row in encoded_eval),
                                   "trainSupervised": sum(sum(label != -100 for label in row["labels"]) for row in encoded_train)}
        if args.evaluate_adapter:
            manifest["phase"] = "reload_and_generation"
            from peft import PeftModel
            model = PeftModel.from_pretrained(model, str(args.evaluate_adapter.resolve()), is_trainable=False)
            FastLanguageModel.for_inference(model)
            comparisons = []
            tokenizer.padding_side = "left"
            for row in eval_rows[:args.eval_samples]:
                prompt = tokenizer.apply_chat_template(row["messages"][:-1], tokenize=False, add_generation_prompt=True, enable_thinking=False)
                inputs = tokenizer(prompt, return_tensors="pt", add_special_tokens=False).to("cuda")
                comparison = {"source": row["metadata"], "prompt": prompt, "expected": row["messages"][-1]["content"]}
                for mode in ("base", "adapter"):
                    from contextlib import nullcontext
                    with (model.disable_adapter() if mode == "base" else nullcontext()):
                        with torch.inference_mode():
                            tokens = model.generate(**inputs, max_new_tokens=min(1200, args.max_length - inputs.input_ids.shape[1]),
                                                    do_sample=False, use_cache=True, pad_token_id=tokenizer.pad_token_id)
                    answer = tokenizer.decode(tokens[0, inputs.input_ids.shape[1]:], skip_special_tokens=True)
                    comparison[mode] = answer
                    try:
                        parsed = json.loads(answer)
                        comparison[mode + "ValidJson"] = isinstance(parsed.get("segments"), list)
                    except (ValueError, AttributeError):
                        comparison[mode + "ValidJson"] = False
                    print("GENERATED", mode, row["metadata"].get("scriptId"), len(answer), flush=True)
                comparisons.append(comparison)
            (args.output / "holdout_comparisons.json").write_text(json.dumps(comparisons, ensure_ascii=False, indent=2), encoding="utf-8")
            manifest["status"] = "reload_and_generation_complete"
            save_manifest()
            return

        targets = ["q_proj", "k_proj", "v_proj", "o_proj"]
        if not args.attention_only:
            targets += ["gate_proj", "up_proj", "down_proj"]
        model = FastLanguageModel.get_peft_model(model, r=args.rank, lora_alpha=2 * args.rank, lora_dropout=0,
                                                bias="none", target_modules=targets, use_gradient_checkpointing="unsloth",
                                                random_state=42, max_seq_length=args.max_length)
        trainable = [(name, value) for name, value in model.named_parameters() if value.requires_grad]
        if not trainable or any("lora_" not in name for name, _ in trainable):
            raise RuntimeError("Expected only LoRA adapter parameters to be trainable")
        manifest["trainableParameters"] = sum(value.numel() for _, value in trainable)
        manifest["trainableOnlyLoRA"] = True
        manifest["targetModules"] = targets
        probe_name, probe = next((name, value) for name, value in trainable if "lora_B" in name)
        before = probe.detach().float().cpu().clone()
        evidence = {"parameter": probe_name, "maxObservedGradientNorm": 0.0}

        class EvidenceCallback(TrainerCallback):
            def on_pre_optimizer_step(self, args, state, control, **kwargs):
                if probe.grad is not None:
                    evidence["maxObservedGradientNorm"] = max(evidence["maxObservedGradientNorm"], float(probe.grad.detach().float().norm().cpu()))

            def on_log(self, args, state, control, logs=None, **kwargs):
                print("TRAIN_LOG", json.dumps({"step": state.global_step, **(logs or {})}), flush=True)

        total_steps = args.max_steps if args.max_steps > 0 else math.ceil(math.ceil(len(encoded_train) / 4) * args.epochs)
        config = TrainingArguments(output_dir=str(args.output), per_device_train_batch_size=1,
                                   per_device_eval_batch_size=1, gradient_accumulation_steps=4,
                                   num_train_epochs=args.epochs, max_steps=args.max_steps, learning_rate=1e-4,
                                   warmup_steps=warmup_steps_for_run(total_steps), lr_scheduler_type="linear", optim="adamw_8bit",
                                   bf16=True, fp16=False, gradient_checkpointing=True,
                                   gradient_checkpointing_kwargs={"use_reentrant": False},
                                   logging_steps=1, report_to="none", save_strategy="no", eval_strategy="no",
                                   dataloader_num_workers=0, dataloader_pin_memory=False, seed=42, disable_tqdm=True)
        tokenizer.padding_side = "right"
        collator = DataCollatorForSeq2Seq(tokenizer, model=None, padding=True, label_pad_token_id=-100)
        trainer = Trainer(model=model, args=config, train_dataset=Dataset.from_list(encoded_train),
                          eval_dataset=Dataset.from_list(encoded_eval), data_collator=collator,
                          processing_class=tokenizer, callbacks=[EvidenceCallback()])
        manifest["phase"] = "training"
        save_manifest()
        print("TRAINING_START", json.dumps({"rows": len(train_rows), "trainable": manifest["trainableParameters"], "lengths": manifest["tokenLengths"]}), flush=True)
        result = trainer.train()
        evidence["maxParameterChange"] = float((probe.detach().float().cpu() - before).abs().max())
        if not all(bool(torch.isfinite(value).all()) for _, value in trainable):
            raise ValueError("Nonfinite values in LoRA adapter parameters")
        manifest["phase"] = "evaluating_loss"
        evaluation = trainer.evaluate()
        validate_run_evidence(evidence, result.metrics, evaluation)
        manifest["phase"] = "saving_adapter"
        trainer.save_model(str(args.output))
        tokenizer.save_pretrained(str(args.output))
        manifest.update(status="training_complete", phase="complete", metrics=result.metrics, validationMetrics=evaluation, updateEvidence=evidence,
                        maxAllocatedBytes=torch.cuda.max_memory_allocated(), maxReservedBytes=torch.cuda.max_memory_reserved(),
                        memoryPeakScope="PyTorch allocated/reserved since CUDA initialization, including load")
        save_manifest()
        print("TRAINING_COMPLETE", json.dumps(manifest["metrics"]), flush=True)
    except Exception as exc:
        manifest.update(status="failed", errorType=type(exc).__name__, error=str(exc))
        if "torch" in locals() and torch.cuda.is_initialized():
            manifest.update(maxAllocatedBytes=torch.cuda.max_memory_allocated(), maxReservedBytes=torch.cuda.max_memory_reserved(),
                            memoryPeakScope="PyTorch observed allocated/reserved before failure, including load")
        save_manifest()
        raise


if __name__ == "__main__":
    main()
