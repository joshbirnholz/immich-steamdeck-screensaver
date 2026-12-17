#!/usr/bin/env python3
"""Immich photo screensaver helper for SteamOS / Steam Deck.

Runs a tiny server on 127.0.0.1 that the screensaver page talks to:

  GET /playlist.json   smart-selected playlist (memories, people, nature, favorites)
  GET /img/<assetId>   preview image streamed from Immich (temp cache, size capped)
  GET /health

Nothing is stored permanently. Previews are cached in ~/.cache/immich-screensaver
with a hard size cap and an age limit, and are purged on start and hourly.
Python 3 standard library only.
"""
import argparse
import bisect
import glob
import hashlib
import json
import math
import os
import random
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULTS = {
    "server_url": "",
    "api_key": "",
    "email": "",
    "password": "",
    "insecure_tls": False,
    "ca_file": "",
    "headers": {},
    "port": 8123,
    "playlist_size": 300,
    "refresh_minutes": 120,
    "mix": {"memories": 0.30, "people": 0.35, "nature": 0.25, "favorites": 0.10},
    "people": {"only_named": True, "include": [], "exclude": [], "max_people": 12},
    "nature_queries": [
        "mountain landscape", "beach sunset", "forest trees", "waterfall", "lake reflection",
        "flowers garden", "ocean waves", "snowy mountains", "clouds blue sky", "desert canyon",
        "autumn leaves", "wildlife animals", "sunrise over hills", "river valley", "starry night sky",
    ],
    "nature_exclude_people": True,
    "captions": {"mode": "smart", "home_places": [], "common_share": 0.08, "min_gap": 4},
    "burst_seconds": 60,            # photos shot within this many seconds of one already chosen are treated as near-duplicates
    "event_cooldown": 30,           # photos from the same place and day are kept at least this many photos apart (except within a story)
    "scene_minutes": 10,            # a photo shot within this long of one shown recently counts as the same scene (shown last)
    "no_repeat_hours": 48,          # photos shown within this long are left out of the first pass of a new session
    "places": {                     # optional: name the actual spot ("McCormick Place") instead of just the city.
        "provider": "off",          # "off" or "nominatim" (OpenStreetMap). Sends photo GPS coordinates (rounded to ~100 m) to that server.
        "url": "https://nominatim.openstreetmap.org/reverse",
        "user_agent": "immich-screensaver (personal photo slideshow)",
        "interval_seconds": 1.1,    # the public server allows at most 1 request per second
        "precision": 3,             # decimal places of lat/lon used (3 is about 110 m); results are cached
    },
    "stories": {                    # play photos from one trip/event back to back, in the order they were taken
        "enabled": True,
        "share": 0.35,              # roughly this fraction of the playlist is shown as stories
        "min_photos": 3,
        "max_photos": 6,
        "event_days": 3,            # photos at the same place within this many days belong to one event
        "spacing": 8,               # at least this many other photos between two stories
        "then_and_now": {           # two photos of the same place from different years, side by side
            "enabled": True,
            "share": 0.06,
            "min_years_apart": 3,
        },
        "over_the_years": {         # "Orlando - Over the Years": one place across several years, oldest to newest
            "enabled": True,
            "share": 0.12,
            "min_years": 3,
        },
    },
    "exclude_people": [],
    "exclude_albums": [],
    "hide_album": "Screensaver Hide",   # photos you add to this Immich album are never shown (create it from your phone)
    "exclude_queries": [
        "Magic: The Gathering trading card", "close-up photo of a trading card",
        "collectible card game cards on a table",
        "digital Magic card render with card frame and text box",
        "screenshot of a video game",
    ],
    "exclude_query_sure": 5,        # the very top matches of each query are always skipped
    "exclude_text_words": 25,       # OCR: a photo with this many words of text is skipped (cards, documents, screenshots)
    "exclude_text_confirm_words": 6,  # OCR: a photo that also ranks in an exclude query needs only this many words
    "exclude_query_depth": 600,     # how far down each query's ranking to look for batches of matches
    "exclude_session_minutes": 30,  # photos this close together in time count as one shooting session
    "exclude_session_min_hits": 12, # a session with this many matches (even none in the top) is skipped as a whole
    "require_camera_metadata": False,
    "max_per_memory": 12,
    "min_long_edge": 1200,
    "exclude_filename_patterns": [
        r"screen[ _-]?shot", r"screen[ _-]?(capture|record)", r"^Screenrecord", r"^Snapchat",
        r"^received_", r"^FB_IMG", r"^IMG-\d{8}-WA", r"^WhatsApp", r"^Messenger", r"^Simulator Screen",
        r"^\d{16}-[0-9A-F]{32}\.",          # Nintendo Switch captures
        r"^\d{14}_\d+\.(jpg|png)$",         # Steam / Steam Deck screenshots
    ],
    "exclude_path_patterns": [r"screenshots?/", r"screen[ _-]?captures?/"],
    "cache_dir": "~/.cache/immich-screensaver",
    "cache_max_mb": 150,
    "cache_max_age_days": 3,
    "preview_size": "preview",
    "player": {
        "seconds_per_photo": 12, "transition_seconds": 2.5, "ken_burns": True,
        "pair_portraits": True, "show_captions": True, "caption_seconds": 6, "show_clock": False,
    },
}

OPTIONAL_KEYS = {"visibility", "withPeople", "withExif", "withStacked"}
CARD_RATIOS = [63 / 88, 88 / 63]  # standard trading-card proportions (MTG, Pokemon, ...), incl. CardConjurer exports
CONSOLE_MAKES = ("nintendo", "sony interactive", "microsoft", "valve")
CAPTURE_SIZES = {(1280, 720), (1920, 1080), (3840, 2160), (1280, 800)}  # Switch / console / Steam Deck capture sizes
SCREEN_RATIOS = [9 / 19.5, 9 / 19, 9 / 20, 9 / 16, 10 / 16, 16 / 9, 19.5 / 9, 16 / 10]


LOG_TAIL = []


def log(*a):
    line = time.strftime("%H:%M:%S") + " " + " ".join(str(x) for x in a)
    print(line, flush=True)
    LOG_TAIL.append(line)
    del LOG_TAIL[:-60]


def deep_merge(base, over):
    out = json.loads(json.dumps(base))
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


# ---------------------------------------------------------------- Immich client
CA_FILE = ""
SYSTEM_CA_BUNDLES = ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt")


def make_ssl_context(insecure=False):
    """Default TLS context, plus the OS certificate bundle (macOS python often ships with no CA list)."""
    ctx = ssl.create_default_context()
    if insecure:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    paths = [CA_FILE] if CA_FILE else []
    try:
        import certifi  # noqa: PLC0415
        paths.append(certifi.where())
    except ImportError:
        pass
    for p in paths + list(SYSTEM_CA_BUNDLES):
        if p and os.path.exists(p):
            try:
                ctx.load_verify_locations(cafile=p)
            except (ssl.SSLError, OSError):
                pass
    return ctx


class ImmichError(Exception):
    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code


class Immich:
    def __init__(self, url, key, insecure=False, timeout=45, email="", password="", headers=None):
        url = url.rstrip("/")
        if not url.endswith("/api"):
            url += "/api"
        self.base, self.key, self.timeout = url, key, timeout
        self.email, self.password, self.token = email, password, None
        self.extra = {str(k): str(v) for k, v in (headers or {}).items()}  # e.g. a reverse-proxy gate header
        self.ctx = make_ssl_context(insecure)

    def login(self):
        req = urllib.request.Request(self.base + "/auth/login", method="POST",
                                     data=json.dumps({"email": self.email, "password": self.password}).encode(),
                                     headers={**self.extra, "Content-Type": "application/json", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.ctx) as r:
                self.token = json.loads(r.read())["accessToken"]
        except urllib.error.HTTPError as e:
            raise ImmichError(f"login failed (HTTP {e.code}) - check email/password; accounts using OAuth or 2FA need an API key", e.code)
        except (urllib.error.URLError, OSError, KeyError, ValueError) as e:
            raise ImmichError(f"login failed: {e}")

    def request(self, method, path, body=None, query=None, raw=False, _relogin=True):
        if not self.key and not self.token:
            self.login()
        try:
            return self._request(method, path, body, query, raw)
        except ImmichError as e:
            if e.code == 401 and self.email and not self.key and _relogin:
                self.login()  # session expired
                return self._request(method, path, body, query, raw)
            raise

    def _request(self, method, path, body=None, query=None, raw=False):
        url = self.base + path + ("?" + urllib.parse.urlencode(query) if query else "")
        data = json.dumps(body).encode() if body is not None else None
        headers = {**self.extra, "Accept": "*/*" if raw else "application/json"}
        if self.key:
            headers["x-api-key"] = self.key
        else:
            headers["Authorization"] = "Bearer " + self.token
        if data is not None:
            headers["Content-Type"] = "application/json"
        last = None
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, data=data, method=method, headers=headers)
                with urllib.request.urlopen(req, timeout=self.timeout, context=self.ctx) as r:
                    payload = r.read()
                    if raw:
                        return payload, r.headers.get("Content-Type", "image/jpeg")
                    return json.loads(payload) if payload else None
            except urllib.error.HTTPError as e:
                detail = e.read()[:200].decode("utf-8", "replace")
                err = ImmichError(f"HTTP {e.code} on {method} {path}: {detail}", e.code)
                if e.code < 500:
                    raise err
                last = err
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                last = ImmichError(f"{method} {path}: {e}")
            time.sleep(1.5 * (attempt + 1))
        raise last

    def search(self, path, body):
        """POST a search; tolerate older servers that reject newer optional fields."""
        try:
            res = self.request("POST", path, body)
        except ImmichError as e:
            if e.code in (400, 422):
                res = self.request("POST", path, {k: v for k, v in body.items() if k not in OPTIONAL_KEYS})
            else:
                raise
        if isinstance(res, list):
            return res
        if isinstance(res, dict):
            a = res.get("assets")
            if isinstance(a, dict):
                return a.get("items") or []
            if isinstance(a, list):
                return a
            return res.get("items") or []
        return []


