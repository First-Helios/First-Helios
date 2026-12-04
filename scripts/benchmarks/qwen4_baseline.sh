#!/usr/bin/env bash
set -euo pipefail
model=$(realpath "${HELIOS_ORIGINAL:-../First-Helios}/var/models/Qwen3-4B-Instruct-2507-Q4_0")
image=ghcr.io/ggml-org/llama.cpp@sha256:1f4b9cf58982dd4d7cc497aea31b1a456ca9a3a1f94f527d317d3fdee0d60ab6
name=helios-qwen4-benchmark-baseline
docker run --rm --name "$name" --runtime=nvidia -e NVIDIA_VISIBLE_DEVICES=all \
  -p 127.0.0.1:19083:8080 -v "$model:/models:ro" "$image" \
  --model /models/Qwen3-4B-Instruct-2507-Q4_0.gguf --host 0.0.0.0 --port 8080 \
  --n-gpu-layers 99 --parallel 2 --ctx-size 12288 --flash-attn off --cache-ram 0
