#!/usr/bin/env bash
set -euo pipefail
root=$(realpath var/qwen-bench)
bin="$root/bin/llama-b12992"
cuda_libs=/home/fortune/.local/lib/python3.10/site-packages/nvidia
export LD_LIBRARY_PATH="$bin:$cuda_libs/cublas/lib:$cuda_libs/cuda_runtime/lib"
exec "$bin/llama-server" --model "$root/weights-iq2xxs/Qwen4-35B-A3B-UD-IQ2_XXS-00001-of-00002.gguf" \
  --host 127.0.0.1 --port 19085 --parallel 2 --ctx-size 12288 --cache-ram 0 \
  --reasoning off --no-context-shift --lazy-mode on --fit on --fit-target 512 \
  --threads 8 --threads-batch 8