# ---------------------------------------------------------------- filtering
def parse_dt(a):
    ex = a.get("exifInfo") or {}
    for v in (ex.get("dateTimeOriginal"), a.get("localDateTime"), a.get("fileCreatedAt")):
        if v:
            try:
                return datetime.strptime(v[:19], "%Y-%m-%dT%H:%M:%S")
            except ValueError:
                pass
    return None


def looks_like_screen(w, h):
    if not w or not h:
        return False
    r = w / h
    return any(abs(r - s) / s < 0.02 for s in SCREEN_RATIOS)


def reject_reason(a, cfg):
    """Return None if the asset is OK for a photo slideshow, else a short reason."""
    if a.get("type", "IMAGE") != "IMAGE":
        return "not an image"
    if a.get("isTrashed") or a.get("isArchived") or a.get("isOffline"):
        return "trashed/archived/offline"
    vis = a.get("visibility")
    if vis and vis != "timeline":
        return f"visibility={vis}"
    if cfg["_exclude_people"]:
        for p in a.get("people") or []:
            if (p.get("name") or "").strip().lower() in cfg["_exclude_people"]:
                return "excluded person"
    name, path = a.get("originalFileName") or "", a.get("originalPath") or ""
    for rx in cfg["_name_rx"]:
        if rx.search(name):
            return "filename pattern"
    for rx in cfg["_path_rx"]:
        if rx.search(path):
            return "path pattern"
    mime = (a.get("originalMimeType") or "").lower()
    if mime.startswith("video"):
        return "video"
    ex = a.get("exifInfo") or {}
    w, h = ex.get("exifImageWidth") or 0, ex.get("exifImageHeight") or 0
    if w and h:
        if max(w, h) < cfg["min_long_edge"]:
            return "low resolution"
        r = w / h
        if r < 0.45 or r > 2.6:
            return "extreme aspect ratio"
    camera = bool(ex.get("make") or ex.get("model"))
    gps = ex.get("latitude") is not None
    if not camera and w and h and any(abs(w / h - c) / c < 0.015 for c in CARD_RATIOS):
        return "card-shaped image without camera data"
    if any((ex.get("make") or "").lower().startswith(m) for m in CONSOLE_MAKES):
        return "game console capture"
    if (w, h) in CAPTURE_SIZES and not gps and not ex.get("fNumber") and not ex.get("iso"):
        return "console/screen capture resolution"
    if cfg["require_camera_metadata"] and not camera and not a.get("isFavorite"):
        return "no camera metadata"
    if not camera and not gps and not a.get("isFavorite"):
        if mime == "image/png":
            return "png without camera data"
        if not ex.get("fNumber") and not ex.get("iso") and looks_like_screen(w, h):
            return "screen-sized without camera data"
    return None


def faces_of(a):
    """Normalised face centres (x, y in 0..1) from people + unassigned faces."""
    pts = []
    groups = [p.get("faces") or [] for p in (a.get("people") or [])] + [a.get("unassignedFaces") or []]
    for faces in groups:
        for f in faces:
            W, H = f.get("imageWidth") or 0, f.get("imageHeight") or 0
            if W and H and "boundingBoxX1" in f:
                pts.append((((f["boundingBoxX1"] + f["boundingBoxX2"]) / 2) / W,
                            ((f["boundingBoxY1"] + f["boundingBoxY2"]) / 2) / H))
    return pts


def focus_of(a):
    pts = faces_of(a)
    if not pts:
        return 0.5, 0.45
    x = sum(p[0] for p in pts) / len(pts)
    y = sum(p[1] for p in pts) / len(pts)
    return round(min(max(x, 0.15), 0.85), 3), round(min(max(y, 0.2), 0.8), 3)


def is_portrait(a):
    ex = a.get("exifInfo") or {}
    w, h = ex.get("exifImageWidth") or 0, ex.get("exifImageHeight") or 0
    if str(ex.get("orientation") or "") in ("5", "6", "7", "8"):
        w, h = h, w
    return bool(w and h and h > w * 1.15)


def named_people(a):
    return [p["name"] for p in (a.get("people") or []) if p.get("name")]


def score(a, source):
    s = random.random()
    if a.get("isFavorite"):
        s += 1.0
    if source == "memories" and faces_of(a):
        s += 0.6
    ex = a.get("exifInfo") or {}
    if max(ex.get("exifImageWidth") or 0, ex.get("exifImageHeight") or 0) >= 2400:
        s += 0.25
    return s


INSTITUTION = re.compile(r"\b(campus|healthcare|health care|hospital|medical|clinic|health system)\b", re.I)


def clean_city(city):
    """Immich sometimes puts a full facility name in the city field; use the region instead of a mouthful."""
    city = (city or "").strip()
    if "," in city or len(city.split()) >= 5 or INSTITUTION.search(city):
        return ""
    return city


def place_of(a):
    ex = a.get("exifInfo") or {}
    country = ex.get("country") or ""
    domestic = country in ("United States", "United States of America", "USA", "")
    region = ex.get("state") if domestic else country
    parts = [p for p in (clean_city(ex.get("city")), region or ex.get("country")) if p]
    return ", ".join(dict.fromkeys(parts[:2]))


# ---------------------------------------------------------------- optional: named places (points of interest)
POI_CATEGORIES = {"tourism", "leisure", "historic", "natural", "amenity", "aeroway", "man_made", "building", "shop", "waterway", "railway"}
POI_BLOCKED = {"hospital", "clinic", "doctors", "dentist", "pharmacy", "police", "courthouse", "prison", "parking", "parking_space",
               "fuel", "toilets", "bank", "atm", "social_facility", "nursing_home", "childcare", "kindergarten", "school",
               "fire_station", "post_box", "waste_basket", "bench", "bicycle_parking", "charging_station", "car_wash"}
POI_BUILDINGS = {"commercial", "retail", "civic", "public", "hotel", "stadium", "church", "cathedral", "chapel", "train_station",
                 "university", "college", "museum", "castle", "temple", "mosque", "synagogue", "pavilion", "sports_hall",
                 "transportation", "kiosk", "tower", "lighthouse"}


def poi_from_nominatim(j):
    """The place's own name if the point sits on a real attraction/venue (not a street, house or private address)."""
    if not isinstance(j, dict):
        return ""
    name = (j.get("name") or "").strip()
    cat, typ = j.get("category") or j.get("class"), j.get("type")
    if not name or cat not in POI_CATEGORIES or typ in POI_BLOCKED:
        return ""
    if cat == "building" and typ not in POI_BUILDINGS:
        return ""
    return name


