#!/usr/bin/env python3
"""Minimal fake Immich server for testing. Includes junk assets that must be filtered out."""
import io, json, random, re, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from PIL import Image, ImageDraw

random.seed(7)
KEY = "test-key"
ASSETS = {}


def mk(i, kind, **kw):
    aid = f"{i:08d}-0000-0000-0000-000000000000"
    a = {"id": aid, "type": "IMAGE", "originalFileName": f"IMG_{i}.jpg", "originalPath": f"/upload/{i}.jpg",
         "originalMimeType": "image/jpeg", "isFavorite": False, "isArchived": False, "isTrashed": False,
         "visibility": "timeline", "localDateTime": f"20{random.randint(15, 25)}-12-{random.randint(14, 18)}T10:{random.randint(10,59)}:00.000Z",
         "exifInfo": {"make": "Apple", "model": "iPhone 14", "exifImageWidth": 4032, "exifImageHeight": 3024,
                      "city": "Orlando", "state": "Florida", "latitude": round(28.5 + (i % 5) * 0.01, 3), "longitude": round(-81.4 + (i % 7) * 0.01, 3), "fNumber": 1.8, "iso": 50},
         "people": [], "_kind": kind}
    a["exifInfo"]["dateTimeOriginal"] = a["localDateTime"]
    city = random.choices([("Orlando", "Florida", "United States"), ("Seattle", "Washington", "United States"),
                           ("Lisbon", "Lisboa", "Portugal"), ("Banff", "Alberta", "Canada")], [85, 5, 5, 5])[0]
    a["exifInfo"].update(city=city[0], state=city[1], country=city[2])
    for k, v in kw.items():
        if k == "exif":
            a["exifInfo"].update(v)
        else:
            a[k] = v
    ASSETS[aid] = a
    return a


def face(x, y, name=None):
    return {"id": "p1", "name": name or "", "faces": [{"imageWidth": 1000, "imageHeight": 750, "boundingBoxX1": x - 60,
            "boundingBoxX2": x + 60, "boundingBoxY1": y - 60, "boundingBoxY2": y + 60}]}


good_people, good_nature, good_mem, junk = [], [], [], []
n = 1
for _ in range(40):
    portrait = random.random() < 0.3
    ex = {"exifImageWidth": 3024, "exifImageHeight": 4032} if portrait else {}
    d = random.choice(["2023-06-10", "2023-06-10", "2021-03-02", "2019-08-15", "2022-01-09"])
    good_people.append(mk(n, "people", people=[face(random.randint(300, 700), random.randint(200, 450), "Ada")], exif=ex,
                          localDateTime=d + f"T11:{n % 50 + 10}:00.000Z")); good_people[-1]["exifInfo"]["dateTimeOriginal"] = d + f"T11:{n % 50 + 10}:00.000Z"; n += 1
for _ in range(40):
    good_nature.append(mk(n, "nature")); n += 1
for _ in range(25):
    good_mem.append(mk(n, "mem", people=[face(500, 300)] if random.random() < .5 else [])); n += 1
fav = [mk(n + i, "fav", isFavorite=True) for i in range(8)]; n += 8
junk += [mk(n, "junk", originalFileName="Screenshot_20240101-101010.png", originalMimeType="image/png"),
         mk(n + 1, "junk", originalMimeType="image/png", exif={"make": None, "model": None, "latitude": None}),
         mk(n + 2, "junk", type="VIDEO"),
         mk(n + 3, "junk", exif={"exifImageWidth": 640, "exifImageHeight": 480}),
         mk(n + 4, "junk", exif={"make": None, "model": None, "latitude": None, "fNumber": None, "iso": None, "exifImageWidth": 1170, "exifImageHeight": 2532}),
         mk(n + 5, "junk", isArchived=True),
         mk(n + 6, "junk", originalPath="/mnt/phone/Screenshots/a.jpg"),
         mk(n + 7, "junk", originalFileName="IMG-20230101-WA0003.jpg")]
n += 8
cards = [mk(n + i, "card") for i in range(10)]; n += 10          # photographed cards (found by CLIP query)
album_only = [mk(n + i, "albumonly") for i in range(3)]; n += 3    # normal-looking photos in an excluded album
good_people += cards[:5]
good_mem += cards[5:]

# --- ranked smart-search results for the exclusion tests ---------------------------------------------
import datetime as _dt
def mkt(kind, iso):
    return mk(n_counter[0], kind, localDateTime=iso, exif={"dateTimeOriginal": iso})
n_counter = [5000]
def mkt(kind, iso):
    n_counter[0] += 1
    return mk(n_counter[0], kind, localDateTime=iso, exif={"dateTimeOriginal": iso})
