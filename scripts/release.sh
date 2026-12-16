#!/usr/bin/env bash
# Cut a new release:  bash scripts/release.sh 1.1.0
# Bumps VERSION and the plugin version, rebuilds the plugin, commits, tags and pushes. GitHub Actions publishes the release;
# Decky devices with auto-update on pick it up within about a day.
set -euo pipefail
cd "$(dirname "$0")/.."
NEW="${1:?usage: scripts/release.sh X.Y.Z}"
[[ "$NEW" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "version must look like 1.2.3"; exit 1; }
[ -z "$(git status --porcelain)" ] || { echo "Commit or stash your changes first."; exit 1; }
echo "$NEW" > VERSION
python3 - "$NEW" <<'PY'
import json, sys
p = "decky/package.json"; d = json.load(open(p)); d["version"] = sys.argv[1]
json.dump(d, open(p, "w"), indent=2); open(p, "a").write("\n")
PY
(cd decky && npm ci --silent && npm run build --silent)
git add -A
git commit -m "Release v$NEW"
git tag -a "v$NEW" -m "v$NEW"
git push origin HEAD "v$NEW"
echo "Tagged v$NEW. Watch the build: https://github.com/$(git remote get-url origin | sed -E 's#.*github.com[:/]##; s#\.git$##')/actions"