class Geocoder:
    """Looks up place names in the background (rate limited) and caches them on disk, so playlists use what is known so far."""

    def __init__(self, cfg):
        pc = cfg["places"]
        self.enabled = pc["provider"] == "nominatim"
        self.pc = pc
        self.path = os.path.join(os.path.expanduser(cfg["cache_dir"]), "places.json")
        self.cache, self.queue, self.fresh = {}, [], 0
        self.queued, self.worker, self.on_batch = set(), None, None
        self.total = 0
        self.lock = threading.Lock()
        self.ssl = make_ssl_context(False)   # always verify: this talks to a third-party server
        self.pending_path = self.path.replace("places.json", "places_pending.json")
        try:
            with open(self.path) as f:
                self.cache = json.load(f)
        except (OSError, ValueError):
            pass
        try:                                   # locations still to look up when the helper was last stopped
            with open(self.pending_path) as f:
                todo = [c for c in json.load(f) if isinstance(c, str) and c not in self.cache]
            self.queue, self.queued, self.total = todo, set(todo), len(todo)
        except (OSError, ValueError):
            pass

    def resume(self):
        """Carry on with lookups left over from last time (without waiting for a playlist build to find them again)."""
        with self.lock:
            if self.enabled and self.queue and not (self.worker and self.worker.is_alive()):
                self.worker = threading.Thread(target=self.run, daemon=True)
                self.worker.start()

    def save_pending(self):
        try:
            with self.lock:
                todo = list(self.queue)
            with open(self.pending_path + ".tmp", "w") as f:
                json.dump(todo, f)
            os.replace(self.pending_path + ".tmp", self.pending_path)
        except OSError:
            pass

    def cell(self, a):
        ex = a.get("exifInfo") or {}
        lat, lon = ex.get("latitude"), ex.get("longitude")
        if lat is None or lon is None:
            return None
        p = self.pc["precision"]
        return f"{round(float(lat), p)},{round(float(lon), p)}"

    def name_for(self, a):
        if not self.enabled:
            return ""
        c = self.cell(a)
        return self.cache.get(c, "") if c else ""

    def enqueue(self, assets):
        if not self.enabled:
            return
        with self.lock:
            for a in assets:
                c = self.cell(a)
                if c and c not in self.cache and c not in self.queued:
                    self.queued.add(c)
                    self.queue.append(c)
                    self.total += 1
            if self.queue and not (self.worker and self.worker.is_alive()):
                self.worker = threading.Thread(target=self.run, daemon=True)
                self.worker.start()
        self.save_pending()

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path + ".tmp", "w") as f:
                json.dump(self.cache, f)
            os.replace(self.path + ".tmp", self.path)
        except OSError:
            pass
        self.save_pending()

    def lookup(self, cell):
        lat, lon = cell.split(",")
        q = urllib.parse.urlencode({"format": "jsonv2", "lat": lat, "lon": lon, "zoom": 18, "addressdetails": 0, "accept-language": "en"})
        req = urllib.request.Request(self.pc["url"] + ("&" if "?" in self.pc["url"] else "?") + q, headers={"User-Agent": self.pc["user_agent"]})
        with urllib.request.urlopen(req, timeout=20, context=self.ssl) as r:
            return poi_from_nominatim(json.loads(r.read()))

    def run(self):
        host = urllib.parse.urlparse(self.pc["url"]).netloc
        log(f"place names: looking up {len(self.queue)} locations on {host} in the background (about one per {self.pc['interval_seconds']:g}s)")
        errors, done = 0, 0
        while True:
            with self.lock:
                if not self.queue:
                    break
                cell = self.queue.pop(0)
            try:
                self.cache[cell] = self.lookup(cell)
                errors, done = 0, done + 1
                self.fresh += 1
            except urllib.error.HTTPError as e:
                errors += 1
                log(f"place lookup: {host} answered HTTP {e.code} {e.reason}" + (" - waiting a minute" if e.code in (429, 503) else ""))
                with self.lock:
                    self.queue.insert(0, cell)       # never remember a failure as "no venue here"
                if e.code in (429, 503):
                    time.sleep(60)
            except (OSError, ValueError) as e:
                errors += 1
                log(f"place lookup: could not reach {host}: {e}")
                with self.lock:
                    self.queue.insert(0, cell)
            if errors >= 5:
                log("place lookups keep failing; pausing them until the helper restarts")
                break
            if done and done % 10 == 0:
                self.save()
                venues = sum(1 for v in self.cache.values() if v)
                log(f"place names: {done}/{self.total} looked up, {venues} named venues so far")
            if self.fresh and self.fresh % 150 == 0:
                if self.on_batch:
                    self.on_batch()          # rebuild at the next request so new names get used
            time.sleep(self.pc["interval_seconds"])
        self.save()
        with self.lock:
            self.queued = set(self.queue)      # anything left (after repeated failures) is retried next start
        venues = sum(1 for v in self.cache.values() if v)
        names = sorted({v for v in self.cache.values() if v})
        log(f"place lookups finished: {len(self.cache)} locations known, {venues} with a named venue")
        if names:
            log("place names found, e.g.:", "; ".join(random.sample(names, min(12, len(names)))))
        if self.fresh >= 20 and self.on_batch:
            self.fresh = 0
            self.on_batch()
        self.total = 0


_GEO = {}


def get_geo(cfg):
    if "g" not in _GEO:
        _GEO["g"] = Geocoder(cfg)
    return _GEO["g"]


def common_places(cands, cfg, key=place_of):
    """Places that make up a big share of the library (home, work...) - not worth a caption."""
    cc = cfg["captions"]
    counts, seen = {}, set()
    for a, _, _ in cands:
        if a["id"] in seen:
            continue
        seen.add(a["id"])
        p = key(a)
        if p:
            counts[p] = counts.get(p, 0) + 1
    total = sum(counts.values())
    common = {p for p, n in counts.items() if total >= 30 and n / total >= cc["common_share"]}
    homes = {h.strip().lower() for h in cc["home_places"] if h.strip()}
    for p in counts:
        if p.lower() in homes or p.split(",")[0].strip().lower() in homes:
            common.add(p)
    return common


def captions(a, source, hint, common, mode, place=None):
    """Smart captions: only say something when it adds information.
    - memories: always (how long ago), plus the place if it's out of the ordinary
    - anything else: the place, but only if it's somewhere unusual for this library
    Everyday places and photos without a location get no caption."""
    if mode == "never":
        return "", ""
    dt = parse_dt(a)
    date = dt.strftime("%B %Y") if dt else ""
    place = place or place_of(a)
    if mode == "always":
        if source == "memories" and hint:
            return (place or hint), " \u00b7 ".join(x for x in ((hint if place else ""), date) if x)
        return (place or date), (date if place else "")
    unusual = bool(place) and place not in common
    if source == "memories" and hint:
        return (place, f"{hint} \u00b7 {date}") if unusual else (hint, date)
    if unusual:
        return place, date
    return "", ""