def session(kind, day, count, start_hour=14):
    t0 = _dt.datetime.fromisoformat(f"{day}T{start_hour:02d}:00:00")
    return [mkt(kind, (t0 + _dt.timedelta(minutes=i)).isoformat() + ".000Z") for i in range(count)]
def lone(kind, count, seed):
    r = random.Random(seed)
    return [mkt(kind, f"20{r.randint(15,25)}-{r.randint(1,12):02d}-{r.randint(1,28):02d}T{r.randint(8,22):02d}:{r.randint(0,59):02d}:00.000Z") for _ in range(count)]
cardA, cardB = session("card", "2022-03-05", 20), session("card", "2023-07-19", 25)
card_lone = lone("card", 3, 1)
fp1, fp2 = lone("fp", 15, 2), lone("fp", 140, 3)
signs = [mk(n_counter[0] + 100 + i, "sign") for i in range(3)]   # text-heavy but unrelated to any query
CARD_RANK = cardA + fp1 + cardB + card_lone + fp2          # real cards come in two sessions, false positives are scattered
docs = session("doc", "2021-11-02", 6, 9)
DOC_RANK = docs + lone("fp", 194, 4)                       # only 6 real documents, then everything else
good_people += card_lone + docs[:3] + fp1[:6] + signs          # singles / false positives that live in the normal pools
# burst stacks: pairs of near-identical shots (only the first is the primary)
_ppl = [a for a in good_people if a["_kind"] not in ("card", "doc", "sign")]
for _k in range(0, min(len(_ppl) - 1, 24), 2):
    for _a in (_ppl[_k], _ppl[_k + 1]):
        _a["stack"] = {"id": f"stk{_k:03d}", "primaryAssetId": _ppl[_k]["id"], "assetCount": 2}
ALL = list(ASSETS.values())


