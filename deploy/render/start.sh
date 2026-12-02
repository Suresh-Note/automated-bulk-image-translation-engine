#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/../.."
export PLAYWRIGHT_BROWSERS_PATH=0
architecture="$(gcc -print-multiarch)"
library_root="$PWD/.render-libs"
export LD_LIBRARY_PATH="$library_root/usr/lib/$architecture:$library_root/lib/$architecture${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
exec python -m uvicorn backend.main:app --host 0.0.0.0 --port "${PORT:-8000}" --workers 1