# ---------------------------------------------------------------- selection
class Builder:
    def __init__(self, cfg, history=None, scenes=None):
        self.cfg = cfg
        self.scenes = sorted(scenes or [])      # (capture time, when shown) of photos shown recently
        self.scene_t = [x[0] for x in self.scenes]
        self.taken_stacks = set()
        self.history = history if history is not None else {}     # asset id -> when it was last shown
        self.geo = get_geo(cfg)
        self.c = Immich(cfg["server_url"], cfg["api_key"], cfg["insecure_tls"], email=cfg["email"], password=cfg["password"], headers=cfg["headers"])
        self.pool = ThreadPoolExecutor(6)
        self.today = datetime.now()
        self.excluded = set()
        self.taken_dups = set()
        self.clip_pool = set()          # everything the exclude queries returned (candidates to confirm with OCR)
        self.common = set()
        self.ocr_path = os.path.join(os.path.expanduser(cfg["cache_dir"]), "ocr.json")
        self.ocr = {}                   # asset id -> number of words OCR found (stable per asset, so cached on disk)
        self.ocr_failures = 0
        self.ocr_ok = 0
        try:
            with open(self.ocr_path) as f:
                self.ocr = json.load(f)
        except (OSError, ValueError):
            pass

    def enrich(self, assets):
        want_people = bool(self.cfg["_exclude_people"])
        need = [a for a in assets if "exifInfo" not in a or (want_people and "people" not in a)]
        if need:
            def one(a):
                try:
                    a.update(self.c.request("GET", f"/assets/{a['id']}"))
                except ImmichError:
                    pass
            list(self.pool.map(one, need))
        return assets

    def load_exclusions(self):
        """IDs to always skip.

        Immich's image search only gives a ranking (no score), so where the real matches end is unknown.
        Instead of a fixed cutoff, use shooting sessions: photos of cards/documents are taken in batches a few minutes apart,
        while wrongly-matched photos further down the ranking are isolated. For each query:
          1. the top `exclude_query_sure` results are skipped;
          2. any other result in the first `exclude_query_depth` that was shot in the same session as a skipped photo is skipped;
          3. a session holding `exclude_session_min_hits` or more results is skipped even if none are at the very top.
        """
        cfg, ids = self.cfg, set()
        depth = cfg["exclude_query_depth"]
        self.exclusion_report = {}

        def run(entry):
            query = entry["query"] if isinstance(entry, dict) else entry
            out, page = [], 1
            while len(out) < depth:
                try:
                    items = self.c.search("/search/smart", {"query": query, "type": "IMAGE", "size": 100, "page": page})
                except ImmichError as e:
                    log("exclude query unavailable (is Machine Learning enabled?):", e)
                    break
                out += items
                if len(items) < 100:
                    break
                page += 1
            return entry, out[:depth]

        gap = cfg["exclude_session_minutes"] * 60
        for entry, res in self.pool.map(run, cfg["exclude_queries"]):
            query = entry["query"] if isinstance(entry, dict) else entry
            use_sessions = entry.get("sessions", True) if isinstance(entry, dict) else True
            sure = {x["id"] for x in res[: cfg["exclude_query_sure"]]}
            timed = []
            for rank, x in enumerate(res):
                dt = parse_dt(x)
                if dt:
                    timed.append((dt.timestamp(), x["id"], rank))
            timed.sort()
            clusters, cur = [], []
            for t in timed:
                if cur and t[0] - cur[-1][0] > gap:
                    clusters.append(cur)
                    cur = []
                cur.append(t)
            if cur:
                clusters.append(cur)
            hit, why = set(sure), {i: "top" for i in sure}
            for cl in (clusters if use_sessions else []):
                members = {i for _, i, _ in cl}
                if members & sure:
                    for i in members - hit:
                        why[i] = "same session as a top match"
                    hit |= members
                elif len(cl) >= cfg["exclude_session_min_hits"]:
                    for i in members:
                        why[i] = f"session of {len(cl)} matches"
                    hit |= members
            ids |= hit
            if use_sessions:
                self.clip_pool.update(x["id"] for x in res)
            self.exclusion_report[query] = (len(res), len(hit), why, {x["id"]: x for x in res})
            log(f"exclude query {query!r}: {len(hit)} skipped of top {len(res)}")
        names = [n for n in list(cfg["exclude_albums"]) + [cfg["hide_album"]] if n and n.strip()]
        if names:
            wanted = {n.strip().lower() for n in names}
            found = set()
            try:
                for alb in self.c.request("GET", "/albums") or []:
                    nm = (alb.get("albumName") or "").strip().lower()
                    if nm in wanted:
                        detail = self.c.request("GET", f"/albums/{alb['id']}")
                        ids.update(x["id"] for x in (detail or {}).get("assets") or [])
                        found.add(nm)
                        log(f"hiding album '{alb.get('albumName')}' ({len((detail or {}).get('assets') or [])} photos)")
            except ImmichError as e:
                log("albums unavailable:", e)
            if cfg["hide_album"] and cfg["hide_album"].strip().lower() not in found and not getattr(Builder, "_hint_shown", False):
                Builder._hint_shown = True
                log(f"tip: add photos to an Immich album named '{cfg['hide_album']}' to keep them out of the screensaver")
        self.excluded = ids
        log(f"exclusions: {len(ids)} assets in total")

    # -- candidate sources: each returns [(asset, group, hint)]
    def memories(self):
        out = []
        try:
            try:
                mems = self.c.request("GET", "/memories", query={"for": self.today.strftime("%Y-%m-%dT%H:%M:%S.000Z")})
            except ImmichError as e:
                if e.code not in (400, 422):
                    raise
                mems = self.c.request("GET", "/memories")
        except ImmichError as e:
            log("memories unavailable:", e)
            mems = []
        for m in mems or []:
            yr = (m.get("data") or {}).get("year")
            n = self.today.year - yr if yr else 0
            hint = f"{n} year{'s' if n != 1 else ''} ago" if n > 0 else "Memory"
            for a in m.get("assets") or []:
                out.append((a, "mem:" + m["id"], hint))
        if out:
            return out
        # Fallback: build "on this day" ourselves from the last 30 years.
        def year(y):
            try:
                day = self.today.replace(year=y)
            except ValueError:
                return []
            body = {"type": "IMAGE", "size": 40, "withExif": True, "withPeople": True, "visibility": "timeline",
                    "takenAfter": (day - timedelta(days=3)).strftime("%Y-%m-%dT00:00:00.000Z"),
                    "takenBefore": (day + timedelta(days=3)).strftime("%Y-%m-%dT23:59:59.000Z")}
            try:
                n = self.today.year - y
                return [(a, f"mem:{y}", f"{n} year{'s' if n != 1 else ''} ago") for a in self.c.search("/search/metadata", body)]
            except ImmichError:
                return []
        for chunk in self.pool.map(year, range(self.today.year - 1, self.today.year - 31, -1)):
            out.extend(chunk)
        return out

    def people(self, quota):
        pc = self.cfg["people"]
        try:
            res = self.c.request("GET", "/people", query={"withHidden": "false", "size": 500})
        except ImmichError as e:
            log("people unavailable:", e)
            return []
        people = res.get("people", []) if isinstance(res, dict) else res
        inc = [x.lower() for x in pc["include"]]
        exc = [x.lower() for x in pc["exclude"]]
        ok = []
        for p in people:
            nm = (p.get("name") or "").strip()
            if p.get("isHidden") or (pc["only_named"] and not nm) or nm.lower() in exc:
                continue
            if inc and nm.lower() not in inc:
                continue
            ok.append(p)
        random.shuffle(ok)
        ok.sort(key=lambda p: not p.get("isFavorite"))
        ok = ok[: pc["max_people"]]
        if not ok:
            return []
        per = max(15, math.ceil(quota * 3 / len(ok)))
        def one(p):
            body = {"type": "IMAGE", "personIds": [p["id"]], "size": per, "withExif": True, "withPeople": True, "visibility": "timeline", "withStacked": True}
            try:
                return [(a, "person:" + p["id"], "") for a in self.c.search("/search/random", body)]
            except ImmichError as e:
                log("person search failed:", e)
                return []
        return [x for chunk in self.pool.map(one, ok) for x in chunk]

    def nature(self, quota):
        qs = random.sample(self.cfg["nature_queries"], min(len(self.cfg["nature_queries"]), 10))
        per = max(12, math.ceil(quota * 3 / len(qs)))
        def one(q):
            body = {"query": q, "type": "IMAGE", "size": per, "page": random.randint(1, 2), "withExif": True, "withPeople": True, "visibility": "timeline", "withStacked": True}
            try:
                return [(a, "q:" + q, "") for a in self.c.search("/search/smart", body)]
            except ImmichError as e:
                log("smart search unavailable:", e)
                return []
        return [x for chunk in self.pool.map(one, qs) for x in chunk]

    def favorites(self, quota):
        body = {"type": "IMAGE", "isFavorite": True, "size": max(30, quota * 3), "withExif": True, "withPeople": True, "visibility": "timeline", "withStacked": True}
        try:
            return [(a, "fav", "") for a in self.c.search("/search/random", body)]
        except ImmichError as e:
            log("favorites unavailable:", e)
            return []

    # -- OCR
    def ocr_words(self, aid):
        """Words of text Immich's OCR found in the photo, or None if unknown/unavailable."""
        if aid in self.ocr:
            return self.ocr[aid]
        if self.ocr_failures >= 5 and not self.ocr_ok:
            return None                      # server has no OCR endpoint; stop trying
        try:
            data = self.c.request("GET", f"/assets/{aid}/ocr")
        except ImmichError:
            self.ocr_failures += 1
            return None
        self.ocr_ok += 1
        words = 0
        for box in data if isinstance(data, list) else []:
            if (box.get("textScore") if box.get("textScore") is not None else 1) >= 0.5:
                words += len(re.findall(r"[^\W_]{2,}", box.get("text") or ""))
        self.ocr[aid] = words
        return words

    def prefetch_ocr(self, assets):
        todo = [a["id"] for a in assets if a["id"] not in self.ocr]
        if todo:
            list(self.pool.map(self.ocr_words, todo))

    def save_ocr(self):
        try:
            os.makedirs(os.path.dirname(self.ocr_path), exist_ok=True)
            keep = dict(list(self.ocr.items())[-20000:])
            with open(self.ocr_path + ".tmp", "w") as f:
                json.dump(keep, f)
            os.replace(self.ocr_path + ".tmp", self.ocr_path)
        except OSError:
            pass

    def story_caption(self, photos, source, hint, years=False, then_now=False):
        """(title, subtitle) for the first photo of a story."""
        if then_now:
            return self.then_now_key(photos[0]) or place_of(photos[0]), "Then and Now"
        if years:
            return place_of(photos[0]), "Over the Years"
        pois = {self.geo.name_for(p) for p in photos}
        cities = {place_of(p) for p in photos}
        place = (pois.pop() if len(pois) == 1 else "") or (cities.pop() if len(cities) == 1 else "")
        times = sorted(d for d in (parse_dt(p) for p in photos) if d)
        if times:
            first, last = times[0].strftime("%B %Y"), times[-1].strftime("%B %Y")
            if first == last:
                date = first
            elif times[0].year == times[-1].year:
                date = f"{times[0].strftime('%B')} \u2013 {last}"
            else:
                date = f"{first} \u2013 {last}"
        else:
            date = ""
        ago = hint if source == "memories" and hint else ""
        if place:
            return place, " \u00b7 ".join(x for x in (ago, date) if x)
        if ago:
            return ago, date
        return date, ""

    def shown_at(self, a):
        """When this photo - or a look-alike shot within `scene_minutes` of it - was last shown (0 = never)."""
        h = self.history.get(a["id"], 0)
        w = self.cfg["scene_minutes"] * 60
        if w and self.scenes:
            dt = parse_dt(a)
            if dt:
                t = dt.timestamp()
                i = bisect.bisect_left(self.scene_t, t - w)
                while i < len(self.scenes) and self.scene_t[i] <= t + w:
                    h = max(h, self.scenes[i][1])
                    i += 1
        return h

    @staticmethod
    def is_primary(a):
        st = a.get("stack") or {}
        return not st or st.get("primaryAssetId") in (None, a["id"])

    def then_now_key(self, a):
        """What makes two photos 'the same place' for Then and Now: a named venue, else a city that isn't an everyday place."""
        poi = self.geo.name_for(a)
        if poi:
            return poi
        if self.geo.enabled:
            return None
        p = place_of(a)
        return p if p and p not in self.common else None

    # -- selection
    def accepted(self, source, cands, taken_ids, taken_times):
        """Generator over filtered, ranked, group-capped candidates."""
        uniq = {}
        for a, g, h in cands:
            uniq.setdefault(a["id"], (a, g, h))
        cands = list(uniq.values())
        self.enrich([c[0] for c in cands])
        stats = {}
        ranked = []
        for a, g, h in cands:
            why = reject_reason(a, self.cfg)
            if not why and a["id"] in self.excluded:
                why = "excluded (card-photo query / album)"
            if not why and source == "nature" and self.cfg["nature_exclude_people"] and (named_people(a) or faces_of(a)):
                why = "people in nature slice"
            if why:
                stats[why] = stats.get(why, 0) + 1
            else:
                ranked.append((score(a, source), a, g, h))
        # Text check: cards, documents and screenshots are full of text; ordinary photos mostly aren't.
        self.prefetch_ocr([a for _, a, _, _ in ranked])
        kept = []
        for sc, a, g, h in ranked:
            w = self.ocr.get(a["id"])
            why = None
            if w is not None and w >= self.cfg["exclude_text_words"]:
                why = "text-heavy (cards/documents/screenshots)"
            elif w is not None and w >= self.cfg["exclude_text_confirm_words"] and a["id"] in self.clip_pool:
                why = "looks like an excluded subject and has text"
            if why:
                stats[why] = stats.get(why, 0) + 1
            else:
                kept.append((sc, a, g, h))
        ranked = kept
        # Never-shown photos first (best first), then previously shown ones, least recently shown first.
        ranked.sort(key=lambda t: (self.shown_at(t[1]), 0 if self.is_primary(t[1]) else 1, -t[0]))
        self.geo.enqueue([a for _, a, _, _ in ranked])
        log(f"{source}: {len(ranked)}/{len(cands)} usable", dict(stats) if stats else "")
        groups = len({g for _, _, g, _ in ranked}) or 1
        cap = self.cfg["max_per_memory"] if source == "memories" else max(3, math.ceil(self.cfg["playlist_size"] * 0.6 / groups))
        counts = {}
        for _, a, g, h in ranked:
            if a["id"] in taken_ids or counts.get(g, 0) >= cap:
                continue
            stk = (a.get("stack") or {}).get("id")
            if stk and stk in self.taken_stacks:
                continue  # one photo per burst stack
            dup = a.get("duplicateId")
            if dup and dup in self.taken_dups:
                continue  # Immich's own duplicate detection says we already have this photo (or a copy of it)
            dt = parse_dt(a)
            t = int(dt.timestamp()) if dt else None
            if t is not None and any(abs(t - x) < self.cfg["burst_seconds"] for x in taken_times):
                continue  # burst / near-duplicate
            counts[g] = counts.get(g, 0) + 1
            taken_ids.add(a["id"])
            if dup:
                self.taken_dups.add(dup)
            if stk:
                self.taken_stacks.add(stk)
            if t is not None:
                taken_times.append(t)
            yield a, g, h

    def build(self):
        cfg, total = self.cfg, self.cfg["playlist_size"]
        self.load_exclusions()
        mix = {k: v for k, v in cfg["mix"].items() if v > 0}
        norm = sum(mix.values())
        quota = {k: max(1, round(total * v / norm)) for k, v in mix.items()}
        fetch = {
            "memories": lambda: self.memories(),
            "people": lambda: self.people(quota["people"]),
            "nature": lambda: self.nature(quota["nature"]),
            "favorites": lambda: self.favorites(quota["favorites"]),
        }
        cands = {src: fetch[src]() for src in quota}
        self.common = common_places([c for v in cands.values() for c in v], cfg, key=lambda a: self.geo.name_for(a) or place_of(a))
        log("everyday places (no caption):", sorted(self.common)[:8])
        taken_ids, taken_times, gens, picked = set(), [], {}, {}
        for src in quota:
            gens[src] = self.accepted(src, cands[src], taken_ids, taken_times)
            picked[src] = [(src, *x) for _, x in zip(range(quota[src]), gens[src])]
        # redistribute shortfall to sources that still have photos
        short = total - sum(len(v) for v in picked.values())
        live = list(gens)
        while short > 0 and live:
            for src in list(live):
                nxt = next(gens[src], None)
                if nxt is None:
                    live.remove(src)
                else:
                    picked[src].append((src, *nxt))
                    short -= 1
                    if short <= 0:
                        break
        lists = {s: spread(v) for s, v in picked.items() if v}
        counts = {s: len(v) for s, v in lists.items()}
        seq = cooldown_order(make_stories(interleave(lists), cfg, self.then_now_key), cfg)
        items, last_shown, story_seen = [], {}, {}
        members = {}
        for src, a, g, h, story in seq:
            if story:
                members.setdefault(story[0], []).append(a)
        mode = cfg["captions"]["mode"]
        for idx, (src, a, g, h, story) in enumerate(seq):
            fx, fy = focus_of(a)
            title, sub = captions(a, src, h, self.common, mode, place=self.geo.name_for(a) or None)
            key = (title, sub if src == "memories" else "")   # memory captions carry their own date, so only repeat-check places
            if story and mode != "never":
                seen = story_seen.setdefault(story[0], set())
                if story[1] == 0:
                    # A story always opens with a caption: the place if every photo shares one (a named spot beats the city), else the dates.
                    title, sub = self.story_caption(members[story[0]], src, h, years=story[0].startswith("y"), then_now=story[0].startswith("t"))
                    seen.add(title)
                    if h:
                        seen.add(h)
                elif title and title not in seen and story[0][0] == "s":
                    seen.add(title)          # a later photo somewhere new in the story may say so, once
                    last_shown[key] = idx
                else:
                    title, sub = "", ""      # otherwise the story lets its photos play
            elif title and idx - last_shown.get(key, -999) <= cfg["captions"]["min_gap"]:
                title, sub = "", ""      # same caption was on screen within the last few photos
            elif title:
                last_shown[key] = idx
            dt = parse_dt(a)
            items.append({"id": a["id"], "url": "/img/" + a["id"], "source": src, "title": title, "sub": sub, "fx": fx, "fy": fy,
                          "day": dt.strftime("%Y-%m-%d") if dt else "", "place": place_of(a), "portrait": is_portrait(a),
                          "t": int(dt.timestamp()) if dt else 0, "year": dt.year if dt else 0}
                         | ({"story": story[0], "story_i": story[1], "story_n": story[2]} if story else {}))
        self.save_ocr()
        if self.ocr_failures >= 5 and not self.ocr_ok:
            log("OCR data not available from this server - text-based exclusion is off (Immich OCR needs to be enabled)")
        elif len(self.ocr) >= 50 and not any(self.ocr.values()):
            log("OCR found no text in any photo - is text recognition enabled/finished in Immich? (text-based exclusion is inactive)")
        n_story = sum(1 for i in items if "story" in i)
        log("playlist:", len(items), counts, f"({n_story} photos in {len({i['story'] for i in items if 'story' in i})} stories)")
        return {"generated": datetime.now().isoformat(timespec="seconds"), "player": cfg["player"], "items": items}


