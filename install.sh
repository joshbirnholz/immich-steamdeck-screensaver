#!/usr/bin/env bash
# Installs the Immich photo screensaver for SteamOS / Steam Deck (run in Desktop Mode).
#   bash install.sh             asks whether to install the Decky plugin too
#   bash install.sh --decky     installs / updates the Decky plugin without asking
#   bash install.sh --no-decky  skips it without asking
#   bash install.sh --self-update / --no-self-update   lets the plugin update itself silently (installs a small root-owned updater)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
NAME="immich-photos"
STEAM_ROOT="${STEAM_ROOT:-$HOME/.steam/root}"
[ -d "$STEAM_ROOT/config" ] || STEAM_ROOT="$HOME/.local/share/Steam"
SAVER="$STEAM_ROOT/config/uioverrides/screensavers/$NAME"
BIN="$HOME/.local/share/immich-screensaver"
CONF="$HOME/.config/immich-screensaver"
UNITS="$HOME/.config/systemd/user"
DECKY_DIR="$HOME/homebrew/plugins"
DECKY_DEST="$DECKY_DIR/Immich Screensaver"
WANT_DECKY=""
WANT_SELF=""
REPO="${REPO:-joshbirnholz/immich-steamdeck-screensaver}"
UNIT_DIR="${UNIT_DIR:-/etc/systemd/system}"
ROOT_DIR="$HOME/homebrew/immich-screensaver"
for a in "$@"; do case "$a" in --decky) WANT_DECKY=y;; --no-decky) WANT_DECKY=n;; --self-update) WANT_SELF=y;; --no-self-update) WANT_SELF=n;; esac; done

[ -d "$STEAM_ROOT" ] || { echo "Can't find your Steam folder ($STEAM_ROOT)."; exit 1; }
command -v python3 >/dev/null || { echo "python3 is required."; exit 1; }

# Questions first, so the rest can run on its own.
if [ -z "$WANT_DECKY" ]; then
  if [ ! -t 0 ]; then
    WANT_DECKY=n
  elif [ -d "$DECKY_DIR" ]; then
    [ -d "$DECKY_DEST" ] && Q="Update" || Q="Install"
    read -r -p "$Q the Decky Loader plugin, so you can change the screensaver's settings from Game Mode? [Y/n] " A
    case "${A:-y}" in [Nn]*) WANT_DECKY=n;; *) WANT_DECKY=y;; esac
  else
    echo "Decky Loader isn't installed here (no $DECKY_DIR), so the Game Mode settings plugin can't be added."
    echo "Install Decky from https://decky.xyz and run 'bash install.sh --decky' afterwards if you want it."
    WANT_DECKY=n
  fi
fi

if [ "$WANT_DECKY" = y ] && [ -z "$WANT_SELF" ]; then
  if [ -t 0 ] && [ -f "$HERE/updater/plugin_updater.py" ]; then
    echo "The plugin can also update itself in the background. That installs a small root-owned updater service whose only job is to"
    echo "install the latest verified release of this plugin from github.com/$REPO (the screensaver itself updates without it)."
    read -r -p "Allow silent plugin updates? [Y/n] " A
    case "${A:-y}" in [Nn]*) WANT_SELF=n;; *) WANT_SELF=y;; esac
  else
    WANT_SELF=n
  fi
fi
[ "$WANT_DECKY" = y ] || WANT_SELF=n

mkdir -p "$SAVER" "$BIN" "$CONF" "$UNITS"
cp "$HERE"/player/{index.html,style.css,player.js} "$SAVER/"
cp "$HERE/immich_proxy.py" "$BIN/"
chmod +x "$BIN/immich_proxy.py"
[ -f "$HERE/VERSION" ] && cp "$HERE/VERSION" "$BIN/VERSION"

if [ ! -f "$CONF/config.json" ]; then
  cp "$HERE/config.example.json" "$CONF/config.json"
  chmod 600 "$CONF/config.json"
  URL=""; KEY=""; EMAIL=""; PASS=""
  if [ -t 0 ]; then
    if [ "$WANT_DECKY" = y ]; then HINT=" - leave blank to enter it in the Decky plugin instead"; else HINT=""; fi
    read -r -p "Immich server URL (e.g. http://192.168.1.50:2283)$HINT: " URL
    if [ -n "$URL" ]; then
      read -r -s -p "Immich API key (needs asset.read, memory.read, person.read) - leave blank to log in with email/password instead: " KEY; echo
      if [ -z "$KEY" ]; then
        read -r -p "Immich email: " EMAIL
        read -r -s -p "Immich password (stored in plain text in $CONF/config.json): " PASS; echo
      fi
    fi
  fi
  python3 - "$CONF/config.json" "$URL" "$KEY" "$EMAIL" "$PASS" <<'PY'
