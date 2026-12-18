#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
export HF_HOME="$PWD/var/training-runtime/cache/huggingface"
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
export HF_HUB_DISABLE_TELEMETRY=1
export UNSLOTH_DISABLE_STATISTICS=1
export UNSLOTH_COMPILE_DISABLE=1
export TORCH_HOME="$PWD/var/training-runtime/cache/torch"
export TRITON_CACHE_DIR="$PWD/var/training-runtime/cache/triton"
export TORCHINDUCTOR_CACHE_DIR="$PWD/var/training-runtime/cache/torchinductor"
export XDG_CACHE_HOME="$PWD/var/training-runtime/cache"
export TMPDIR="$PWD/var/training-runtime/tmp"
export PYTHONIOENCODING=utf-8
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
export LD_LIBRARY_PATH="/usr/lib/wsl/lib:${LD_LIBRARY_PATH:-}"
mkdir -p "$TMPDIR" "$TRITON_CACHE_DIR" "$TORCHINDUCTOR_CACHE_DIR"
exec var/training-runtime/venv/bin/python -u services/training/run_qlora.py "$@"