def dt_of(a):
    return parse_dt(a)


def make_stories(seq, cfg, key_fn=None):
    """Group photos of one trip/event into runs that play consecutively in chronological order.

    An event is a memory, or photos taken at the same named place within `event_days` of each other.
    Returns (new sequence, {story id: first index}); each moved tuple gets (story id, position, length) appended.
    """
    sc = cfg["stories"]
    if not sc.get("enabled") or not seq:
        return [t + (None,) for t in seq]
    rows = []
    for i, (src, a, g, h) in enumerate(seq):
        dt = parse_dt(a)
        rows.append((i, dt.timestamp() if dt else None, place_of(a), g if str(g).startswith("mem:") else None))
    events, member_of = {}, {}
    for i, ts, place, mem in rows:                       # 1. memories are events already
        if mem:
            events.setdefault(mem, []).append(i)
            member_of[i] = mem
    loose = sorted((r for r in rows if r[0] not in member_of and r[1] is not None and r[2]), key=lambda r: (r[2], r[1]))
    cur, n = [], 0
    for r in loose + [None]:                             # 2. same place + close in time
        if r is not None and cur and r[2] == cur[-1][2] and r[1] - cur[-1][1] <= sc["event_days"] * 86400:
            cur.append(r)
            continue
        if cur:
            events["place:%d" % n] = [c[0] for c in cur]
            n += 1
        cur = [r] if r is not None else []
    ts_of = {r[0]: r[1] for r in rows}
    chosen = []                                          # [(kind, photo indexes)], kind "y" = over the years, "s" = one event
    used = set()
    tn = sc.get("then_and_now") or {}
    if tn.get("enabled") and key_fn:                     # "Then and Now": the same specific place in two different years
        by_key = {}
        for i, ts, place, mem in rows:
            k = key_fn(seq[i][1]) if ts is not None else None
            if k:
                by_key.setdefault(k, []).append(i)
        pairs = []
        for k, ids in by_key.items():
            ids.sort(key=lambda i: ts_of[i])
            found = None
            for e in ids:
                for l in reversed(ids):
                    if (datetime.fromtimestamp(ts_of[l]).year - datetime.fromtimestamp(ts_of[e]).year >= tn.get("min_years_apart", 3)
                            and is_portrait(seq[e][1]) == is_portrait(seq[l][1])):
                        found = (e, l)
                        break
                if found:
                    break
            if found:
                pairs.append(found)
        random.shuffle(pairs)
        tbudget = int(len(seq) * tn.get("share", 0.06))
        for e, l in pairs:
            if tbudget <= 0:
                break
            chosen.append(("t", [e, l]))
            used.update((e, l))
            tbudget -= 2
    yc = sc.get("over_the_years") or {}
    if yc.get("enabled"):                                # "Orlando - Over the Years": one place, one photo per year
        by_place = {}
        for i, ts, place, mem in rows:
            if place and ts is not None and i not in used:
                by_place.setdefault(place, {}).setdefault(datetime.fromtimestamp(ts).year, []).append(i)
        years_c = [(p, y) for p, y in by_place.items() if len(y) >= max(2, yc.get("min_years", 3))]
        random.shuffle(years_c)
        years_c.sort(key=lambda c: -len(c[1]))
        ybudget = int(len(seq) * yc.get("share", 0.12))
        for place, by_year in years_c:
            if ybudget <= 0:
                break
            years = sorted(by_year)
            if len(years) > sc["max_photos"]:
                step = len(years) / sc["max_photos"]
                years = [years[int(k * step)] for k in range(sc["max_photos"])]
            ids = [random.choice(by_year[y]) for y in years]
            chosen.append(("y", ids))
            used.update(ids)
            ybudget -= len(ids)
    cands = []
    for ids in events.values():                          # an event never spans a long gap (e.g. one memory mixing years)
        timed = sorted((i for i in ids if ts_of[i] is not None and i not in used), key=lambda i: ts_of[i])
        run = []
        for i in timed + [None]:
            if i is not None and (not run or ts_of[i] - ts_of[run[-1]] <= sc["event_days"] * 86400):
                run.append(i)
                continue
            if len(run) >= sc["min_photos"]:
                cands.append(run)
            run = [i] if i is not None else []
    random.shuffle(cands)
    cands.sort(key=lambda ids: -min(len(ids), sc["max_photos"]) + random.random() * 3)   # prefer bigger events, with some variety
    budget = int(len(seq) * sc["share"]) - sum(len(ids) for _, ids in chosen)
    for ids in cands:
        if budget <= 0:
            break
        ids = sorted(ids, key=lambda i: (ts_of[i] is None, ts_of[i] or 0))
        if len(ids) > sc["max_photos"]:                  # evenly thin out a big event
            step = len(ids) / sc["max_photos"]
            ids = [ids[int(k * step)] for k in range(sc["max_photos"])]
        chosen.append(("s", ids))
        budget -= len(ids)
    story_of = {}
    for k, (kind, ids) in enumerate(chosen):
        for pos, i in enumerate(ids):
            story_of[i] = (f"{kind}{k}", pos, len(ids), ids)
    out, pending, since, emitted = [], [], 10 ** 6, set()
    def emit(ids, k):
        for pos, i in enumerate(ids):
            out.append(seq[i] + ((k, pos, len(ids)),))
    for i, t in enumerate(seq):
        if i in story_of:
            k, pos, n_, ids = story_of[i]
            if k in emitted or any(x == k for x, _ in pending):
                continue
            if since >= sc["spacing"]:
                emit(ids, k)
                emitted.add(k)
                since = 0
            else:
                pending.append((k, ids))
            continue
        out.append(t + (None,))
        since += 1
        if pending and since >= sc["spacing"]:
            k, ids = pending.pop(0)
            emit(ids, k)
            emitted.add(k)
            since = 0
    for k, ids in pending:                               # leftovers go at the end
        emit(ids, k)
    return out


