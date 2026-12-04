#!/usr/bin/env bash
# One laptop pass for a model with its own launcher: fresh server, smoke, context check,
# timed held-out run with resource sampling, then scoring. Usage: qwen4_run_model.sh MODEL
set -euo pipefail
model=$1
base=$(realpath "${HELIOS_BENCH_OUT:-var/qwen-bench}")
export HELIOS_BENCH_OUT="$base"
py="${HELIOS_ORIGINAL:-../First-Helios}/.venv/bin/python"
export PYTHONPATH=.
s=scripts/benchmarks
port=$("$py" -c "from scripts.benchmarks.qwen4_menu import MODELS; print(MODELS['$model'][0])")
if ss -lnt "sport = :$port" | grep -q LISTEN; then
  echo "port $port already in use" >&2
  exit 1
fi
mkdir -p "$base/$model"
bash "$s/qwen4_$model.sh" >"$base/$model/server.log" 2>&1 &
server=$!
monitor=
cleanup() {
  if [[ -n "$monitor" ]]; then kill "$monitor" 2>/dev/null || true; fi
  kill -TERM "$server" 2>/dev/null || true
  wait "$server" || true
}
trap cleanup EXIT
until curl -fsS --max-time 3 "http://127.0.0.1:$port/health" >/dev/null 2>&1; do
  kill -0 "$server"
  sleep 2
done
"$py" "$s/qwen4_menu.py" "$model" smoke | tee "$base/$model/smoke.log"
"$py" "$s/qwen4_context.py" "$model" | tee "$base/$model/context.log"
python3 "$s/qwen4_monitor.py" "$server" >"$base/$model/resources.jsonl" &
monitor=$!
"$py" "$s/qwen4_menu.py" "$model" heldout | tee "$base/$model/run.log"
"$py" "$s/qwen4_score.py" "$model"
"$py" "$s/qwen4_summary.py" "$model"
