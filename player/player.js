(() => {
  const BASE = (window.IMMICH_SAVER && window.IMMICH_SAVER.base) || "http://127.0.0.1:8123";
  const stage = document.getElementById("stage");
  const clockEl = document.getElementById("clock");
  const msgEl = document.getElementById("msg");
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const rand = (a, b) => a + Math.random() * (b - a);

  let S = { seconds_per_photo: 12, transition_seconds: 2.5, ken_burns: true, pair_portraits: true,
            show_captions: true, caption_seconds: 6, show_clock: false };

  // Status messages only appear after a short grace period, so a brief wait is just a black screen.
  let msgTimer = null, msgText = "";
  function message(text, delay = 3000) {
    if (!text) { clearTimeout(msgTimer); msgTimer = null; msgText = ""; msgEl.style.display = "none"; return; }
    if (text === msgText) return;
    clearTimeout(msgTimer);
    msgText = text;
    msgTimer = setTimeout(() => { msgEl.textContent = text; msgEl.style.display = "flex"; }, delay);
  }

  async function loadPlaylist() {
    for (;;) {
      try {
        const r = await fetch(BASE + "/playlist.json", { cache: "no-store" });
        if (r.ok) {
          const pl = await r.json();
          if (pl.items && pl.items.length) return pl;
        }
        message("Waiting for Immich…");
      } catch (e) {
        message("Immich photo helper isn't running.\nStart it with: systemctl --user start immich-screensaver");
      }
      await sleep(10000);
    }
  }

  // Load and decode an image over the network; resolves null on failure so the show keeps going.
  function loadImage(item) {
    return new Promise((resolve) => {
      const img = new Image();
      img.decoding = "async";
      img.onload = () => (img.decode ? img.decode().catch(() => {}) : Promise.resolve()).then(() => resolve({ item, img }));
      img.onerror = () => resolve(null);
      img.src = BASE + item.url;
    });
  }

  function makePanel(entry, mode) {
    const { item, img } = entry;
    const panel = document.createElement("div");
    panel.className = "panel" + (mode === "contain" ? " contain" : "");
    if (mode === "contain") {
      const bg = document.createElement("img");
      bg.className = "bg"; bg.src = img.src;
      panel.appendChild(bg);
    }
    const fg = document.createElement("img");
    fg.className = "fg"; fg.src = img.src;
    fg.style.objectPosition = mode === "contain" ? "50% 50%" : `${item.fx * 100}% ${item.fy * 100}%`;
    fg.style.transformOrigin = `${item.fx * 100}% ${item.fy * 100}%`;
    panel.appendChild(fg);
    return { panel, fg };
  }

  function buildSlide(group) {
    const vw = innerWidth / innerHeight;
    const slide = document.createElement("div");
    slide.className = "slide";
    const fgs = [];
    const labels = [];
    if (group.layout === "thennow") {
      // same place, two different years: halves, each labelled with its year (landscapes keep their frame over a blurred backdrop)
      group.forEach((e) => {
        const portrait = e.img.naturalHeight > e.img.naturalWidth * 1.15;
        const pn = makePanel(e, portrait ? "cover" : "contain");
        const yr = document.createElement("div");
        yr.className = "yr"; yr.textContent = e.item.year || "";
        pn.panel.appendChild(yr); labels.push(yr);
        slide.appendChild(pn.panel); fgs.push(pn.fg);
      });
    } else if (group.layout === "row3") {
      // three portraits side by side, equal widths
      group.forEach((e) => { const pn = makePanel(e, "cover"); slide.appendChild(pn.panel); fgs.push(pn.fg); });
    } else if (group.length === 3) {
      // portrait on one half; the other half split into two landscapes
      const p0 = makePanel(group[0], "cover");
      const col = document.createElement("div");
      col.className = "col";
      [group[1], group[2]].forEach((e) => { const p = makePanel(e, "cover"); col.appendChild(p.panel); fgs.push(p.fg); });
      slide.appendChild(p0.panel); slide.appendChild(col);
      fgs.unshift(p0.fg);
      if (Math.random() < 0.5) slide.style.flexDirection = "row-reverse";
    } else if (group.length === 2) {
      group.forEach((e, i) => {
        const p = makePanel(e, "cover");
        if (group.layout === "split23") p.panel.style.flex = i === 0 ? "2" : "1";  // first = wide 2/3, second = 1/3
        slide.appendChild(p.panel); fgs.push(p.fg);
      });
      if (group.layout === "split23" && Math.random() < 0.5) slide.style.flexDirection = "row-reverse";
    } else {
      const e = group[0];
      const aspect = e.img.naturalWidth / e.img.naturalHeight;
      const p = makePanel(e, aspect >= vw * 0.72 ? "cover" : "contain");
      slide.appendChild(p.panel); fgs.push(p.fg);
    }
    slide.dataset.flip = slide.style.flexDirection === "row-reverse" ? "mirrored" : "normal";
    slide.dataset.layout = group.layout === "row3" || group.layout === "thennow" ? group.layout : group.length === 3 ? "three" : group.layout || (group.length === 2 ? "even" : "single");
    slide.dataset.days = group.map((e) => e.item.day + "@" + e.item.place).join(" | ");
    const first = group[0].item;
    let cap = null;
    if (S.show_captions && (first.title || first.sub)) {
      cap = document.createElement("div");
      cap.className = "caption";
      cap.innerHTML = '<div class="t"></div><div class="s"></div>';
      cap.firstChild.textContent = first.title || "";
      cap.lastChild.textContent = first.sub || "";
      // drift position slightly each slide to spread OLED wear
      cap.style.paddingLeft = (4.5 + rand(0, 2.5)) + "vmin";
      slide.appendChild(cap);
    }
    return { slide, fgs, cap, labels };
  }

  function animate(s, ms) {
    const T = S.transition_seconds * 1000;
    s.slide.animate([{ opacity: 0 }, { opacity: 1 }], { duration: T, fill: "forwards", easing: "ease-in-out" });
    if (S.ken_burns) {
      const total = ms + 2 * T, zoomIn = Math.random() < 0.6;
      const a = zoomIn ? 1.0 : rand(1.07, 1.11), b = zoomIn ? rand(1.07, 1.11) : 1.0;
      const dx = rand(-1.2, 1.2), dy = rand(-1.0, 1.0);
      s.fgs.forEach((fg) => fg.animate(
        [{ transform: `scale(${a}) translate(${-dx}%, ${-dy}%)` }, { transform: `scale(${b}) translate(${dx}%, ${dy}%)` }],
        { duration: total, fill: "forwards", easing: "linear" }));
    }
    s.labels.forEach((l, i) => l.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 900, delay: T * 0.8 + i * 700, fill: "forwards" }));
    if (s.cap) {
      const hold = S.caption_seconds * 1000;
      s.cap.animate([{ opacity: 0 }, { opacity: 1, offset: 0.08 }, { opacity: 1, offset: 0.85 }, { opacity: 0 }],
        { duration: hold + 2000, delay: T * 0.6, fill: "forwards" });
    }
  }

  function updateClock() {
    if (!S.show_clock) return;
    const d = new Date();
    clockEl.textContent = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    clockEl.style.right = rand(3, 6) + "vmin";
    clockEl.style.top = rand(3, 6) + "vmin";
    clockEl.style.opacity = 0.9;
  }

  async function main() {
    const pl = await loadPlaylist();
    message("");
    S = Object.assign(S, pl.player || {});
    let items = pl.items;
    // Start somewhere different each time the screensaver activates.
    // Playback order. Photos of one story stay together as a block. When everything has been shown the helper is asked for
    // a (possibly fresher) playlist, and nothing already shown is repeated until the unseen photos run out.
    // Tell the helper what was shown so later sessions don't repeat it.
    const report = (ids) => fetch(BASE + "/shown", { method: "POST", body: JSON.stringify(ids), headers: { "Content-Type": "text/plain" }, keepalive: true }).catch(() => {});
    const shown = new Set(pl.seen || []);   // photos shown recently, even in earlier sessions
    const toBlocks = (list) => {
      const blocks = [];
      for (const it of list) {
        const last = blocks[blocks.length - 1];
        if (it.story && last && last[0].story === it.story) last.push(it); else blocks.push([it]);
      }
      return blocks;
    };
    function buildQueue(list) {
      const blocks = toBlocks(list);
      let fresh = blocks.filter((b) => !b.some((i) => shown.has(i.id)));
      if (fresh.length < Math.min(8, Math.ceil(blocks.length * 0.25))) {
        // Nearly everything has been seen: start over, but keep the most recent photos out of the first stretch.
        const recent = new Set([...shown].slice(-Math.min(30, Math.floor(list.length / 4))));
        shown.clear();
        fresh = blocks.filter((b) => !b.some((i) => recent.has(i.id)));
        if (!fresh.length) fresh = blocks;
      }
      const off = Math.floor(Math.random() * fresh.length);
      return fresh.slice(off).concat(fresh.slice(0, off)).flat();
    }
    let queue = buildQueue(items);
    async function pull() {
      if (!queue.length) {
        let next = null;
        try {
          const r = await fetch(BASE + "/playlist.json?replay=1", { cache: "no-store" });
          if (r.ok) { const j = await r.json(); if (j.items && j.items.length) { next = j.items; (j.seen || []).forEach((id) => shown.add(id)); } }
        } catch (e) { /* helper unavailable: reuse the playlist we have */ }
        queue = buildQueue(next || items);
        if (next) items = next;
      }
      return queue.shift();
    }

    // Two portraits may share a slide only if they plausibly belong together:
    // same day, or the same named place within a week.
    const dayNum = (d) => (d ? Date.parse(d + "T12:00:00Z") / 864e5 : NaN);
    function related(x, y) {
      const dx = dayNum(x.day), dy = dayNum(y.day);
      if (!isNaN(dx) && !isNaN(dy)) {
        if (dx === dy) return true;
        if (x.place && x.place === y.place && Math.abs(dx - dy) <= 7) return true;
      }
      return false;
    }

    const ratio = (e) => e.img.naturalWidth / e.img.naturalHeight;
    const isP = (r) => r < 0.85, isL = (r) => r > 1.15;
    async function pick(list, n, ok) {
      const got = [];
      for (const c of list) {
        if (got.length === n) break;
        const e = await loadImage(c);
        if (e && ok(ratio(e))) got.push(e);
      }
      return got;
    }
    const take = (es) => es.forEach((e) => queue.splice(queue.indexOf(e.item), 1));
    const withLayout = (arr, layout) => { arr.layout = layout; return arr; };

    // Groups only ever combine photos that plausibly belong together (see related()).
    //   [a]            single, full screen
    //   [p, l, l]      three-up: portrait one half, two landscapes stacked on the other
    //   [l, p] split23 landscape takes 2/3, portrait 1/3
    //   [p, p]         two portraits, 50/50 or 2/3 + 1/3
    //   [p, p, p]      row3: three portraits side by side
    async function nextGroup() {
      for (let tries = 0; tries < 12; tries++) {
        const a = await loadImage(await pull());
        if (!a) continue;
        const r = ratio(a);
        const st = a.item.story;
        if (st && st[0] === "t" && a.item.story_i === 0 && queue.length && queue[0].story === st && innerWidth / innerHeight >= 1.2) {
          const b = await loadImage(queue[0]);          // "Then and Now": the two photos of the story share one slide
          if (b) { queue.shift(); return withLayout([a, b], "thennow"); }
        }
        if (!S.pair_portraits || innerWidth / innerHeight < 1.2) return [a];
        // Photos in a story stay in the order they were taken: only the next few photos of the same story may share a slide.
        // Everything else may only pair with related photos that are not part of a story.
        let kin;
        if (a.item.story) {
          kin = [];
          for (const c of queue.slice(0, 3)) { if (c.story !== a.item.story) break; kin.push(c); }
        } else {
          kin = queue.filter((c) => !c.story && related(a.item, c));
        }
        const lands = kin.filter((c) => !c.portrait);
        const ports = kin.filter((c) => c.portrait);
        if (isP(r)) {
          if (ports.length >= 2 && Math.random() < 0.35) {
            const got = await pick(ports, 2, isP);
            if (got.length === 2) { take(got); return withLayout([a, got[0], got[1]], "row3"); }
          }
          if (lands.length >= 2 && (!ports.length || Math.random() < 0.7)) {
            const got = await pick(lands, 2, isL);
            if (got.length === 2) { take(got); return [a, got[0], got[1]]; }
          }
          if (lands.length && (!ports.length || Math.random() < 0.5)) {
            const got = await pick(lands, 1, isL);
            if (got.length) { take(got); return withLayout([got[0], a], "split23"); }
          }
          const got = await pick(ports, 1, isP);
          if (got.length) {
            take(got);
            return Math.random() < 0.5 ? withLayout([a, got[0]], "split23") : [a, got[0]];
          }
        } else if (isL(r) && ports.length && Math.random() < 0.4) {
          const got = await pick(ports, 1, isP);
          if (got.length) { take(got); return withLayout([a, got[0]], "split23"); }
        }
        return [a];
      }
      return null;
    }

    let nextP = nextGroup();
    let current = null;
    for (;;) {
      const group = await nextP;
      if (!group) { message("Couldn't load photos from Immich.", 0); await sleep(15000); nextP = nextGroup(); continue; }
      message("");
      const ms = S.seconds_per_photo * 1000;
      group.forEach((e) => shown.add(e.item.id));
      report(group.map((e) => e.item.id));
      const s = buildSlide(group);
      stage.appendChild(s.slide);
      animate(s, ms);
      updateClock();
      nextP = nextGroup(); // preload the next photo(s) while this one is on screen
      const old = current;
      current = s;
      if (old) setTimeout(() => old.slide.remove(), S.transition_seconds * 1000 + 200);
      await sleep(ms);
    }
  }

  main();
})();
