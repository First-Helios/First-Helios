#!/usr/bin/env bash
# Each standalone timing run gets a fresh server, a dev warmup and fresh model calls.
set -euo pipefail
base=$(realpath "${HELIOS_BENCH_OUT:-var/qwen-bench}")
export HELIOS_BENCH_OUT="$base"
py="${HELIOS_ORIGINAL:-../First-Helios}/.venv/bin/python"
export PYTHONPATH=.
for model in candidate baseline; do
  if docker ps --format '{{.Ports}}' | grep -q ':8083->' || ss -lnt 'sport = :8083' | grep -q LISTEN; then
    echo 'Laptop scan port occupied; standalone timing deferred.' >&2
    exit 1
  fi
  port=19084
  if [[ "$model" == baseline ]]; then port=19083; fi
  if ss -lnt "sport = :$port" | grep -q LISTEN; then exit 1; fi
  bash "scripts/benchmarks/qwen4_${model}.sh" >"$base/$model/select-server.log" 2>&1 &
  launcher=$!
  stop_owned() {
    if [[ "$model" == baseline ]]; then
      # The attached docker run created this benchmark-only container.
      if kill -0 "$launcher" 2>/dev/null; then docker stop helios-qwen4-benchmark-baseline >/dev/null; fi
    else
      kill -TERM "$launcher" 2>/dev/null || true
    fi
    wait "$launcher" || true
  }
  trap stop_owned EXIT
  until curl -fsS --max-time 3 "http://127.0.0.1:$port/health" >/dev/null 2>&1; do
    kill -0 "$launcher"
    sleep 2
  done
  HELIOS_BENCH_OUT="$base/selected-warmup" "$py" scripts/benchmarks/qwen4_menu.py "$model" smoke
  "$py" scripts/benchmarks/qwen4_selected_time.py "$model"
  stop_owned
  trap - EXIT
done
