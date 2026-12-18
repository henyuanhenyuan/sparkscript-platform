"""Train and reload an adapter using an ephemeral random Transformer and synthetic text."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def verify(folder: Path):
    os.environ["HF_HOME"] = str(folder / "cache")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TOKENIZERS_PARALLELISM"] = "false"
    import torch
    from peft import PeftModel
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import WhitespaceSplit
    from transformers import AutoModelForCausalLM, PreTrainedTokenizerFast, Qwen2Config, Qwen2ForCausalLM

    base = folder / "base"
    output = folder / "adapter"
    vocab = {word: i for i, word in enumerate("[PAD] [UNK] [EOS] user assistant test cup lid close open".split())}
    core = Tokenizer(WordLevel(vocab=vocab, unk_token="[UNK]"))
    core.pre_tokenizer = WhitespaceSplit()
    tokenizer = PreTrainedTokenizerFast(tokenizer_object=core, unk_token="[UNK]", pad_token="[PAD]", eos_token="[EOS]")
    tokenizer.chat_template = (
        "{% for m in messages %}{{ m.role }} {{ m.content }} {{ eos_token }} {% endfor %}"
        "{% if add_generation_prompt %}assistant {% endif %}"
    )
    tokenizer.save_pretrained(base)
    torch.manual_seed(42)
    model = Qwen2ForCausalLM(Qwen2Config(vocab_size=len(tokenizer), hidden_size=32, intermediate_size=48,
        num_hidden_layers=1, num_attention_heads=4, num_key_value_heads=2, max_position_embeddings=128,
        pad_token_id=tokenizer.pad_token_id, eos_token_id=tokenizer.eos_token_id))
    model.save_pretrained(base)
    data = folder / "test.jsonl"
    rows = [{"messages": [{"role": "user", "content": "test cup"}, {"role": "assistant", "content": text}]}
            for text in ("close lid", "open lid")]
    data.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    trainer = Path(__file__).resolve().parents[1] / "services" / "training" / "train_lora.py"
    subprocess.run([sys.executable, str(trainer), "--data", str(data), "--output", str(output),
                    "--model", str(base), "--rank", "2", "--epochs", "1", "--max-length", "64"], check=True)
    tuned = PeftModel.from_pretrained(AutoModelForCausalLM.from_pretrained(base), output)
    assert any(param.abs().sum().item() > 0 for name, param in tuned.named_parameters() if "lora_B" in name)
    with torch.no_grad():
        logits = tuned(**tokenizer("test cup", return_tensors="pt")).logits
    assert torch.isfinite(logits).all()
    metadata = json.loads((output / "training_manifest.json").read_text(encoding="utf-8"))
    assert metadata["examples"] == 2 and metadata["metrics"]["train_loss"] > 0
    print(f"LoRA adapter trained, weights updated and reloaded; loss={metadata['metrics']['train_loss']:.4f}")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="studio-lora-smoke-") as directory:
        verify(Path(directory))
