#!/usr/bin/env bash
set -euo pipefail

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
python="${WORKBENCH_PYTHON:-$root/.local/venv/bin/python}"
api_port="${WORKBENCH_API_PORT:-8000}"
web_port="${WORKBENCH_WEB_PORT:-3000}"

export WORKBENCH_DATA_DIR="${WORKBENCH_DATA_DIR:-$root/.local/data}"
export CORS_ORIGINS="${CORS_ORIGINS:-http://localhost:$web_port,http://127.0.0.1:$web_port}"
export NEXT_PUBLIC_API_BASE="${NEXT_PUBLIC_API_BASE:-http://127.0.0.1:$api_port}"

if [[ -x "$root/.local/node/bin/node" ]]; then
    export PATH="$root/.local/node/bin:$PATH"
fi

"$python" -c 'import paper_workbench' || {
    printf 'Install the backend first. See README.zh-CN.md.\n' >&2
    exit 1
}
test -d "$root/frontend/node_modules" || {
    printf 'Run npm ci in frontend first.\n' >&2
    exit 1
}

pids=()
cleanup() {
    if (( ${#pids[@]} )); then
        kill "${pids[@]}" 2>/dev/null || true
        wait "${pids[@]}" 2>/dev/null || true
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

cd "$root/backend"
"$python" -m uvicorn paper_workbench.api:app --host 127.0.0.1 --port "$api_port" &
pids+=("$!")
"$python" -m paper_workbench.worker &
pids+=("$!")
cd "$root/frontend"
node node_modules/next/dist/bin/next dev --hostname 127.0.0.1 --port "$web_port" &
pids+=("$!")

printf 'Paper Workbench · http://localhost:%s/ · API on %s\n' "$web_port" "$api_port"
# bash 3 on macOS has no wait -n. Stop all services when any one exits.
while true; do
    for pid in "${pids[@]}"; do
        if ! kill -0 "$pid" 2>/dev/null; then
            wait "$pid"
            exit
        fi
    done
    sleep 1
done