def cooldown_order(seq, cfg):
    """Keep photos of the same place and day well apart, so a second shot of the same scene doesn't look like a repeat.

    Stories stay together as one block. Returns the same tuples in a new order (greedy: the earliest block that is allowed)."""
    gap = cfg["event_cooldown"]
    if gap <= 0 or len(seq) < 3:
        return seq
    blocks = []
    for t in seq:
        if t[4] and blocks and blocks[-1][0][4] and blocks[-1][0][4][0] == t[4][0]:
            blocks[-1].append(t)
        else:
            blocks.append([t])

    def key(b):
        a = b[0][1]
        dt = parse_dt(a)
        place, day = place_of(a), dt.strftime("%Y-%m-%d") if dt else ""
        return (place, day) if (place or day) else None

    keys = [key(b) for b in blocks]
    last, out, n = {}, [], 0
    remaining = list(range(len(blocks)))
    while remaining:
        pick = next((i for i in remaining if keys[i] is None or n - last.get(keys[i], -10 ** 9) >= gap), None)
        if pick is None:                                  # nothing is far enough away: take the one used longest ago
            pick = min(remaining, key=lambda i: last.get(keys[i], -10 ** 9))
        remaining.remove(pick)
        out.extend(blocks[pick])
        n += len(blocks[pick])
        if keys[pick] is not None:
            last[keys[pick]] = n
    return out


def spread(lst):
    """Reorder so items from the same group (memory / person / query) are far apart."""
    buckets = {}
    for t in lst:
        buckets.setdefault(t[2], []).append(t)
    out = []
    while buckets:
        for g in list(buckets):
            out.append(buckets[g].pop(0))
            if not buckets[g]:
                del buckets[g]
    return out


def interleave(lists):
    """Smooth weighted round-robin across sources, avoiding adjacent same-group items."""
    cur = {s: 0 for s in lists}
    weight = {s: len(v) for s, v in lists.items()}
    total = sum(weight.values())
    seq = []
    for _ in range(total):
        for s in cur:
            cur[s] += weight[s]
        pick = max((s for s in cur if lists[s]), key=lambda s: cur[s])
        cur[pick] -= total
        seq.append(lists[pick].pop(0))
    for i in range(1, len(seq)):
        if seq[i][2] == seq[i - 1][2]:
            for j in range(i + 1, len(seq)):
                if seq[j][2] != seq[i - 1][2]:
                    seq[i], seq[j] = seq[j], seq[i]
                    break
    return seq


# ---------------------------------------------------------------- temp image cache
class Cache:
    def __init__(self, cfg):
        self.dir = os.path.expanduser(cfg["cache_dir"])
        self.max_bytes = int(cfg["cache_max_mb"] * 1024 * 1024)
        self.max_age = cfg["cache_max_age_days"] * 86400
        os.makedirs(self.dir, exist_ok=True)
        self.lock = threading.Lock()

    def path(self, aid):
        return os.path.join(self.dir, re.sub(r"[^A-Za-z0-9-]", "", aid))

    def get(self, aid):
        p = self.path(aid)
        try:
            with open(p + ".type") as f:
                ctype = f.read()
            with open(p + ".img", "rb") as f:
                data = f.read()
            os.utime(p + ".img")
            return data, ctype
        except OSError:
            return None

    def put(self, aid, data, ctype):
        p = self.path(aid)
        for suffix, mode, payload in ((".img", "wb", data), (".type", "w", ctype)):
            tmp = p + suffix + ".tmp"
            with open(tmp, mode) as f:
                f.write(payload)
            os.replace(tmp, p + suffix)
        self.purge()

    def purge(self):
        with self.lock:
            now = time.time()
            files = []
            for p in glob.glob(os.path.join(self.dir, "*.img")):
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                if now - st.st_mtime > self.max_age:
                    self.drop(p)
                else:
                    files.append((st.st_mtime, st.st_size, p))
            files.sort()
            size = sum(f[1] for f in files)
            while files and size > self.max_bytes:
                _, s, p = files.pop(0)
                self.drop(p)
                size -= s
            for p in glob.glob(os.path.join(self.dir, "*.tmp")):
                try:
                    if now - os.stat(p).st_mtime > 600:
                        os.remove(p)
                except OSError:
                    pass

    @staticmethod
    def drop(img_path):
        for p in (img_path, img_path[:-4] + ".type"):
            try:
                os.remove(p)
            except OSError:
                pass


