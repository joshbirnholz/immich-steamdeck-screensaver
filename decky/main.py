"""Decky Loader backend for the Immich photo screensaver.

It never talks to Immich itself. It edits ~/.config/immich-screensaver/config.json (the helper notices the change
and reloads on its own), drops small "control" files the helper obeys (rebuild / restart / forget), and reads the
helper's status.json. Secrets (API key, password, header values) are written but never sent back to the UI.
"""
import asyncio
import hashlib
import io
import json
import os
import ssl
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

try:
    import decky
except ImportError:                                       # running outside Decky (tests)
    class decky:                                          # noqa: N801
        import logging
        logger = logging.getLogger("immich-screensaver")
        DECKY_USER_HOME = os.path.expanduser("~")

HOME = decky.DECKY_USER_HOME
CONF = os.path.join(HOME, ".config/immich-screensaver/config.json")
HELPER = os.path.join(HOME, ".local/share/immich-screensaver/immich_proxy.py")
DEFAULT_CACHE = "~/.cache/immich-screensaver"
SERVICE = "immich-screensaver.service"
BIN_DIR = os.path.dirname(HELPER)
VERSION_FILE = os.path.join(BIN_DIR, "VERSION")
PREV_DIR = os.path.join(BIN_DIR, "previous")
SAVER_NAME = "immich-photos"
DEFAULT_REPO = "joshbirnholz/immich-steamdeck-screensaver"
ASSET = "immich-screensaver.zip"
API = os.environ.get("IMMICH_SAVER_API", "https://api.github.com")      # overridden only by tests
PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
UPDATER_UNIT = os.path.join(os.environ.get("IMMICH_UNIT_DIR", "/etc/systemd/system"), "immich-plugin-update.path")   # installed by install.sh (root)
GH_HOSTS = {"github.com", "api.github.com", "codeload.github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"}
MAX_ZIP = 25 * 1024 * 1024
# The only files an update may write. Anything else in the zip is ignored.
PAYLOAD = {"immich_proxy.py": "helper", "VERSION": "helper", "player/index.html": "saver", "player/style.css": "saver", "player/player.js": "saver"}

# (path, kind, low, high): the only keys the UI may change, with their limits.
SCALARS = {
    "server_url": ("url",),
    "hide_album": ("str",),
    "playlist_size": ("int", 50, 1000),
    "refresh_minutes": ("int", 15, 1440),
    "player.seconds_per_photo": ("num", 4, 120),
    "player.transition_seconds": ("num", 0.5, 8),
    "player.ken_burns": ("bool",),
    "player.pair_portraits": ("bool",),
    "player.show_captions": ("bool",),
    "player.show_clock": ("bool",),
    "mix.memories": ("num", 0, 1),
    "mix.people": ("num", 0, 1),
    "mix.nature": ("num", 0, 1),
    "mix.favorites": ("num", 0, 1),
    "people.only_named": ("bool",),
    "stories.enabled": ("bool",),
    "stories.share": ("num", 0, 0.8),
    "stories.over_the_years.enabled": ("bool",),
    "stories.then_and_now.enabled": ("bool",),
    "captions.mode": ("choice", ("smart", "always", "never")),
    "places.provider": ("choice", ("off", "nominatim")),
    "update.auto": ("bool",),
    "update.auto_plugin": ("bool",),
    "update.repo": ("repo",),
}
# What the helper uses when a key is absent from config.json (mirrors DEFAULTS in immich_proxy.py), so the UI always has a value to show.
FALLBACK = {
    "hide_album": "Screensaver Hide", "playlist_size": 300, "refresh_minutes": 120,
    "player.seconds_per_photo": 12, "player.transition_seconds": 2.5, "player.ken_burns": True, "player.pair_portraits": True,
    "player.show_captions": True, "player.show_clock": False,
    "mix.memories": 0.30, "mix.people": 0.35, "mix.nature": 0.25, "mix.favorites": 0.10, "people.only_named": True,
    "stories.enabled": True, "stories.share": 0.35, "stories.over_the_years.enabled": True, "stories.then_and_now.enabled": True,
    "captions.mode": "smart", "places.provider": "off", "server_url": "",
    "update.auto": False, "update.auto_plugin": False, "update.repo": DEFAULT_REPO,
}
LISTS = ("exclude_people", "exclude_albums", "exclude_queries", "captions.home_places")
SECRETS = ("api_key", "email", "password")


