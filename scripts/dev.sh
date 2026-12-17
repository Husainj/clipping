#!/usr/bin/env bash
# Start everything for local development: Ollama (if needed), API, worker, live recorder, web app.
# Usage: ./scripts/dev.sh        then open http://localhost:3000
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
pids=()

# Stop a process and everything it started (each service runs as subshell -> uv -> python/node).
kill_tree() {
  local child
  for child in $(pgrep -P "$1" 2>/dev/null); do kill_tree "$child"; done
  kill "$1" 2>/dev/null || true
}

cleanup() {
  trap - EXIT INT TERM
  echo; echo "Shutting down..."
  for pid in "${pids[@]}"; do kill_tree "$pid"; done
  wait 2>/dev/null || true
}
trap cleanup EXIT INT TERM

provider="$(grep -E '^CLIPPER_LLM_PROVIDER=' "$ROOT/.env" 2>/dev/null | cut -d= -f2 || true)"
if [[ "${provider:-ollama}" == "ollama" ]]; then
  if ! curl -sf http://localhost:11434/api/version >/dev/null; then
    echo "Starting Ollama..."
    ollama serve >"$ROOT/data/ollama.log" 2>&1 &
    pids+=($!)
    sleep 2
  fi
fi

# Use the requested ports, or the next free ones if another app already has them.
port_busy() { lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }
free_port() { local p="$1"; while port_busy "$p"; do p=$((p + 1)); done; echo "$p"; }
API_PORT="$(free_port "${CLIPPER_API_PORT:-8765}")"
WEB_PORT="$(free_port "${CLIPPER_WEB_PORT:-3000}")"
[[ "$WEB_PORT" != "${CLIPPER_WEB_PORT:-3000}" ]] && echo "Port ${CLIPPER_WEB_PORT:-3000} is busy; using $WEB_PORT for the web app."
[[ "$API_PORT" != "${CLIPPER_API_PORT:-8765}" ]] && echo "Port ${CLIPPER_API_PORT:-8765} is busy; using $API_PORT for the API."

mkdir -p "$ROOT/data"
export PYTHONUNBUFFERED=1
# prefix each line with the service name, flushing every line so logs appear immediately
tag() { awk -v t="$1" '{ print t " " $0; fflush() }'; }
(cd "$ROOT/backend" && uv run uvicorn app.main:app --port "$API_PORT" --reload --reload-dir app 2>&1 | tag '[api]   ') &
pids+=($!)
(cd "$ROOT/backend" && uv run python -m app.worker 2>&1 | tag '[worker]') &
pids+=($!)
(cd "$ROOT/backend" && uv run python -m app.live 2>&1 | tag '[live]  ') &
pids+=($!)
(cd "$ROOT/backend" && uv run python -m app.publish 2>&1 | tag '[post]  ') &
pids+=($!)
(cd "$ROOT/frontend" && BACKEND_URL="http://127.0.0.1:$API_PORT" npx next dev --port "$WEB_PORT" 2>&1 | tag '[web]   ') &
pids+=($!)

echo "Clipper is starting - open http://localhost:$WEB_PORT  (Ctrl-C to stop)"
wait
