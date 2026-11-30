#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
root="$HOME/image-translate"
test -s "$root/.env" || { echo "Configure ~/image-translate/.env on the VM first." >&2; exit 1; }
ln -sfn "$root/.env" .env
compose=(docker compose -p image-text-translate -f compose.yaml -f compose.oracle.yaml)
"${compose[@]}" config --quiet
"${compose[@]}" build backend frontend
"${compose[@]}" up -d --wait --wait-timeout 180 backend frontend proxy
domain=$("${compose[@]}" exec -T frontend printenv APP_ORIGIN)
curl --fail --silent --show-error --retry 12 --retry-all-errors --retry-delay 5 --max-time 10 "$domain/api/health"
ln -sfn "$PWD" "$root/current"