# ---------------------------------------------------------------- server
RULES_VERSION = 12   # bump when filtering/selection logic changes, so old saved playlists are rebuilt


def rules_fingerprint(cfg):
    keys = ("mix", "people", "nature_queries", "nature_exclude_people", "exclude_people", "exclude_albums", "exclude_queries",
            "exclude_query_sure", "exclude_query_depth", "exclude_session_minutes", "exclude_session_min_hits",
            "exclude_text_words", "exclude_text_confirm_words", "require_camera_metadata", "min_long_edge",
            "exclude_filename_patterns", "exclude_path_patterns", "playlist_size", "max_per_memory", "captions", "stories", "places", "burst_seconds", "event_cooldown", "hide_album", "scene_minutes")
    blob = json.dumps([RULES_VERSION] + [cfg.get(k) for k in keys], sort_keys=True, default=str)
    return hashlib.sha1(blob.encode()).hexdigest()[:12]


class State:
    def __init__(self, cfg):
        self.cfg = cfg
        self.client = Immich(cfg["server_url"], cfg["api_key"], cfg["insecure_tls"], email=cfg["email"], password=cfg["password"], headers=cfg["headers"])
        self.cache = Cache(cfg)
        self.playlist, self.built_at, self.building = None, 0, False
        self.last_error, self.started = "", time.time()
        self.lock = threading.Lock()
        self.pfile = os.path.join(self.cache.dir, "playlist.json")
        self.hfile = os.path.join(self.cache.dir, "shown.json")
        self.history, self.taken, self.item_t, self.hist_saved, self.dirty = {}, {}, {}, 0, False
        try:
            with open(self.hfile) as f:
                raw = json.load(f)
            if "shown" in raw and isinstance(raw["shown"], dict):
                self.history = {k: float(v) for k, v in raw["shown"].items()}
                self.taken = {k: float(v) for k, v in (raw.get("taken") or {}).items()}
            else:                                   # older format: just id -> when shown
                self.history = {k: float(v) for k, v in raw.items()}
        except (OSError, ValueError, AttributeError):
            pass
        geo = get_geo(cfg)
        log("place names:", "on (" + urllib.parse.urlparse(cfg["places"]["url"]).netloc + f", {len(geo.cache)} locations cached)" if geo.enabled else "off (set places.provider to \"nominatim\" to enable)")
        def names_ready():
            self.dirty = True
            if not self.building:
                threading.Thread(target=self.refresh, daemon=True).start()    # use the new names now, not at the next request
        geo.on_batch = names_ready
        geo.resume()    # new place names are ready: rebuild at the next request
        self.load_saved()

    def load_saved(self):
        """Start from the last playlist (kept in the temp cache) so a restart serves photos instantly."""
        try:
            age = time.time() - os.path.getmtime(self.pfile)
            if age < 7 * 86400:
                with open(self.pfile, "rb") as f:
                    data = f.read()
                saved = json.loads(data)
                if saved.get("rules") != rules_fingerprint(self.cfg):
                    log("saved playlist was built with different rules; rebuilding")
                elif saved.get("items"):
                    self.playlist, self.built_at = data, time.time() - age
                    self.item_t.update({it["id"]: it.get("t") for it in saved.get("items", [])})
                    log(f"loaded saved playlist ({int(age // 60)} min old)")
                    geo = get_geo(self.cfg)
                    if geo.enabled and os.path.exists(geo.path) and os.path.getmtime(geo.path) > os.path.getmtime(self.pfile):
                        self.dirty = True                      # place names were found after this playlist was built
                        log("place names are newer than the saved playlist; rebuilding it in the background")
        except (OSError, ValueError):
            pass

    def warm(self):
        if self.playlist is None or self.dirty or time.time() - self.built_at > self.cfg["refresh_minutes"] * 60:
            self.refresh()

    def refresh(self):
        with self.lock:
            if self.building:
                return
            self.building = True
        try:
            self.dirty = False
            cut = time.time() - 7 * 86400
            scenes = [(self.taken[i], v) for i, v in self.history.items() if i in self.taken and v > cut]
            pl = Builder(self.cfg, self.history, scenes).build()
            self.item_t.update({it["id"]: it.get("t") for it in pl["items"]})
            pl["rules"] = rules_fingerprint(self.cfg)
            if pl["items"]:
                self.last_error = ""
                self.playlist, self.built_at = json.dumps(pl).encode(), time.time()
                try:
                    with open(self.pfile + ".tmp", "wb") as f:
                        f.write(self.playlist)
                    os.replace(self.pfile + ".tmp", self.pfile)
                except OSError:
                    pass
            else:
                self.last_error = "the playlist came back empty (check the exclusion rules and that Immich has photos)"
                log("playlist came back empty; keeping previous one")
        except Exception as e:  # noqa: BLE001
            self.last_error = str(e)[:200]
            log("playlist build failed:", e)
        finally:
            self.building = False

    def record_shown(self, ids):
        if not getattr(self, "reported", 0):
            log("player is reporting the photos it shows (repeat avoidance is active)")
        self.reported = getattr(self, "reported", 0) + len(ids)
        now = time.time()
        for i in ids[:50]:
            if isinstance(i, str) and re.fullmatch(r"[A-Za-z0-9-]{8,64}", i):
                self.history[i] = now
                if self.item_t.get(i):
                    self.taken[i] = self.item_t[i]
        if now - self.hist_saved > 30:
            self.save_history()

    def save_history(self):
        self.hist_saved = time.time()
        cutoff = self.hist_saved - 60 * 86400
        keep = sorted(((v, k) for k, v in self.history.items() if v > cutoff), reverse=True)[:6000]
        self.history = {k: v for v, k in keep}
        self.taken = {k: v for k, v in self.taken.items() if k in self.history}
        try:
            with open(self.hfile + ".tmp", "w") as f:
                json.dump({"shown": self.history, "taken": self.taken}, f)
            os.replace(self.hfile + ".tmp", self.hfile)
        except OSError:
            pass

    def recently_shown(self):
        cutoff = time.time() - self.cfg["no_repeat_hours"] * 3600
        return [k for v, k in sorted((v, k) for k, v in self.history.items()) if v > cutoff]

    def get_playlist(self, replay=False):
        # A player that has shown everything asks again; hand it a fresh build if the current one is older than ~20 minutes.
        limit = min(self.cfg["refresh_minutes"], 20) if replay else self.cfg["refresh_minutes"]
        stale = time.time() - self.built_at > limit * 60 or self.dirty
        if self.playlist is None:
            self.refresh()  # first request blocks so the screensaver has something to show
        elif stale and not self.building:
            threading.Thread(target=self.refresh, daemon=True).start()
        return self.playlist


def write_status(state, path):
    """Small status file for the Decky plugin (it reads this instead of talking to the helper over HTTP)."""
    pl = None
    try:
        pl = json.loads(state.playlist) if state.playlist else None
    except ValueError:
        pass
    items = (pl or {}).get("items") or []
    geo = get_geo(state.cfg)
    st = {
        "pid": os.getpid(), "started": state.started, "now": time.time(),
        "server_url": state.cfg["server_url"], "port": state.cfg["port"],
        "playlist_items": len(items), "stories": len({i["story"] for i in items if i.get("story")}),
        "built_at": state.built_at, "building": state.building, "error": state.last_error,
        "places": {"enabled": geo.enabled, "cached": len(geo.cache), "pending": len(geo.queue)},
        "shown_recently": len(state.recently_shown()), "log": LOG_TAIL[-40:],
    }
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, path)


