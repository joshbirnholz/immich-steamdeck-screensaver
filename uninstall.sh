#!/usr/bin/env bash
set -u
STEAM_ROOT="${STEAM_ROOT:-$HOME/.steam/root}"; [ -d "$STEAM_ROOT/config" ] || STEAM_ROOT="$HOME/.local/share/Steam"
systemctl --user disable --now immich-screensaver.service 2>/dev/null
rm -f "$HOME/.config/systemd/user/immich-screensaver.service"
rm -rf "$STEAM_ROOT/config/uioverrides/screensavers/immich-photos" "$HOME/.local/share/immich-screensaver" "$HOME/.cache/immich-screensaver"
systemctl --user daemon-reload
if [ -f /etc/systemd/system/immich-plugin-update.path ] || [ -d "$HOME/homebrew/immich-screensaver" ]; then
  echo "Removing the silent plugin updater (asks for your sudo password)..."
  sudo systemctl disable --now immich-plugin-update.path 2>/dev/null
  sudo rm -rf /etc/systemd/system/immich-plugin-update.path /etc/systemd/system/immich-plugin-update.service "$HOME/homebrew/immich-screensaver"
  sudo systemctl daemon-reload
fi
if [ -d "$HOME/homebrew/plugins/Immich Screensaver" ]; then
  echo "Removing the Decky plugin (asks for your sudo password)..."
  sudo rm -rf "$HOME/homebrew/plugins/Immich Screensaver" && sudo systemctl restart plugin_loader
fi
echo "Removed. Your config ($HOME/.config/immich-screensaver) was kept."