import json, sys
p, url, key, email, pw = sys.argv[1:6]
c = json.load(open(p))
c["server_url"], c["api_key"], c["email"], c["password"] = url.strip(), key.strip(), email.strip(), pw
json.dump(c, open(p, "w"), indent=2)
PY
fi
CONF_BAD="$(python3 -c "
import json
try: json.load(open('$CONF/config.json'))
except Exception as e: print(e)")"
if [ -n "$CONF_BAD" ]; then
  echo
  echo "Warning: $CONF/config.json isn't valid JSON ($CONF_BAD)."
  echo "Your file was left untouched. Fix it (a missing or extra comma near that line is the usual cause), or move it aside"
  echo "(mv $CONF/config.json $CONF/config.broken.json) and re-run this installer to start from a fresh one."
  echo
fi
PORT="$(python3 -c "
import json
try: print(json.load(open('$CONF/config.json')).get('port',8123))
except Exception: print(8123)")"
echo "window.IMMICH_SAVER = { base: \"http://127.0.0.1:$PORT\" };" > "$SAVER/config.js"

READY="$(python3 -c "
import json
try: c = json.load(open('$CONF/config.json'))
except Exception: c = {}
print('yes' if c.get('server_url') and (c.get('api_key') or (c.get('email') and c.get('password'))) and 'PASTE' not in c.get('api_key','') else 'no')")"
CHECK_FAILED=""
if [ "$READY" = yes ]; then
  echo "Testing connection to Immich..."
  python3 "$BIN/immich_proxy.py" --config "$CONF/config.json" --check || CHECK_FAILED=1
else
  echo "No server address or login saved yet - the helper will wait until you add them."
fi

cat > "$UNITS/immich-screensaver.service" <<UNIT
[Unit]
Description=Immich photo screensaver helper

[Service]
ExecStart=/usr/bin/python3 $BIN/immich_proxy.py --config $CONF/config.json
Restart=always
RestartSec=10
Nice=10

[Install]
WantedBy=default.target
UNIT
systemctl --user daemon-reload
systemctl --user enable immich-screensaver.service
systemctl --user restart immich-screensaver.service

if [ "$WANT_DECKY" = y ]; then
  echo
  echo "Installing the Decky plugin. Decky's plugin folder belongs to root, so this asks for your sudo password."
  if [ ! -f "$HERE/decky/dist/index.js" ]; then
    echo "The built plugin (decky/dist/index.js) is missing from this folder - skipping."
  elif sudo -v; then
    sudo rm -rf "$DECKY_DEST"
    sudo mkdir -p "$DECKY_DEST/dist"
    sudo cp "$HERE/decky/main.py" "$HERE/decky/plugin.json" "$HERE/decky/package.json" "$DECKY_DEST/"
    sudo cp "$HERE/decky/dist/index.js" "$DECKY_DEST/dist/"
    sudo chmod -R a+rX "$DECKY_DEST"
    if [ "$WANT_SELF" = y ]; then
      mkdir -p "$HOME/.cache/immich-screensaver/plugin-update"; : > "$HOME/.cache/immich-screensaver/plugin-update/request"
      sudo mkdir -p "$ROOT_DIR"
      sudo install -m 755 -o root -g root "$HERE/updater/plugin_updater.py" "$ROOT_DIR/plugin-updater.py"
      sudo tee "$UNIT_DIR/immich-plugin-update.service" >/dev/null <<UNIT
[Unit]
Description=Update the Immich Screensaver Decky plugin to the latest release

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 $ROOT_DIR/plugin-updater.py --repo $REPO --plugin-dir "$DECKY_DEST"
UNIT
      sudo tee "$UNIT_DIR/immich-plugin-update.path" >/dev/null <<UNIT
[Unit]
Description=Watch for a request to update the Immich Screensaver plugin

[Path]
PathChanged=$HOME/.cache/immich-screensaver/plugin-update/request
Unit=immich-plugin-update.service

[Install]
WantedBy=multi-user.target
UNIT
      sudo systemctl daemon-reload
      sudo systemctl enable --now immich-plugin-update.path && echo "Silent plugin updates are set up (turn them on in the plugin's Updates section)."
    fi
    sudo systemctl restart plugin_loader && echo "Decky plugin installed. Open the Quick Access menu (...) > Decky > Immich Screensaver."
  else
    echo "Couldn't get sudo (SteamOS needs a password set: run 'passwd' once). Skipped; re-run 'bash install.sh --decky' afterwards."
  fi
fi

echo
if [ -n "$CHECK_FAILED" ]; then
  echo "Installed, but the connection test failed. Fix the server address or login (in the Decky plugin or $CONF/config.json)"
  echo "- the helper reloads by itself when the settings change."
else
  echo "Done."
fi
echo "Game Mode > Settings > Customization > Screensaver > pick \"$NAME\"."
