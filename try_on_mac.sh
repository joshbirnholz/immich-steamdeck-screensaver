#!/usr/bin/env bash
# Try the screensaver on a Mac (or any desktop) without installing anything permanent.
# Starts the helper + a local web server and opens the player in your default browser. Ctrl-C to stop.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
CONF="$HOME/.config/immich-screensaver/config.json"
mkdir -p "$(dirname "$CONF")"
if [ ! -f "$CONF" ]; then
  cp "$HERE/config.example.json" "$CONF"; chmod 600 "$CONF"
  echo "Created $CONF - edit server_url and api_key, then run this again."; exit 0
fi
PORT="$(python3 -c "import json;print(json.load(open('$CONF')).get('port',8123))")"
WEB="$(mktemp -d /tmp/immich-saver-web.XXXXXX)"
cp "$HERE"/player/{index.html,style.css,player.js} "$WEB/"
echo "window.IMMICH_SAVER = { base: \"http://127.0.0.1:$PORT\" };" > "$WEB/config.js"
python3 "$HERE/immich_proxy.py" --config "$CONF" --check
python3 "$HERE/immich_proxy.py" --config "$CONF" & HELPER=$!
python3 -m http.server 8200 --bind 127.0.0.1 --directory "$WEB" >/dev/null 2>&1 & WEBSRV=$!
trap 'kill $HELPER $WEBSRV 2>/dev/null; echo; echo stopped' EXIT INT TERM
sleep 2
URL="http://127.0.0.1:8200/index.html"
echo "Opening $URL  (press F for full screen; Ctrl-C here to stop)"
(open "$URL" 2>/dev/null || xdg-open "$URL" 2>/dev/null) || echo "Open $URL in a browser."
wait $HELPER
