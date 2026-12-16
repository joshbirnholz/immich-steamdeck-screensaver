#!/usr/bin/env bash
# First-time publish: commits everything and pushes to GitHub; the release workflow then publishes v<VERSION>.
# Run from anywhere on a machine where `git push` to GitHub already works.   bash scripts/publish.sh [owner/name]
set -euo pipefail
cd "$(dirname "$0")/.."
REPO="${1:-joshbirnholz/immich-steamdeck-screensaver}"
[ -d .git ] || git init -b main
git add -A
git diff --cached --quiet || git commit -m "Immich screensaver for SteamOS, with a Decky plugin"
git remote get-url origin >/dev/null 2>&1 || git remote add origin "https://github.com/$REPO.git"
git push -u origin HEAD:main
echo "Pushed. The release workflow publishes v$(tr -d '[:space:]' < VERSION): https://github.com/$REPO/actions"