def _get(d, path, default=None):
    for k in path.split("."):
        if not isinstance(d, dict) or k not in d:
            return default
        d = d[k]
    return d


def _set(d, path, value):
    parts = path.split(".")
    for k in parts[:-1]:
        if not isinstance(d.get(k), dict):
            d[k] = {}
        d = d[k]
    d[parts[-1]] = value


def _clean(spec, v):
    kind = spec[0]
    if kind == "bool":
        return bool(v)
    if kind in ("int", "num"):
        n = float(v)
        n = max(spec[1], min(spec[2], n))
        return int(round(n)) if kind == "int" or n == int(n) else round(n, 3)
    if kind == "choice":
        if v not in spec[1]:
            raise ValueError(f"must be one of {spec[1]}")
        return v
    s = str(v).strip()
    if kind == "repo":
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", s):
            raise ValueError("the repository must look like owner/name")
        return s
    if kind == "url":
        if s and not s.lower().startswith(("http://", "https://")):
            raise ValueError("the server address must start with http:// or https://")
        return s.rstrip("/")
    return s


def _read():
    try:
        with open(CONF) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def _write(cfg):
    os.makedirs(os.path.dirname(CONF), exist_ok=True)
    tmp = CONF + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)      # holds a password: owner-only
    with os.fdopen(fd, "w") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, CONF)


def _query_text(q):
    return q.get("query", "") if isinstance(q, dict) else str(q)


def _view(cfg):
    """What the UI may see: values for ordinary settings, only 'is it set' for secrets."""
    out = {p: _get(cfg, p, FALLBACK.get(p)) for p in SCALARS}
    out["exclude_people"] = [str(x) for x in cfg.get("exclude_people", [])]
    out["exclude_albums"] = [str(x) for x in cfg.get("exclude_albums", [])]
    out["exclude_queries"] = [_query_text(q) for q in cfg.get("exclude_queries", [])]
    out["captions.home_places"] = [str(x) for x in _get(cfg, "captions.home_places", [])]
    out["has_api_key"] = bool(cfg.get("api_key"))
    out["has_password"] = bool(cfg.get("password"))
    out["email"] = cfg.get("email", "")
    out["header_names"] = sorted((cfg.get("headers") or {}).keys())
    out["auth_mode"] = "login" if (not cfg.get("api_key") and (cfg.get("email") or cfg.get("password"))) else "key"
    return out


def _cache_dir(cfg):
    d = cfg.get("cache_dir") or DEFAULT_CACHE
    return os.path.join(HOME, d[2:]) if d.startswith("~/") else d


def _systemctl(*args):
    env = dict(os.environ, XDG_RUNTIME_DIR=f"/run/user/{os.getuid()}")
    return subprocess.run(["systemctl", "--user", *args], env=env, capture_output=True, text=True, timeout=20)


# ---------------------------------------------------------------- updates (GitHub releases)

def _ver(v):
    m = re.findall(r"\d+", str(v or ""))
    return tuple(int(x) for x in m[:4]) if m else ()


def _installed_version():
    try:
        with open(VERSION_FILE) as f:
            return f.read().strip()
    except OSError:
        return ""


def _plugin_version():
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "package.json")) as f:
            return json.load(f).get("version", "")
    except (OSError, ValueError):
        return ""


def _saver_dir():
    roots = (os.path.join(HOME, ".steam/root"), os.path.join(HOME, ".local/share/Steam"))
    for root in roots:
        d = os.path.join(root, "config/uioverrides/screensavers", SAVER_NAME)
        if os.path.isdir(d):
            return d
    for root in roots:                                        # not installed yet: use the Steam folder that exists
        if os.path.isdir(os.path.join(root, "config")):
            return os.path.join(root, "config/uioverrides/screensavers", SAVER_NAME)
    return os.path.join(roots[0], "config/uioverrides/screensavers", SAVER_NAME)