def watch(state, config_path, argv):
    """Reload on config edits (debounced), and obey the plugin's control files: rebuild / restart / forget."""
    cdir = os.path.join(state.cache.dir, "control")
    os.makedirs(cdir, exist_ok=True)
    spath = os.path.join(state.cache.dir, "status.json")
    def mt():
        try:
            return os.path.getmtime(config_path)
        except OSError:
            return 0
    base, changed_at, last_status = mt(), 0.0, 0.0
    def reexec(why):
        log(why + " - restarting")
        try:
            write_status(state, spath)
            state.save_history()
        except Exception:  # noqa: BLE001
            pass
        os.execv(sys.executable, [sys.executable] + argv)
    while True:
        time.sleep(1.5)
        try:
            now = mt()
            if now != base:
                base, changed_at = now, time.time()
            if changed_at and time.time() - changed_at > 3:     # wait until the edits stop
                try:
                    load_config(config_path)
                except (ValueError, OSError) as e:
                    log("config changed but isn't valid JSON yet:", e)
                    changed_at = 0
                else:
                    reexec("config changed")
            for name in sorted(os.listdir(cdir)):
                p = os.path.join(cdir, name)
                try:
                    os.remove(p)
                except OSError:
                    continue
                if name == "rebuild":
                    log("rebuild requested")
                    if not state.building:
                        threading.Thread(target=state.refresh, daemon=True).start()
                elif name == "restart":
                    reexec("restart requested")
                elif name == "forget":
                    log("forgetting recently shown photos")
                    state.history.clear(); state.taken.clear(); state.save_history()
                    if not state.building:
                        threading.Thread(target=state.refresh, daemon=True).start()
            if time.time() - last_status > 4:
                last_status = time.time()
                write_status(state, spath)
        except Exception as e:  # noqa: BLE001
            log("watcher:", e)


def make_handler(state):
    class H(BaseHTTPRequestHandler):
        server_version = "ImmichSaver/1"

        def log_message(self, *a):
            pass

        def cors(self):
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "*")

        def reply(self, code, body=b"", ctype="text/plain", cache=None):
            self.send_response(code)
            self.cors()
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache or "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_OPTIONS(self):
            self.reply(204)

        def do_POST(self):
            if urllib.parse.urlparse(self.path).path != "/shown":
                return self.reply(404, b"not found")
            try:
                n = min(int(self.headers.get("Content-Length") or 0), 20000)
                ids = json.loads(self.rfile.read(n) or b"[]")
                state.record_shown(ids if isinstance(ids, list) else [])
                self.reply(204)
            except (ValueError, OSError):
                self.reply(400, b"bad request")

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            try:
                if path == "/health":
                    return self.reply(200, b"ok")
                if path == "/playlist.json":
                    pl = state.get_playlist(replay="replay=1" in (self.path.partition("?")[2]))
                    if pl is None:
                        return self.reply(503, b'{"error":"playlist unavailable (is Immich reachable?)"}', "application/json")
                    data = json.loads(pl)
                    data["seen"] = state.recently_shown()
                    data["player"] = state.cfg["player"]      # always the current settings, not the ones the saved playlist was built with
                    return self.reply(200, json.dumps(data).encode(), "application/json")
                m = re.fullmatch(r"/img/([A-Za-z0-9-]{8,64})", path)
                if m:
                    aid = m.group(1)
                    hit = state.cache.get(aid)
                    if not hit:
                        data, ctype = state.client.request("GET", f"/assets/{aid}/thumbnail", query={"size": state.cfg["preview_size"]}, raw=True)
                        state.cache.put(aid, data, ctype)
                        hit = (data, ctype)
                    return self.reply(200, hit[0], hit[1], "max-age=3600")
                self.reply(404, b"not found")
            except (BrokenPipeError, ConnectionResetError):
                pass
            except ImmichError as e:
                log("upstream error:", e)
                self.reply(502, str(e).encode())

    return H


def load_config(path):
    cfg = deep_merge(DEFAULTS, {})
    if path and os.path.exists(path):
        with open(path) as f:
            cfg = deep_merge(DEFAULTS, json.load(f))
    cfg["_exclude_people"] = {n.strip().lower() for n in list(cfg["exclude_people"]) + list(cfg["people"]["exclude"]) if n.strip()}
    global CA_FILE
    CA_FILE = os.path.expanduser(cfg.get("ca_file") or "")
    cfg["_name_rx"] = [re.compile(p, re.I) for p in cfg["exclude_filename_patterns"]]
    cfg["_path_rx"] = [re.compile(p, re.I) for p in cfg["exclude_path_patterns"]]
    return cfg


def explain_exclusions(b):
    """Print, per exclude query, which results are skipped and why - to judge the cutoff on real data."""
    for q, (n, k, why, by_id) in b.exclusion_report.items():
        print(f"\n[{q}]  skipped {k} of the top {n}")
        shown = 0
        for rank, (aid, a) in enumerate(by_id.items()):
            tag = why.get(aid)
            if rank < 5 or tag and tag != "top" and shown < 6:
                shown += tag not in (None, "top")
                print(f"   #{rank + 1:<4} {'SKIP' if tag else 'keep'}  {(a.get('originalFileName') or aid)[:40]:<40} {tag or ''}")
        print("   (ranks of kept photos that sit between skipped ones are the ones to eyeball in Immich's search)")


def _check(cfg):
    c = Immich(cfg["server_url"], cfg["api_key"], cfg["insecure_tls"], email=cfg["email"], password=cfg["password"], headers=cfg["headers"])
    log("connected as", (c.request("GET", "/users/me") or {}).get("email", "?"))
    b = Builder(cfg)
    pl = b.build()
    explain_exclusions(b)
    print("\nPlaylist sample:")
    for it in pl["items"][:15]:
        print(f"  {it['source']:<10} {it['title']!s:<28} {it['sub']}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=os.path.expanduser("~/.config/immich-screensaver/config.json"))
    ap.add_argument("--ping", action="store_true", help="quick connection test (prints one JSON line), then exit")
    ap.add_argument("--check", action="store_true", help="test the connection and print what a playlist would contain, then exit")
    args = ap.parse_args()
    try:
        cfg = load_config(args.config)
    except ValueError as e:                # invalid JSON: say so plainly, and (when serving) wait for it to be fixed instead of crash-looping
        msg = f"{args.config} isn't valid JSON ({e}). Fix it - a missing or extra comma near that line is the usual cause."
        if args.ping:
            print(json.dumps({"ok": False, "error": msg}))
            sys.exit(1)
        if args.check:
            sys.exit(msg)
        log(msg)
        base = os.path.getmtime(args.config)
        while os.path.getmtime(args.config) == base:
            time.sleep(2)
        time.sleep(3)
        os.execv(sys.executable, [sys.executable] + sys.argv)
    complete = bool(cfg["server_url"] and (cfg["api_key"] or (cfg["email"] and cfg["password"])))
    if not complete and (args.ping or args.check):
        msg = f"Set server_url plus either api_key or email and password in {args.config} (or in the Decky plugin)"
        if args.ping:
            print(json.dumps({"ok": False, "error": "set a server address and login first"}))
            sys.exit(1)
        sys.exit(msg)
    if not complete:                       # serving, but nothing to serve from yet: wait for the settings to be filled in
        log(f"waiting for a server address and login (Decky plugin or {args.config})")
        def mt():
            try:
                return os.path.getmtime(args.config)
            except OSError:
                return 0
        base = mt()
        while True:
            time.sleep(2)
            if mt() != base:
                time.sleep(3)
                try:
                    if load_config(args.config)["server_url"]:
                        log("config changed - restarting")
                        os.execv(sys.executable, [sys.executable] + sys.argv)
                except (ValueError, OSError):
                    pass
                base = mt()
    if args.ping:
        try:
            c = Immich(cfg["server_url"], cfg["api_key"], cfg["insecure_tls"], email=cfg["email"], password=cfg["password"], headers=cfg["headers"])
            me = c.request("GET", "/users/me") or {}
            print(json.dumps({"ok": True, "user": me.get("email", "?"), "server": cfg["server_url"]}))
        except (ImmichError, OSError, ValueError) as e:
            print(json.dumps({"ok": False, "error": str(e)[:300]}))
            sys.exit(1)
        return
    if args.check:
        try:
            _check(cfg)
        except ImmichError as e:
            sys.exit(f"Immich: {e}")
        return
    if False:
        c = Immich(cfg["server_url"], cfg["api_key"], cfg["insecure_tls"], email=cfg["email"], password=cfg["password"], headers=cfg["headers"])
        log("connected as", (c.request("GET", "/users/me") or {}).get("email", "?"))
        pl = Builder(cfg).build()
        for it in pl["items"][:15]:
            print(f"  {it['source']:<10} {it['title']!s:<28} {it['sub']}")
        return
    state = State(cfg)
    state.cache.purge()
    def janitor():
        while True:
            time.sleep(3600)
            state.cache.purge()
    threading.Thread(target=janitor, daemon=True).start()
    threading.Thread(target=state.warm, daemon=True).start()  # warm up
    threading.Thread(target=watch, args=(state, args.config, sys.argv[:]), daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", cfg["port"]), make_handler(state))
    log(f"serving on http://127.0.0.1:{cfg['port']}  (Immich: {cfg['server_url']})")
    srv.serve_forever()


if __name__ == "__main__":
    main()
