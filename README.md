# Immich Photos screensaver for Steam Deck / SteamOS

An Apple TV-style photo screensaver that streams from your Immich server: slow Ken Burns pan/zoom, crossfades,
face-aware framing, portrait photos paired side by side, subtle captions ("5 years ago · Orlando, Florida").

## What it shows
A mixed playlist, default 30% memories · 35% people · 25% nature · 10% favorites:
- **Memories** – Immich's "on this day" memories (falls back to a ±3-day search of past years).
- **People** – your *named* people (favorites first), random photos of them.
- **Nature** – Immich smart (CLIP) search for landscapes, beaches, forests, sky, wildlife, etc. (needs Machine Learning enabled).
- **Favorites** – photos you've starred.

## Layouts
Most photos are full screen. Photos are only grouped when they plausibly belong together: **same day, or same place within a week**.
A portrait can pair with a related portrait (50/50 or 2/3 + 1/3), with a related landscape (landscape gets 2/3), or sit beside
two related landscapes stacked on the other half (three-up). Turn grouping off with `player.pair_portraits: false`.

## Captions
Captions are relevance-based, not random. In `captions.mode: "smart"` (default):
- **Memories** always get one ("5 years ago · June 2021"), with the place as the headline when it's somewhere unusual.
- **Other photos** get a caption only if they were taken somewhere unusual for you (place as headline, month/year below).
  "Everyday" places are the ones that make up a large share of your library (`common_share`, default 8%), plus anything you list in
  `home_places` (city names, e.g. `["Maitland"]`). Photos with no location get no caption.
- The same caption isn't repeated within `min_gap` photos.
`captions.mode` can also be `"always"` (place/date on everything) or `"never"`; `player.show_captions: false` turns them off in the page.
People's names are never shown.

Always skipped: videos, trashed/archived/hidden items, screenshots and screen recordings (filename and folder
patterns, PNGs and screen-sized images with no camera data), messaging-app saves, tiny and extreme-aspect images, and
near-duplicate bursts. Tweak the patterns in `config.json`.

## How it works / storage
Steam loads the page in `screensavers/immich-photos/` but gives it no way to run programs, and it is served over
https, which blocks plain-http LAN servers. So a small helper (`immich_proxy.py`, Python stdlib only) runs as a user
service on `127.0.0.1:8123`. It builds the playlist, holds your API key (never put in the page), and streams
Immich's ~1440px previews to the screensaver on demand. **Nothing is kept permanently**: previews sit in
`~/.cache/immich-screensaver`, capped at 150 MB and 3 days, and purged on start and hourly.

## Install (Desktop Mode, in Konsole)
1. In Immich: *Account Settings → API Keys* → new key with `asset.read`, `memory.read`, `person.read`
   (plus `server.about`/`user.read` if offered).
2. `bash install.sh` – asks for server URL and key, tests the connection, installs and starts the service.
3. Game Mode → Settings → Customization → Screensaver → **immich-photos**.

Uninstall: `bash uninstall.sh`. Preview the selection without installing:
`python3 immich_proxy.py --config ~/.config/immich-screensaver/config.json --check`.
After editing `config.json`: `systemctl --user restart immich-screensaver`.

## Try it on a Mac first
`bash try_on_mac.sh` - first run creates `~/.config/immich-screensaver/config.json` (add your URL and API key), second run checks the
connection, prints a sample of the playlist and opens the slideshow in your browser (F = full screen). Nothing is installed.
Note: this serves the page over http, so it doesn't exercise Steam's https/mixed-content path.

## Excluding things
- `exclude_people`: names. Any photo containing them is skipped everywhere (memories, favorites, nature...).
- `exclude_albums`: album names whose photos are always skipped.
- **Text-heavy photos are skipped** (cards, documents, screenshots, game UIs). The helper asks Immich's OCR how many words are in each
  candidate photo: `exclude_text_words` (25) or more -> skipped. Immich's text recognition has to be enabled and have processed your
  library; if the server has no OCR data, the helper logs that and falls back to the image-search rules below. Results are cached
  (`~/.cache/immich-screensaver/ocr.json`), so only new photos cost a request.