CA_BUNDLES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/ca-certificates/extracted/tls-ca-bundle.pem",
              "/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/cert.pem")


def _ssl_context():
    """Decky runs plugins on its own bundled Python, whose OpenSSL often can't find SteamOS's certificate store. Verification stays on:
    we point it at the system's CA bundle explicitly."""
    ctx = ssl.create_default_context()
    if ctx.cert_store_stats().get("x509_ca", 0) == 0 or not _tls_default_ok():
        for p in CA_BUNDLES:
            if os.path.isfile(p):
                ctx = ssl.create_default_context(cafile=p)
                break
    return ctx


def _tls_default_ok():
    return bool(ssl.get_default_verify_paths().cafile and os.path.isfile(ssl.get_default_verify_paths().cafile)) or \
        bool(os.environ.get("SSL_CERT_FILE") and os.path.isfile(os.environ["SSL_CERT_FILE"]))


def _http(url, limit=2 * 1024 * 1024, accept="application/vnd.github+json"):
    host = urllib.parse.urlparse(url).hostname or ""
    if host not in GH_HOSTS and host != urllib.parse.urlparse(API).hostname:
        raise ValueError(f"refusing to download from {host}")
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "immich-screensaver-decky"})
    with urllib.request.urlopen(req, timeout=30, context=_ssl_context()) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("download is larger than expected")
    return data


def _update_file(cfg):
    return os.path.join(_cache_dir(cfg), "update.json")


def _check(cfg):
    """Ask GitHub for the latest release. Returns the info dict that is also cached for the UI."""
    repo = _get(cfg, "update.repo", DEFAULT_REPO)
    info = {"checked": time.time(), "repo": repo, "latest": "", "error": ""}
    try:
        rel = json.loads(_http(f"{API}/repos/{repo}/releases/latest"))
        assets = {a["name"]: a["browser_download_url"] for a in rel.get("assets", [])}
        info.update(latest=str(rel.get("tag_name", "")).lstrip("v"), notes=(rel.get("body") or "")[:600],
                    zip_url=assets.get(ASSET, ""), sums_url=assets.get("SHA256SUMS", ""))
        if not info["zip_url"] or not info["sums_url"]:
            info["error"] = f"the latest release has no {ASSET} / SHA256SUMS files"
    except urllib.error.HTTPError as e:
        info["error"] = "no releases published yet" if e.code == 404 else f"GitHub answered {e.code}"
    except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
        info["error"] = f"couldn't reach GitHub ({str(e)[:80]})"
    try:
        os.makedirs(os.path.dirname(_update_file(cfg)), exist_ok=True)
        with open(_update_file(cfg), "w") as f:
            json.dump(info, f)
    except OSError:
        pass
    return info


def _plugin_request_file(cfg):
    return os.path.join(_cache_dir(cfg), "plugin-update", "request")


def _plugin_result():
    try:
        with open(os.path.join(PLUGIN_DIR, "last_update.txt")) as f:
            when, _, msg = f.read().strip().partition(" ")
        return {"when": float(when), "message": msg}
    except (OSError, ValueError):
        return {}


def _update_view(cfg, info=None):
    if info is None:
        try:
            with open(_update_file(cfg)) as f:
                info = json.load(f)
        except (OSError, ValueError):
            info = {}
    cur, latest, plug = _installed_version(), info.get("latest", ""), _plugin_version()
    return {
        "installed": cur, "plugin": plug, "latest": latest, "checked": info.get("checked", 0), "error": info.get("error", ""),
        "available": bool(latest and not info.get("error") and _ver(latest) > _ver(cur)),
        "plugin_stale": bool(latest and plug and _ver(latest) > _ver(plug)),
        "notes": info.get("notes", ""), "can_rollback": os.path.isdir(PREV_DIR),
        "plugin_updater": os.path.exists(UPDATER_UNIT), "plugin_result": _plugin_result(),
    }


