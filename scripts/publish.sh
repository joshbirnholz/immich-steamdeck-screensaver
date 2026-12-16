#!/usr/bin/env bash
# First-time publish: commits everything, pushes to GitHub and tags the current VERSION (which triggers the release build).
# Run from anywhere on a machine where `git push` to GitHub already works.   bash scripts/publish.sh [owner/name]
set -euo pipefail
cd "$(dirname "$0")/.."
REPO="${1:-joshbirnholz/immich-steamdeck-screensaver}"
[ -d .git ] || git init -b main
git add -A
git diff --cached --quiet || git commit -m "Immich screensaver for SteamOS, with a Decky plugin"
git remote get-url origin >/dev/null 2>&1 || git remote add origin "https://github.com/$REPO.git"
git push -u origin HEAD:main
VER="v$(tr -d '[:space:]' < VERSION)"
git tag -a "$VER" -m "$VER" 2>/dev/null || echo "(tag $VER already exists)"
git push origin "$VER"
echo "Pushed. The release workflow now builds $VER: https://github.com/$REPO/actions"
