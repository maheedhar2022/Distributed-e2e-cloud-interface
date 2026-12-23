#!/bin/bash
# Installed to /usr/local/sbin/relaygrid-deploy on EC2.
# Called by GitHub Actions via AWS Systems Manager with a commit SHA.
set -euo pipefail

SHA="${1:-}"
if ! [[ "$SHA" =~ ^[0-9a-f]{7,40}$ ]]; then
    echo "Invalid commit SHA: $SHA" >&2
    exit 1
fi

REPO="maheedhar2022/Distributed-e2e-cloud-interface"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

echo "Deploying $REPO @ $SHA ..."
curl -fsSL "https://github.com/${REPO}/archive/${SHA}.tar.gz" -o "$TMP_DIR/release.tar.gz"
tar -xzf "$TMP_DIR/release.tar.gz" -C "$TMP_DIR"
SRC_DIR="$(find "$TMP_DIR" -mindepth 1 -maxdepth 1 -type d | head -n 1)"

# Exclude dev/test-only dependencies (matches infra/build_demo.py)
grep -Ev '^(moto|pytest|locust|gunicorn)' "$SRC_DIR/requirements.txt" > "$TMP_DIR/requirements.txt"
mv "$TMP_DIR/requirements.txt" "$SRC_DIR/requirements.txt"

chmod +x "$SRC_DIR/infra/install.sh"
bash "$SRC_DIR/infra/install.sh"
echo "Deploy complete for $SHA"