def _download_zip(info, wanted):
    """Download the release zip, check it against SHA256SUMS and return {path inside the project: bytes} for the wanted paths."""
    blob = _http(info["zip_url"], MAX_ZIP, "application/octet-stream")
    sums = _http(info["sums_url"], 64 * 1024, "application/octet-stream").decode("utf-8", "replace")
    digest = hashlib.sha256(blob).hexdigest()
    ok = any(ln.split()[0].lower() == digest and ln.split()[-1].lstrip("*") == ASSET for ln in sums.splitlines() if len(ln.split()) >= 2)
    if not ok:
        raise ValueError("the download doesn't match the release's SHA256SUMS - not installing it")
    zf = zipfile.ZipFile(io.BytesIO(blob))
    files = {}
    for name in zf.namelist():
        parts = name.split("/", 1)
        rel = parts[1] if len(parts) == 2 else ""
        if rel in wanted and not name.endswith("/") and ".." not in name:
            files[rel] = zf.read(name)
    missing = [p for p in wanted if p not in files]
    if missing:
        raise ValueError(f"the release is missing {', '.join(missing)}")
    compile(files["immich_proxy.py"], "immich_proxy.py", "exec")        # refuse an update that isn't even valid Python
    return files


def _apply(cfg):
    info = _check(cfg)
    if info["error"]:
        raise ValueError(info["error"])
    if not _ver(info["latest"]) > _ver(_installed_version()):
        return {"ok": True, "message": "already up to date"}
    files = _download_zip(info, list(PAYLOAD))
    saver = _saver_dir()
    # keep what is installed now so a bad update can be undone
    shutil.rmtree(PREV_DIR, ignore_errors=True)
    for rel, where in PAYLOAD.items():
        src = os.path.join(BIN_DIR if where == "helper" else saver, os.path.basename(rel))
        if os.path.exists(src):
            os.makedirs(PREV_DIR, exist_ok=True)
            shutil.copy2(src, os.path.join(PREV_DIR, ("saver_" if where == "saver" else "helper_") + os.path.basename(rel)))
    _install_files(files, saver)
    return {"ok": True, "message": f"updated to {info['latest']}"}


UNIT_PATH = os.path.join(HOME, ".config/systemd/user", SERVICE)


def _unit_text():
    return f"""[Unit]
Description=Immich photo screensaver helper

[Service]
ExecStart=/usr/bin/python3 {HELPER} --config {CONF}
Restart=always
RestartSec=10
Nice=10

[Install]
WantedBy=default.target
"""


def _is_installed():
    return os.path.exists(HELPER) and os.path.isdir(_saver_dir()) and os.path.exists(UNIT_PATH)


def _user_systemctl(*args):
    uid = os.getuid()
    try:
        import pwd
        uid = pwd.getpwnam(getattr(decky, "DECKY_USER", "") or "deck").pw_uid
    except (ImportError, KeyError):
        pass
    env = dict(os.environ, XDG_RUNTIME_DIR=f"/run/user/{uid}", DBUS_SESSION_BUS_ADDRESS=f"unix:path=/run/user/{uid}/bus")
    return subprocess.run(["systemctl", "--user", *args], env=env, capture_output=True, text=True, timeout=30)


def _enable_unit():
    """What `systemctl --user enable` does, without needing a user bus: link the unit into default.target.wants so it starts at login."""
    wants = os.path.join(HOME, ".config/systemd/user/default.target.wants")
    os.makedirs(wants, exist_ok=True)
    link = os.path.join(wants, SERVICE)
    if os.path.lexists(link):
        os.remove(link)
    os.symlink(UNIT_PATH, link)


