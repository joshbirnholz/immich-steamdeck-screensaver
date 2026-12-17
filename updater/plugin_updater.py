#!/usr/bin/env python3
"""Root-owned, single-purpose updater for the Immich Screensaver Decky plugin.

Started by systemd (immich-plugin-update.path) whenever the plugin panel writes its request file. It does NOT read anything
the panel gives it: it asks GitHub for the latest release of the repository baked into the unit, checks the zip against the
release's SHA256SUMS, and replaces only the four plugin files. Then it restarts Decky so the new panel loads.
"""
import argparse, hashlib, io, json, os, re, subprocess, sys, tempfile, time, urllib.parse, urllib.request, zipfile

ASSET = "Immich-Screensaver-decky.zip"
ALLOWED = {"main.py", "plugin.json", "package.json", "dist/index.js"}      # paths inside "Immich Screensaver/"
HOSTS = {"api.github.com", "github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com", "codeload.github.com"}


def ver(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v))[:4])


def get(url, api, limit, accept="application/octet-stream"):
    host = urllib.parse.urlparse(url).hostname
    if host not in HOSTS and host != urllib.parse.urlparse(api).hostname:
        raise ValueError(f"refusing to download from {host}")
    req = urllib.request.Request(url, headers={"User-Agent": "immich-screensaver-plugin-updater", "Accept": accept})
    with urllib.request.urlopen(req, timeout=40) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("download too large")
    return data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--plugin-dir", required=True)
    ap.add_argument("--api", default="https://api.github.com")
    ap.add_argument("--no-restart", action="store_true")
    a = ap.parse_args()
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", a.repo):
        sys.exit("bad repo")
    result = os.path.join(a.plugin_dir, "last_update.txt")

    def note(msg):
        print(msg, flush=True)
        try:
            with open(result, "w") as f:
                f.write(f"{int(time.time())} {msg}\n")
        except OSError:
            pass

    try:
        with open(os.path.join(a.plugin_dir, "package.json")) as f:
            cur = json.load(f).get("version", "0")
        rel = json.loads(get(f"{a.api}/repos/{a.repo}/releases/latest", a.api, 1 << 20, "application/vnd.github+json"))
        latest = str(rel["tag_name"]).lstrip("v")
        if not ver(latest) > ver(cur):
            note(f"plugin already up to date ({cur})")
            return
        assets = {x["name"]: x["browser_download_url"] for x in rel.get("assets", [])}
        blob = get(assets[ASSET], a.api, 10 << 20)
        sums = get(assets["SHA256SUMS"], a.api, 64 << 10).decode("utf-8", "replace")
        digest = hashlib.sha256(blob).hexdigest()
        if not any(l.split()[0].lower() == digest and l.split()[-1].lstrip("*") == ASSET for l in sums.splitlines() if len(l.split()) >= 2):
            raise ValueError("checksum mismatch")
        zf = zipfile.ZipFile(io.BytesIO(blob))
        files = {}
        for n in zf.namelist():
            top, _, rest = n.partition("/")
            if top == "Immich Screensaver" and rest in ALLOWED:
                files[rest] = zf.read(n)
        if set(files) != ALLOWED:
            raise ValueError("release is missing plugin files")
        if json.loads(files["package.json"]).get("version") != latest:
            raise ValueError("plugin version inside the zip doesn't match the release")
        compile(files["main.py"], "main.py", "exec")
        for rest, data in files.items():                      # package.json last: its version is what the panel checks
            if rest != "package.json":
                dest = os.path.join(a.plugin_dir, rest)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dest)); os.write(fd, data); os.close(fd)
                os.chmod(tmp, 0o644); os.replace(tmp, dest)
        fd, tmp = tempfile.mkstemp(dir=a.plugin_dir); os.write(fd, files["package.json"]); os.close(fd)
        os.chmod(tmp, 0o644); os.replace(tmp, os.path.join(a.plugin_dir, "package.json"))
        note(f"plugin updated {cur} -> {latest}")
        if not a.no_restart:
            subprocess.run(["systemctl", "restart", "plugin_loader"], check=False)
    except Exception as e:  # noqa: BLE001
        note(f"plugin update failed: {str(e)[:200]}")
        sys.exit(1)


if __name__ == "__main__":
    main()