- Exclude queries (an entry can also be `{"query": "photo of a product", "sessions": false}` - for broad subjects that aren't shot in batches, only the top `exclude_query_sure` results are skipped, with no same-session expansion and no text confirmation).
- `exclude_queries`: Immich image-search phrases for subjects to hide (photographed cards, documents, game screenshots...). Immich only
  returns a *ranking* for these (no similarity score), so a rank alone can't say where real matches end. They are combined with OCR:
  a photo that appears in the first `exclude_query_depth` (600) results **and** has at least `exclude_text_confirm_words` (6) words of
  text is skipped. That catches single card/document photos while leaving the tail's false positives alone, since ordinary photos
  rarely have text. Also: the top `exclude_query_sure` (5) results of each query are always skipped, and results shot within
  `exclude_session_minutes` (30) of one of those are skipped too (batches); a batch of `exclude_session_min_hits` (12)+ matches is skipped
  as a whole. Needs Machine Learning (image search) enabled. `--check` lists what each query skips and why.
- Game captures are skipped by filename (Switch `2024...-<hash>.jpg`, Steam `2024...._1.jpg`), console makers in the metadata,
  exact capture sizes (1280x720, 1920x1080, 3840x2160, 1280x800) with no camera data, and the "screenshot of a video game" query.
  Add your own regexes to `exclude_filename_patterns` for anything else.
- Card-shaped (63:88) images with no camera data (e.g. CardConjurer exports) are always skipped; `require_camera_metadata: true`
  skips every non-favorite photo that has no camera make/model (also catches downloads, but also old scans).

## Email/password instead of an API key
Leave `api_key` empty and set `email` and `password` in `config.json`; the helper logs in and renews its session when it expires.
The password is stored in plain text in that file (mode 600), and OAuth/2FA accounts can't use it. An API key limited to
read permissions is safer and can be revoked without changing your password.

## Custom headers
If your server sits behind a gateway that needs extra request headers, add them to `config.json` and restart the helper:
`"headers": { "X-Proxy-Token": "your-secret-value" }`. They're sent on every request to Immich (login included).

## HTTPS certificate errors
The helper also trusts the OS certificate bundle (macOS Python often has none). If your server uses a private CA, set
`ca_file` to its PEM file; as a last resort `insecure_tls: true` skips verification (acceptable on a trusted LAN only).

## Notes
- The Deck must be able to reach Immich (LAN or Tailscale). If it can't, the screensaver shows a message.
- Steam closes the screensaver on any input; the page ignores input.
- Captions and the optional clock drift position slightly to reduce OLED burn-in.
- Tested here against a mock Immich server and headless Chrome, not on a real Deck or Immich instance.


## Stories and repeats
- **Stories:** about `stories.share` (35%) of the playlist is played as stories: 3-6 photos from one trip or event (a memory, or the same
  place within `event_days` days), shown back to back in the order they were taken. A story always opens with a caption: the place if all its photos share one (a named spot beats the city), otherwise when it was ("July 2017", or a range like "July – August 2017"), plus "N years ago" for memories. After that the photos play without repeating it.
  Photos in a story only share a slide with other photos from that story. Set `"enabled": false` to turn this off.
- **No repeats until everything has been shown.** The player keeps track of what it has shown; when it reaches the end of the playlist it asks
  the helper for the current one (rebuilt if it is older than ~20 minutes, so a long-running screensaver keeps getting new photos) and
  plays the photos it hasn't shown yet. Only when nearly everything has been seen does it start over. `playlist_size` (default 300) sets
  how many photos are in one pass; `refresh_minutes` (default 120) is how old a playlist may get while the screensaver is idle.

## Not repeating photos (also across sessions)
The player reports every photo it shows to the helper (`POST /shown`). The helper keeps that history (`shown.json` in the cache folder, 60 days)
and builds each playlist with never-shown photos first, then the ones shown longest ago. A new session also starts by skipping anything
shown in the last `no_repeat_hours` (48), as long as enough unseen photos remain.

## Named places (optional, off by default)
Immich only knows the city/state/country of a photo, so captions say "Chicago, Illinois". Apple Photos has its own database of venues and
landmarks ("McCormick Place"). To get similar names, set `"places": {"provider": "nominatim"}`. The helper then looks up the photos' GPS
coordinates on OpenStreetMap's Nominatim server in the background (1 request/second, about 100 m precision, cached in `places.json`).
**This sends photo locations to that server**; point `url` at your own Nominatim instance to keep them private. Only real venues and
landmarks are used (streets, houses, hospitals, schools, parking... are ignored). Names appear within a few minutes of the first run, and
the playlist rebuilds itself once they are ready. A named spot is treated like any place: if it is where a big share of your photos are
taken, it counts as an everyday place and gets no caption (except as the opener of a story).

## Near-duplicates
Photos that only *look* like repeats (several shots of the same moment, or the same photo uploaded twice) are avoided three ways:
Immich's own duplicate groups (if its duplicate detection has run), a `burst_seconds` (60) window around every photo already chosen, and
`event_cooldown` (30): photos from the same place and day are kept at least that many photos apart, except inside a story.

## Layouts
Single photo, two portraits (50/50 or 2/3 + 1/3), portrait + two landscapes, landscape + portrait (2/3 + 1/3), and **three portraits
side by side**. Multi-photo layouts only combine photos from the same day or place, and the asymmetric ones are randomly mirrored.

## "Over the Years"
Besides single trips and events, about 12% of the playlist (`stories.over_the_years.share`) is shown as "Orlando - Over the Years": one place,
one photo per year, oldest to newest (at least `min_years` different years). Turn it off with `"over_the_years": {"enabled": false}`.

## Hiding photos: the "Screensaver Hide" album
Create an Immich album named **Screensaver Hide** (or whatever `hide_album` says) and add any photo you never want to see; it is skipped
from then on. A screensaver can't take button presses, so this is the way to curate from your phone. `exclude_albums` takes more album names.

## Bursts, stacks and look-alikes across runs
- Immich **stacks** (bursts and edited copies): only one photo of a stack is used, preferring the stack's primary.
- The helper remembers not only which photos were shown but *when they were taken*. A photo shot within `scene_minutes` (10) of one shown
  recently is treated as the same scene and goes to the back of the queue, so a different shot of a moment you just saw doesn't turn up next run.

## "Then and Now"
About 6% of the playlist (`stories.then_and_now.share`) is a pair of photos of the same specific place from years apart
(`min_years_apart`, 3), side by side with the year on each and the caption "Then and Now". With `places` on, "same place" means the same named
venue; without it, a city that isn't an everyday place. Both photos are portrait or both landscape.

## Decky plugin: manage settings from Game Mode
`install.sh` asks whether to install the **Immich Screensaver** Decky plugin (needs Decky Loader and your sudo password, because Decky's
plugin folder belongs to root). `--decky` / `--no-decky` skip the question. Open it from the Quick Access menu (...) > Decky.

It edits the same `~/.config/immich-screensaver/config.json` and the helper reloads by itself a few seconds after a change (no restart needed):
- **Status**: running or not, photos and stories in the playlist, place-name lookups, last error; *Test connection*, *Rebuild playlist now*.
- **Connection**: server address, API key or email/password, extra request headers. Secrets are write-only: the panel only shows whether one is saved.
- **Slideshow**, **Captions & places**, **Photo mix**, **Stories**, **Never show** (hide album, people, albums, search phrases), **Maintenance**
  (forget recently shown, restart helper, log tail).
Settings the panel doesn't cover (nature queries, filename patterns, `exclude_text_words`, ...) stay in `config.json` and are never touched.

If the helper has no server address yet, it waits and starts as soon as you save one in the plugin.
After updating (new zip), run `bash install.sh` again; it re-copies the plugin and restarts Decky's plugin loader.
To rebuild the plugin yourself: `cd decky && npm install && npm run build`.

## Publishing and automatic updates
The code lives at https://github.com/joshbirnholz/immich-steamdeck-screensaver (public, so Decks can check it without credentials).
- **Releases.** `bash scripts/release.sh 1.1.0` bumps `VERSION` and the plugin version, rebuilds the plugin, commits and pushes to `main`.
  GitHub Actions (`.github/workflows/release.yml`) sees the new `VERSION`, creates the tag `v1.1.0` itself and publishes a release with `immich-screensaver.zip`, `Immich-Screensaver-decky.zip` and `SHA256SUMS`.
  The first publish is `bash scripts/publish.sh`.
- **Updates on the Deck.** The plugin's *Updates* section checks the latest release (about once a day, or *Check for updates*). *Update to x.y.z*
  downloads the zip, checks it against `SHA256SUMS`, makes sure the helper is valid Python, keeps a copy of the old files, replaces the screensaver
  page and helper, and restarts the helper. *Go back to the previous version* undoes the last update. Turn on *Update automatically* to skip the button.
  Your `config.json` is never touched, and only the five screensaver files (`immich_proxy.py`, `VERSION` and the three `player/` files) are ever written.
- **The panel itself** is Decky's folder (owned by root), so the updater doesn't replace it; the panel tells you when it's older than the release,
  and `bash install.sh --decky` from the new zip updates it. Changes that are only in the screensaver/helper need nothing more.
- The checksum guards against a corrupt or swapped download, not against someone with push access to the repo, so keep GitHub 2FA on.

## Installing only the plugin
`Immich-Screensaver-decky.zip` (a release asset) works on its own: install it with Decky's developer-mode *Install from ZIP*, open the panel, and press
**Install screensaver**. That downloads the latest release, checks it against `SHA256SUMS`, installs the screensaver page and helper, creates a starter
`config.json` (never overwriting one that exists) and sets up and starts the background service. Enter your Immich address and login in the
panel's *Connection* section, then pick "immich-photos" under Game Mode > Settings > Customization > Screensaver (restart Steam if it isn't listed).

## Silent plugin updates (optional, needs one sudo)
The screensaver and helper update without root. The panel itself lives in Decky's root-owned folder, so updating it silently needs a
small root-owned updater: `bash install.sh --decky --self-update` (or answer Y to the question) installs `~/homebrew/immich-screensaver/plugin-updater.py`
plus a systemd path unit that runs it when the panel writes `~/.cache/immich-screensaver/plugin-update/request`.
- The updater accepts nothing from the panel. It fetches the latest release of the repository baked into its unit, checks the zip against `SHA256SUMS`,
  requires the zip's plugin version to match the release, replaces only `main.py`, `plugin.json`, `package.json` and `dist/index.js`, then restarts Decky.
- Turn it on with *Update this plugin silently too* in the panel's Updates section, or press *Update the plugin now*. The result of the last run is shown there.
- Remove it with `bash uninstall.sh`. It uses root only for that one job; the panel itself still runs as your user.