def _helper_running():
    try:
        if _user_systemctl("is-active", SERVICE).stdout.strip() == "active":
            return True
    except (OSError, subprocess.SubprocessError):
        pass
    try:                                                      # no usable user bus from here: look for the process itself
        return subprocess.run(["pgrep", "-f", "immich_proxy.py"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _spawn_helper():
    """Last resort when systemd can't be reached: run the helper directly (until the next reboot, when systemd or Decky starts it again)."""
    py = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else "python3"
    env = {k: v for k, v in os.environ.items() if k not in ("LD_LIBRARY_PATH", "PYTHONPATH", "PYTHONHOME")}
    log = open(os.path.join(HOME, ".cache", "immich-screensaver-helper.log"), "ab") if os.path.isdir(os.path.join(HOME, ".cache")) else subprocess.DEVNULL
    subprocess.Popen([py, HELPER, "--config", CONF], stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True, env=env)


def _start_helper():
    """Start the helper by the best route available. Returns (ok, note)."""
    note = ""
    try:
        _user_systemctl("daemon-reload")
        r = _user_systemctl("start", SERVICE)
        if r.returncode == 0:
            return True, ""
        note = (r.stderr.strip() or "systemctl failed")[:160]
    except (OSError, subprocess.SubprocessError) as e:
        note = str(e)[:160]
    try:
        _spawn_helper()
        return True, f"started directly because systemd said: {note}"
    except OSError as e:
        return False, f"{note}; {e}"


def _install_fresh():
    """First-time install from the latest release: screensaver page, helper, starter config, and the background service."""
    if not (os.path.isdir(os.path.join(HOME, ".steam/root/config")) or os.path.isdir(os.path.join(HOME, ".local/share/Steam/config"))):
        raise ValueError("couldn't find Steam's config folder - has Steam been run on this account?")
    cfg = _read()
    info = _check(cfg)
    if info["error"]:
        raise ValueError(info["error"])
    files = _download_zip(info, list(PAYLOAD) + ["config.example.json"])
    saver = _saver_dir()
    example = files.pop("config.example.json")
    _install_files(files, saver)
    if not os.path.exists(CONF):                              # never overwrite a config that is already there
        starter = json.loads(example)
        for k in ("api_key", "email", "password"):
            starter[k] = ""
        starter["server_url"] = ""
        _write(starter)
    port = _read().get("port", 8123)
    with open(os.path.join(saver, "config.js"), "w") as f:
        f.write(f'window.IMMICH_SAVER = {{ base: "http://127.0.0.1:{port}" }};\n')
    os.makedirs(os.path.dirname(UNIT_PATH), exist_ok=True)
    with open(UNIT_PATH, "w") as f:
        f.write(_unit_text())
    _enable_unit()                                            # autostart at login, even if systemctl can't be reached from here
    try:
        _user_systemctl("enable", SERVICE)                    # harmless duplicate when the bus works
    except (OSError, subprocess.SubprocessError):
        pass
    _, note = _start_helper()
    return {"ok": True, "version": info["latest"], "service_note": note,
            "message": f"installed {info['latest']}" + (f" (couldn't start the helper: {note})" if note else "")}


def _install_files(files, saver):
    os.makedirs(saver, exist_ok=True)
    os.makedirs(BIN_DIR, exist_ok=True)
    for rel, data in files.items():
        dest = os.path.join(BIN_DIR if PAYLOAD[rel] == "helper" else saver, os.path.basename(rel))
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dest))
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o755 if rel == "immich_proxy.py" else 0o644)
        os.replace(tmp, dest)


def _rollback():
    if not os.path.isdir(PREV_DIR):
        raise ValueError("there's no previous version to go back to")
    saver, files = _saver_dir(), {}
    for rel, where in PAYLOAD.items():
        p = os.path.join(PREV_DIR, ("saver_" if where == "saver" else "helper_") + os.path.basename(rel))
        if os.path.exists(p):
            with open(p, "rb") as f:
                files[rel] = f.read()
    _install_files(files, saver)
    shutil.rmtree(PREV_DIR, ignore_errors=True)
    return {"ok": True, "message": "went back to the previous version"}


def _poke_helper(cfg, action="restart"):
    d = os.path.join(_cache_dir(cfg), "control")
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, action), "w").close()


def _do_apply():
    cfg = _read()
    try:
        r = _apply(cfg)
        if "updated" in r["message"]:
            _poke_helper(cfg)
    except (ValueError, OSError, zipfile.BadZipFile, SyntaxError, urllib.error.URLError) as e:
        decky.logger.error(f"update failed: {e}")
        return {"ok": False, "message": str(e)[:200], "update": _update_view(cfg)}
    return dict(r, update=_update_view(cfg))