def img_bytes(a):
    import math
    rnd = random.Random(a["id"])
    portrait = a["exifInfo"].get("exifImageHeight", 0) > a["exifInfo"].get("exifImageWidth", 1)
    w, h = (900, 1200) if portrait else (1440, 960)
    pal = rnd.choice([((250, 170, 90), (90, 60, 120)), ((140, 190, 240), (230, 240, 250)), ((255, 120, 90), (60, 40, 90)), ((120, 200, 190), (240, 230, 200))])
    im = Image.new("RGB", (w, h)); d = ImageDraw.Draw(im)
    for y in range(h):
        t = y / (h * .7); t = min(t, 1)
        d.line([(0, y), (w, y)], fill=tuple(int(pal[0][i] * (1 - t) + pal[1][i] * t) for i in range(3)))
    sx, sy = int(w * rnd.uniform(.3, .7)), int(h * rnd.uniform(.3, .45))
    d.ellipse([sx - 70, sy - 70, sx + 70, sy + 70], fill=(255, 245, 210))
    for layer in range(3):
        base = h * (.55 + layer * .13); col = tuple(int(c * (0.55 - layer * .12)) for c in pal[1])
        pts = [(0, h)]
        ph = rnd.uniform(0, 6)
        for x in range(0, w + 20, 20):
            pts.append((x, base - 90 * math.sin(x / (160 + layer * 70) + ph) - 40 * math.sin(x / 55 + ph * 2)))
        pts.append((w, h)); d.polygon(pts, fill=col)
    if a["_kind"] in ("people", "mem") and a["people"]:
        fx = int(w * a["people"][0]["faces"][0]["boundingBoxX1"] / 1000) + 60 if False else int(w * .5)
        d.ellipse([fx - 55, int(h * .52) - 140, fx + 55, int(h * .52) - 30], fill=(235, 200, 175))
        d.rounded_rectangle([fx - 75, int(h * .52) - 25, fx + 75, int(h * .52) + 170], 40, fill=(40, 70, 120))
    buf = io.BytesIO(); im.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def pub(a):
    return {k: v for k, v in a.items() if not k.startswith("_")}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def send(self, obj, code=200, raw=None, ctype="application/json"):
        body = raw if raw is not None else json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def auth(self):
        if self.headers.get("x-api-key") != KEY and self.headers.get("Authorization") != "Bearer tok-123":
            self.send({"message": "unauthorized"}, 401); return False
        return True

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def gate_ok(self):
        import os
        want = os.environ.get("REQUIRE_GATE")
        if want and self.headers.get("X-Proxy-Token") != want:
            self.send({"message": "gate"}, 403); return False
        return True

    def do_GET(self):
        if not self.gate_ok(): return
        if self.path == "/debug/kinds":
            return self.send({a["id"]: (a["_kind"], [p["name"] for p in a["people"]]) for a in ALL})
        if self.path.startswith("/nominatim/reverse"):      # stand-in for OpenStreetMap's reverse geocoder
            q = dict(x.split("=") for x in self.path.split("?")[1].split("&"))
            k = int(round((float(q["lon"]) + 81.4) * 100)) % 7
            return self.send({0: {"name": "McCormick Place", "category": "tourism", "type": "attraction"},
                              1: {"name": "Main Street", "category": "highway", "type": "residential"},
                              2: {"name": "Lakeside Hospital", "category": "amenity", "type": "hospital"},
                              3: {"name": "Old Town Park", "category": "leisure", "type": "park"},
                              4: {"name": "Smith House", "category": "building", "type": "house"}}.get(k, {}))
        if not self.auth(): return
        p = self.path.split("?")[0]
        if p == "/api/users/me": return self.send({"email": "test@example.com"})
        if p == "/api/memories":
            mem = good_mem[:12] + good_mem[12:] + [good_mem[0]]
            return self.send([{"id": "m1", "type": "on_this_day", "data": {"year": 2021},
                               "assets": [pub(a) for a in good_mem[:12]] + [pub(a) for a in junk[:3]]},
                              {"id": "m2", "type": "on_this_day", "data": {"year": 2019}, "assets": [pub(a) for a in good_mem[12:]]}])
        if p == "/api/people":
            return self.send({"people": [{"id": "p1", "name": "Ada", "isHidden": False, "isFavorite": True},
                                         {"id": "p2", "name": "", "isHidden": False}], "total": 2})
        if p == "/api/albums": return self.send([{"id": "alb1", "albumName": "MTG Stuff"}, {"id": "alb2", "albumName": "Family"}, {"id": "alb3", "albumName": "Screensaver Hide"}])
        if p == "/api/albums/alb3": return self.send({"id": "alb3", "assets": [pub(a) for a in good_nature[:5]]})
        if p == "/api/albums/alb1": return self.send({"id": "alb1", "assets": [pub(a) for a in album_only]})
        m = re.fullmatch(r"/api/assets/([^/]+)/ocr", p)
        if m and m.group(1) in ASSETS:
            k = ASSETS[m.group(1)]["_kind"]
            words = {"card": 10, "doc": 12, "sign": 10}.get(k, random.Random(m.group(1)).randint(0, 3))
            return self.send([{"id": "o1", "assetId": m.group(1), "text": " ".join(["word"] * words), "textScore": 0.9,
                               "x1": 0, "y1": 0, "x2": 1, "y2": 0, "x3": 1, "y3": 1, "x4": 0, "y4": 1}] if words else [])
        m = re.fullmatch(r"/api/assets/([^/]+)/thumbnail", p)
        if m and m.group(1) in ASSETS:
            return self.send(None, raw=img_bytes(ASSETS[m.group(1)]), ctype="image/jpeg")
        m = re.fullmatch(r"/api/assets/([^/]+)", p)
        if m and m.group(1) in ASSETS: return self.send(pub(ASSETS[m.group(1)]))
        self.send({"message": "nope"}, 404)

    def do_POST(self):
        if not self.gate_ok(): return
        b = self.body(); p = self.path
        if p == "/api/auth/login":
            if b.get("email") == "me@x.com" and b.get("password") == "pw":
                return self.send({"accessToken": "tok-123"})
            return self.send({"message": "bad"}, 401)
        if not self.auth(): return
        if p == "/api/search/random":
            pool = fav + junk[:2] if b.get("isFavorite") else good_people + junk[4:6]
            random.shuffle(pool)
            return self.send([pub(a) for a in pool[: b.get("size", 20)]])
        q = b.get("query", "").lower()
        if p == "/api/search/smart" and ("card" in q or "document" in q):
            lst = CARD_RANK if "card" in q else DOC_RANK
            size, page = b.get("size", 20), b.get("page", 1)
            return self.send({"assets": {"items": [pub(a) for a in lst[(page - 1) * size: page * size]], "nextPage": None}})
        if p == "/api/search/smart":
            pool = good_nature + junk[3:7] + good_people[:5] + album_only
            random.shuffle(pool)
            return self.send({"assets": {"items": [pub(a) for a in pool[: b.get("size", 20)]], "nextPage": None}})
        if p == "/api/search/metadata":
            return self.send({"assets": {"items": [], "nextPage": None}})
        self.send({"message": "nope"}, 404)


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 2283), H).serve_forever()
