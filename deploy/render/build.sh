#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/../.."
export PLAYWRIGHT_BROWSERS_PATH=0

python -m pip install -r requirements.txt

# Use a writable APT cache when the native runtime needs extra shared libraries.
download_packages() {
    apt-get download "$@"
    for package in ./*.deb; do
        dpkg-deb --extract "$package" "$library_root"
    done
}

library_root="$PWD/.render-libs"
architecture="$(gcc -print-multiarch)"
export LD_LIBRARY_PATH="$library_root/usr/lib/$architecture:$library_root/lib/$architecture${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

check_browser() {
    python - <<'PY'
from playwright.sync_api import sync_playwright

with sync_playwright() as playwright:
    with playwright.chromium.launch(headless=True, timeout=15000) as browser:
        page = browser.new_page()
        page.set_content("<title>Worker ready</title>")
        if page.title() != "Worker ready":
            raise SystemExit("Chromium startup check failed.")
PY
}

if python -m playwright install --only-shell chromium && check_browser; then
    exit 0
fi

scratch="$(mktemp -d)"
trap 'rm -rf -- "$scratch"' EXIT
export APT_CONFIG="$scratch/apt.conf"
cat >"$APT_CONFIG" <<EOF
Dir::State::lists "$scratch/lists";
Dir::Cache "$scratch/cache";
Debug::NoLocking "true";
EOF
mkdir -p "$scratch/lists/partial" "$scratch/cache/archives/partial" "$scratch/packages" "$library_root"
apt-get update

if ! python -m playwright --version; then
    (cd "$scratch/packages"; download_packages libatomic1)
    rm -f -- "$scratch/packages/"*.deb
fi
if ! dependencies="$(python -m playwright install-deps --dry-run chromium 2>&1)"; then
    mapfile -t packages < <(sed -nE 's/^  ([a-z0-9][a-z0-9+.:~-]*)$/\1/p' <<<"$dependencies")
    if (( ${#packages[@]} == 0 )); then
        printf '%s\n' "$dependencies" >&2
        exit 1
    fi
    (cd "$scratch/packages"; download_packages "${packages[@]}")
fi

python -m playwright install --only-shell chromium
check_browser
