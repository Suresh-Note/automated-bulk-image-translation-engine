#!/bin/bash
set -euo pipefail

if [[ $(id -u) == 0 ]]; then
    install -d -o translator -g translator "$(dirname "$DATA_DIR")" "$DATA_DIR"
    install -d -m 1777 /tmp/.X11-unix
    export HOME=/home/translator
    exec setpriv --reuid=translator --regid=translator --clear-groups /usr/bin/tini -- "$0"
fi

export APP_ORIGIN=${APP_ORIGIN:-${RENDER_EXTERNAL_URL:-http://127.0.0.1:${PORT}}}
runtime_dir=$(mktemp -d)
children=()

cleanup() {
    trap '' TERM INT
    if (( ${#children[@]} )); then
        kill -TERM "${children[@]}" 2>/dev/null || true
        wait "${children[@]}" 2>/dev/null || true
    fi
    rm -rf -- "$runtime_dir"
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

Xvfb -displayfd 3 -screen 0 1280x900x24 -nolisten tcp \
    3>"$runtime_dir/display" > "$runtime_dir/display.log" 2>&1 &
children+=("$!")
for ((attempt=0; attempt<50; attempt++)); do
    [[ ! -s "$runtime_dir/display" ]] || break
    sleep 0.1
done
if [[ ! -s "$runtime_dir/display" ]]; then
    cat "$runtime_dir/display.log" >&2
    exit 1
fi
export DISPLAY=":$(< "$runtime_dir/display")"

google-chrome --no-sandbox --disable-dev-shm-usage --no-first-run --no-default-browser-check \
    --remote-debugging-address=127.0.0.1 --remote-debugging-port=9222 \
    --user-data-dir="$runtime_dir/chrome" about:blank > "$runtime_dir/chrome.log" 2>&1 &
children+=("$!")
for ((attempt=0; attempt<50; attempt++)); do
    if curl --silent --fail --max-time 1 http://127.0.0.1:9222/json/version > /dev/null; then
        break
    fi
    sleep 0.2
done
if (( attempt == 50 )); then
    tail -n 20 "$runtime_dir/chrome.log" >&2
    exit 1
fi

python -m uvicorn backend.main:app --host 127.0.0.1 --port "$BACKEND_PORT" \
    --workers 1 --timeout-graceful-shutdown 20 &
children+=("$!")
node /app/frontend/server.js &
children+=("$!")

wait -n "${children[@]}"