def _do_request_plugin_update():
    """Ask the root-owned updater (installed by install.sh) to install the latest plugin release. Decky restarts when it's done."""
    cfg = _read()
    if not os.path.exists(UPDATER_UNIT):
        return {"ok": False, "message": "silent plugin updates aren't set up - run install.sh --decky --self-update"}
    try:
        p = _plugin_request_file(cfg)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(str(time.time()))
    except OSError as e:
        return {"ok": False, "message": str(e)[:200]}
    return {"ok": True, "message": "updating the plugin - Decky restarts in a few seconds"}


_tasks = []


async def _auto_update_loop():
    await asyncio.sleep(90)                      # let Game Mode settle after boot
    while True:
        try:
            cfg = await asyncio.to_thread(_read)
            last = (await asyncio.to_thread(_update_view, cfg)).get("checked", 0)
            if time.time() - last > 20 * 3600:
                info = await asyncio.to_thread(_check, cfg)
                if _get(cfg, "update.auto", False) and not info.get("error"):
                    r = await asyncio.to_thread(_do_apply)
                    decky.logger.info(f"auto-update: {r.get('message')}")
                v = await asyncio.to_thread(_update_view, cfg, info)
                if _get(cfg, "update.auto_plugin", False) and v["plugin_stale"] and v["plugin_updater"] and not info.get("error"):
                    req = _plugin_request_file(cfg)
                    if not os.path.exists(req) or time.time() - os.path.getmtime(req) > 20 * 3600:
                        decky.logger.info("auto-update: asking the root updater to install the new plugin")
                        await asyncio.to_thread(_do_request_plugin_update)
        except Exception as e:  # noqa: BLE001
            decky.logger.error(f"auto-update loop: {e}")
        await asyncio.sleep(3600)


async def _ensure_helper():
    """Decky starts with Game Mode, so this is a second route to a running helper after every boot."""
    await asyncio.sleep(25)
    try:
        if await asyncio.to_thread(lambda: _is_installed() and not _helper_running()):
            ok, note = await asyncio.to_thread(_start_helper)
            decky.logger.info(f"helper wasn't running at startup; started: {ok} {note}")
    except Exception as e:  # noqa: BLE001
        decky.logger.error(f"ensure helper: {e}")



class Plugin:
    async def get_settings(self):
        try:
            cfg = await asyncio.to_thread(_read)
            return {"exists": os.path.exists(CONF), "settings": _view(cfg)}
        except (ValueError, OSError, TypeError, AttributeError) as e:
            decky.logger.error(f"get_settings: {e}")
            return {"exists": os.path.exists(CONF), "settings": None, "error": f"couldn't read {CONF}: {str(e)[:150]}"}

    async def save_settings(self, patch: dict):
        """patch: {path: value, ...} for SCALARS/LISTS, plus api_key/email/password, headers_set/headers_remove, auth_mode."""
        def run():
            cfg = _read()
            for path, v in (patch or {}).items():
                if path in SCALARS:
                    _set(cfg, path, _clean(SCALARS[path], v))
                elif path in ("exclude_people", "exclude_albums", "captions.home_places"):
                    items = []
                    for x in v:
                        x = str(x).strip()
                        if x and x not in items:
                            items.append(x)
                    _set(cfg, path, items)
                elif path == "exclude_queries":
                    old = {_query_text(q): q for q in cfg.get("exclude_queries", [])}     # keep {"query":…, "sessions":false} objects
                    cfg["exclude_queries"] = [old.get(t, t) for t in dict.fromkeys(str(x).strip() for x in v) if t]
                elif path in SECRETS:
                    cfg[path] = str(v).strip() if path != "password" else str(v)
                elif path == "auth_mode":
                    if v == "login":
                        cfg["api_key"] = ""
                elif path == "headers_set":
                    hd = dict(cfg.get("headers") or {})
                    for name, val in (v or {}).items():
                        name = str(name).strip()
                        if not name or any(c in name for c in " :\r\n"):
                            raise ValueError("header names can't contain spaces or colons")
                        hd[name] = str(val).replace("\r", "").replace("\n", "")
                    cfg["headers"] = hd
                elif path == "headers_remove":
                    cfg["headers"] = {k: x for k, x in (cfg.get("headers") or {}).items() if k not in set(v or [])}
                else:
                    raise ValueError(f"unknown setting {path!r}")
            _write(cfg)
            return {"ok": True, "settings": _view(cfg)}
        try:
            return await asyncio.to_thread(run)
        except (ValueError, TypeError, OSError) as e:
            decky.logger.error(f"save_settings: {e}")
            return {"ok": False, "error": str(e)}

    async def get_status(self):
        def run():
            cfg = _read()
            info = {"configured": bool(cfg.get("server_url") and (cfg.get("api_key") or (cfg.get("email") and cfg.get("password")))),
                    "installed": os.path.exists(HELPER), "needs_install": not _is_installed(), "running": False}
            p = os.path.join(_cache_dir(cfg), "status.json")
            try:
                age = time.time() - os.path.getmtime(p)
                with open(p) as f:
                    st = json.load(f)
                info.update(st, running=age < 20, age=age)
            except (OSError, ValueError):
                pass
            return info
        return await asyncio.to_thread(run)

    async def test_connection(self):
        def run():
            if not os.path.exists(HELPER):
                return {"ok": False, "error": "the helper isn't installed (run install.sh)"}
            try:
                py = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else "python3"
                env = {k: v for k, v in os.environ.items() if k not in ("LD_LIBRARY_PATH", "PYTHONPATH", "PYTHONHOME")}   # Decky runs from its own bundle
                r = subprocess.run([py, HELPER, "--config", CONF, "--ping"], capture_output=True, text=True, timeout=30, env=env)
            except subprocess.TimeoutExpired:
                return {"ok": False, "error": "timed out - is the server reachable from here?"}
            line = (r.stdout.strip().splitlines() or [""])[-1]
            try:
                return json.loads(line)
            except ValueError:
                return {"ok": False, "error": (r.stderr.strip().splitlines() or ["no answer from the helper"])[-1][:300]}
        return await asyncio.to_thread(run)

    async def control(self, action: str):
        """rebuild = new playlist now, restart = restart the helper, forget = clear the recently-shown history."""
        if action not in ("rebuild", "restart", "forget"):
            return {"ok": False, "error": "unknown action"}
        def run():
            cfg = _read()
            d = os.path.join(_cache_dir(cfg), "control")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, action), "w"):
                pass
            return {"ok": True}
        return await asyncio.to_thread(run)

    async def start_helper(self):
        """For when the helper isn't running at all."""
        def run():
            if os.path.exists(UNIT_PATH):
                try:
                    _enable_unit()
                except OSError:
                    pass
            ok, note = _start_helper()
            return {"ok": ok, "error": note}
        return await asyncio.to_thread(run)


    async def get_update(self):
        cfg = await asyncio.to_thread(_read)
        return await asyncio.to_thread(_update_view, cfg)

    async def check_update(self):
        def run():
            cfg = _read()
            return _update_view(cfg, _check(cfg))
        return await asyncio.to_thread(run)

    async def apply_update(self):
        return await asyncio.to_thread(_do_apply)

    async def update_plugin(self):
        return await asyncio.to_thread(_do_request_plugin_update)

    async def install_screensaver(self):
        def run():
            try:
                return _install_fresh()
            except (ValueError, OSError, zipfile.BadZipFile, SyntaxError, urllib.error.URLError) as e:
                decky.logger.error(f"install failed: {e}")
                return {"ok": False, "message": str(e)[:200]}
        return await asyncio.to_thread(run)

    async def rollback_update(self):
        def run():
            cfg = _read()
            try:
                r = _rollback()
                _poke_helper(cfg)
            except (ValueError, OSError) as e:
                return {"ok": False, "message": str(e)}
            return dict(r, update=_update_view(cfg))
        return await asyncio.to_thread(run)

    async def _main(self):
        decky.logger.info("Immich Screensaver plugin loaded")
        try:
            loop = asyncio.get_event_loop()
            _tasks.extend([loop.create_task(_ensure_helper()), loop.create_task(_auto_update_loop())])
        except Exception as e:  # noqa: BLE001
            decky.logger.error(f"background tasks didn't start: {e}")      # never let this stop the panel from working

    async def _unload(self):
        for t in _tasks:
            t.cancel()
        decky.logger.info("Immich Screensaver plugin unloaded")
