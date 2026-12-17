const manifest = {"name":"Immich Screensaver"};
const API_VERSION = 3;
const internalAPIConnection = window.__DECKY_SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED_deckyLoaderAPIInit;
if (!internalAPIConnection) {
    throw new Error('[@decky/api]: Failed to connect to the loader as as the loader API was not initialized. This is likely a bug in Decky Loader.');
}
let api;
try {
    api = internalAPIConnection.connect(API_VERSION, manifest.name);
}
catch {
    api = internalAPIConnection.connect(1, manifest.name);
    console.warn(`[@decky/api] Requested API version ${API_VERSION} but the running loader only supports version 1. Some features may not work.`);
}
if (api._version != API_VERSION) {
    console.warn(`[@decky/api] Requested API version ${API_VERSION} but the running loader only supports version ${api._version}. Some features may not work.`);
}
const callable = api.callable;
const toaster = api.toaster;
const definePlugin = (fn) => {
    return (...args) => {
        return fn(...args);
    };
};

const getSettings = callable("get_settings");
const saveSettings = callable("save_settings");
const getStatus = callable("get_status");
const testConnection = callable("test_connection");
const control = callable("control");
const startHelper = callable("start_helper");
const installScreensaver = callable("install_screensaver");
const updatePlugin = callable("update_plugin");
const getUpdate = callable("get_update");
const checkUpdate = callable("check_update");
const applyUpdate = callable("apply_update");
const rollbackUpdate = callable("rollback_update");
const toast = (body) => toaster.toast({ title: "Immich Screensaver", body });
const ago = (t) => {
    if (!t)
        return "not yet";
    const m = Math.round((Date.now() / 1000 - t) / 60);
    return m < 1 ? "just now" : m < 90 ? `${m} min ago` : `${Math.round(m / 60)} h ago`;
};
/* ---------- building blocks ---------- */
// A section that can be folded away; the panel is long and a controller has to scroll through all of it.
const Section = ({ title, open = false, children }) => {
    const [isOpen, setOpen] = SP_REACT.useState(open);
    return (window.SP_REACT.createElement(DFL.PanelSection, null,
        window.SP_REACT.createElement(DFL.PanelSectionRow, null,
            window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", onClick: () => setOpen(!isOpen) },
                window.SP_REACT.createElement("b", null,
                    isOpen ? "▾" : "▸",
                    " ",
                    title))),
        isOpen && children));
};
// Text input that saves when the keyboard closes (or shortly after typing stops), not on every key.
const Text = ({ label, value, onCommit, password, placeholder, description, clearAfter }) => {
    const [v, setV] = SP_REACT.useState(value);
    const timer = SP_REACT.useRef();
    SP_REACT.useEffect(() => setV(value), [value]);
    const commit = (x) => {
        window.clearTimeout(timer.current);
        if (x !== value) {
            onCommit(x);
            if (clearAfter)
                setV("");
        }
    };
    return (window.SP_REACT.createElement(DFL.PanelSectionRow, null,
        window.SP_REACT.createElement(DFL.TextField, { label: label, description: description, value: v, bIsPassword: password, placeholder: placeholder, onChange: (e) => { setV(e.target.value); window.clearTimeout(timer.current); const x = e.target.value; timer.current = window.setTimeout(() => commit(x), 1800); }, onBlur: () => commit(v) })));
};
const Toggle = (p) => (window.SP_REACT.createElement(DFL.PanelSectionRow, null,
    window.SP_REACT.createElement(DFL.ToggleField, { label: p.label, description: p.description, checked: !!p.checked, onChange: p.onChange })));
const Slider = (p) => (window.SP_REACT.createElement(DFL.PanelSectionRow, null,
    window.SP_REACT.createElement(DFL.SliderField, { label: p.label, value: p.value, min: p.min, max: p.max, step: p.step, showValue: true, valueSuffix: p.suffix, onChange: p.onChange })));
// An editable list of strings: select an entry to remove it, type below to add one.
const ListEditor = ({ title, hint, items, onChange }) => {
    const [draft, setDraft] = SP_REACT.useState("");
    return (window.SP_REACT.createElement(window.SP_REACT.Fragment, null,
        window.SP_REACT.createElement(DFL.PanelSectionRow, null,
            window.SP_REACT.createElement("div", { style: { fontSize: 12, opacity: 0.7 } }, title)),
        items.length === 0 && window.SP_REACT.createElement(DFL.PanelSectionRow, null,
            window.SP_REACT.createElement("div", { style: { fontSize: 12, opacity: 0.5 } }, "none")),
        items.map((it, i) => (window.SP_REACT.createElement(DFL.PanelSectionRow, { key: it + i },
            window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", onClick: () => onChange(items.filter((_, j) => j !== i)), description: "Select to remove" }, it)))),
        window.SP_REACT.createElement(DFL.PanelSectionRow, null,
            window.SP_REACT.createElement(DFL.TextField, { label: "Add", placeholder: hint, value: draft, onChange: (e) => setDraft(e.target.value) })),
        window.SP_REACT.createElement(DFL.PanelSectionRow, null,
            window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", disabled: !draft.trim(), onClick: () => { onChange([...items, draft.trim()]); setDraft(""); } }, "Add to list"))));
};
/* ---------- the panel ---------- */
const Panel = () => {
    const [s, setS] = SP_REACT.useState(null);
    const [exists, setExists] = SP_REACT.useState(true);
    const [st, setSt] = SP_REACT.useState(null);
    const [busy, setBusy] = SP_REACT.useState("");
    const [up, setUp] = SP_REACT.useState(null);
    const [loadError, setLoadError] = SP_REACT.useState("");
    const [attempt, setAttempt] = SP_REACT.useState(0);
    const [newHeader, setNewHeader] = SP_REACT.useState({ name: "", value: "" });
    const pending = SP_REACT.useRef({});
    const timer = SP_REACT.useRef();
    const refreshStatus = SP_REACT.useCallback(() => { getStatus().then(setSt).catch(() => { }); }, []);
    SP_REACT.useEffect(() => {
        setLoadError("");
        let alive = true;
        const slow = window.setTimeout(() => { if (alive)
            setLoadError("The plugin's background part didn't answer. It may have failed to start."); }, 8000);
        getSettings().then((r) => {
            if (!alive)
                return;
            window.clearTimeout(slow);
            if (r.settings) {
                setS(r.settings);
                setExists(r.exists);
                setLoadError("");
            }
            else
                setLoadError(r.error || "Couldn't read the settings.");
        }).catch((e) => { if (alive) {
            window.clearTimeout(slow);
            setLoadError(`The plugin's background part isn't responding (${String(e).slice(0, 120)}).`);
        } });
        refreshStatus();
        getUpdate().then(setUp).catch(() => { });
        const id = window.setInterval(refreshStatus, 3000);
        return () => { alive = false; window.clearTimeout(slow); window.clearInterval(id); };
    }, [refreshStatus, attempt]);
    // Changes are shown at once and sent together a moment later (a slider drag is many changes).
    const flush = SP_REACT.useCallback(async () => {
        const patch = pending.current;
        pending.current = {};
        if (!Object.keys(patch).length)
            return;
        const r = await saveSettings(patch);
        if (!r.ok) {
            toast(r.error || "Couldn't save");
            getSettings().then((g) => setS(g.settings));
        }
        else if (r.settings)
            setS(r.settings);
    }, []);
    const set = SP_REACT.useCallback((patch, now = false) => {
        setS((prev) => ({ ...(prev || {}), ...patch }));
        pending.current = { ...pending.current, ...patch };
        window.clearTimeout(timer.current);
        timer.current = window.setTimeout(flush, now ? 0 : 900);
    }, [flush]);
    SP_REACT.useEffect(() => () => { window.clearTimeout(timer.current); flush(); }, [flush]);
    const run = async (name, fn) => { setBusy(name); try {
        await fn();
    }
    finally {
        setBusy("");
    } };
    if (!s) {
        return (window.SP_REACT.createElement(DFL.PanelSection, null,
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement("div", { style: { fontSize: 13 } }, loadError || "Loading…")),
            loadError && (window.SP_REACT.createElement(window.SP_REACT.Fragment, null,
                window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                    window.SP_REACT.createElement("div", { style: { fontSize: 11, opacity: 0.7 } }, "Details are in Decky's log for this plugin: ~/homebrew/logs/Immich Screensaver/")),
                window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                    window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", onClick: () => setAttempt(attempt + 1) }, "Try again"))))));
    }
    const mixTotal = ["memories", "people", "nature", "favorites"].reduce((a, k) => a + (s[`mix.${k}`] || 0), 0) || 1;
    const stateLine = !st ? "…" : st.needs_install ? "The screensaver isn't installed on this Deck yet"
        : !st.configured ? "Needs a server address and login"
            : !st.running ? "Helper isn't running"
                : st.error ? `Problem: ${st.error}`
                    : st.building && !st.playlist_items ? "Building the first playlist…"
                        : `Running · ${st.playlist_items} photos, ${st.stories} stories · built ${ago(st.built_at)}`;
    return (window.SP_REACT.createElement(window.SP_REACT.Fragment, null,
        window.SP_REACT.createElement(DFL.PanelSection, { title: "Status" },
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement("div", { style: { fontSize: 13 } }, stateLine)),
            st?.running && st.places?.enabled && (window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement("div", { style: { fontSize: 12, opacity: 0.7 } },
                    "Place names: ",
                    st.places.cached,
                    " looked up",
                    st.places.pending ? `, ${st.places.pending} to go` : "",
                    st.building ? " · rebuilding playlist…" : ""))),
            st?.needs_install && (window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", disabled: busy === "install", description: "Downloads the latest release from GitHub and sets it up", onClick: () => run("install", async () => {
                        const r = await installScreensaver();
                        toast(r.ok ? `Installed ${r.version}. Enter your Immich address and login below, then pick "immich-photos" under Settings > Customization > Screensaver.` : `Install failed: ${r.message}`);
                        refreshStatus();
                        getUpdate().then(setUp).catch(() => { });
                        getSettings().then((g) => { setS(g.settings); setExists(g.exists); }).catch(() => { });
                    }) }, busy === "install" ? "Installing…" : "Install screensaver"))),
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", disabled: busy === "test" || !!st?.needs_install, onClick: () => run("test", async () => {
                        const r = await testConnection();
                        toast(r.ok ? `Connected to Immich as ${r.user}` : `Can't connect: ${r.error}`);
                    }) }, busy === "test" ? "Testing…" : "Test connection")),
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", disabled: !st?.running || !!st?.needs_install, onClick: async () => { await control("rebuild"); toast("Building a fresh playlist"); } }, "Rebuild playlist now")),
            up?.available && (window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement("div", { style: { fontSize: 13, color: "#8fd18f" } },
                    "Update available: ",
                    up.latest,
                    " (you have ",
                    up.installed || "?",
                    ")"))),
            st && st.installed && !st.needs_install && !st.running && (window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", onClick: async () => { const r = await startHelper(); toast(r.ok ? "Helper started" : `Couldn't start it: ${r.error || "unknown"}`); setTimeout(refreshStatus, 2500); } }, "Start helper")))),
        window.SP_REACT.createElement(Section, { title: "Connection", open: !exists || (st ? !st.configured : false) },
            window.SP_REACT.createElement(Text, { label: "Immich address", placeholder: "https://photos.example.com", value: s.server_url || "", onCommit: (v) => set({ server_url: v }, true) }),
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.DropdownItem, { label: "Sign in with", selectedOption: s.auth_mode, rgOptions: [{ data: "key", label: "API key" }, { data: "login", label: "Email and password" }], onChange: (o) => set({ auth_mode: o.data }, true) })),
            s.auth_mode === "key" ? (window.SP_REACT.createElement(Text, { label: "API key", password: true, clearAfter: true, value: "", placeholder: s.has_api_key ? "saved - type to replace" : "paste key", onCommit: (v) => v && set({ api_key: v }, true) })) : (window.SP_REACT.createElement(window.SP_REACT.Fragment, null,
                window.SP_REACT.createElement(Text, { label: "Email", value: s.email || "", onCommit: (v) => set({ email: v }, true) }),
                window.SP_REACT.createElement(Text, { label: "Password", password: true, clearAfter: true, value: "", placeholder: s.has_password ? "saved - type to replace" : "password", onCommit: (v) => v && set({ password: v }, true) }))),
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement("div", { style: { fontSize: 12, opacity: 0.7 } }, "Request headers (for a reverse proxy or gate)")),
            s.header_names.map((n) => (window.SP_REACT.createElement(DFL.PanelSectionRow, { key: n },
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", description: "Value is hidden. Select to remove.", onClick: async () => { const r = await saveSettings({ headers_remove: [n] }); if (r.settings)
                        setS(r.settings); } }, n)))),
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.TextField, { label: "Header name", placeholder: "X-Proxy-Token", value: newHeader.name, onChange: (e) => setNewHeader({ ...newHeader, name: e.target.value }) })),
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.TextField, { label: "Header value", bIsPassword: true, value: newHeader.value, onChange: (e) => setNewHeader({ ...newHeader, value: e.target.value }) })),
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", disabled: !newHeader.name.trim(), onClick: async () => {
                        const r = await saveSettings({ headers_set: { [newHeader.name.trim()]: newHeader.value } });
                        if (r.ok && r.settings) {
                            setS(r.settings);
                            setNewHeader({ name: "", value: "" });
                        }
                        else
                            toast(r.error || "Couldn't save the header");
                    } }, "Save header"))),
        window.SP_REACT.createElement(Section, { title: "Slideshow" },
            window.SP_REACT.createElement(Slider, { label: "Seconds per photo", value: s["player.seconds_per_photo"], min: 5, max: 60, step: 1, suffix: " s", onChange: (v) => set({ "player.seconds_per_photo": v }) }),
            window.SP_REACT.createElement(Slider, { label: "Crossfade", value: s["player.transition_seconds"], min: 0.5, max: 6, step: 0.5, suffix: " s", onChange: (v) => set({ "player.transition_seconds": v }) }),
            window.SP_REACT.createElement(Toggle, { label: "Slow zoom (Ken Burns)", checked: s["player.ken_burns"], onChange: (v) => set({ "player.ken_burns": v }, true) }),
            window.SP_REACT.createElement(Toggle, { label: "Show photos side by side", description: "Portraits together, and the 2- and 3-up layouts", checked: s["player.pair_portraits"], onChange: (v) => set({ "player.pair_portraits": v }, true) }),
            window.SP_REACT.createElement(Toggle, { label: "Show clock", checked: s["player.show_clock"], onChange: (v) => set({ "player.show_clock": v }, true) })),
        window.SP_REACT.createElement(Section, { title: "Captions & places" },
            window.SP_REACT.createElement(Toggle, { label: "Show captions", checked: s["player.show_captions"], onChange: (v) => set({ "player.show_captions": v }, true) }),
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.DropdownItem, { label: "When to caption", selectedOption: s["captions.mode"], rgOptions: [{ data: "smart", label: "When it's interesting" }, { data: "always", label: "Every photo" }, { data: "never", label: "Never" }], onChange: (o) => set({ "captions.mode": o.data }, true) })),
            window.SP_REACT.createElement(Toggle, { label: "Look up venue names", description: "Sends photo GPS positions (about 100 m precision) to OpenStreetMap to name places. Results are cached.", checked: s["places.provider"] === "nominatim", onChange: (v) => set({ "places.provider": v ? "nominatim" : "off" }, true) }),
            window.SP_REACT.createElement(ListEditor, { title: "Home places (never captioned)", hint: "Orlando, Florida", items: s["captions.home_places"], onChange: (v) => set({ "captions.home_places": v }, true) })),
        window.SP_REACT.createElement(Section, { title: "Photo mix" },
            window.SP_REACT.createElement(Slider, { label: "Playlist size", value: s.playlist_size, min: 100, max: 600, step: 50, onChange: (v) => set({ playlist_size: v }) }),
            ["memories", "people", "nature", "favorites"].map((k) => (window.SP_REACT.createElement(Slider, { key: k, label: `${k[0].toUpperCase()}${k.slice(1)} (${Math.round(((s[`mix.${k}`] || 0) / mixTotal) * 100)}%)`, value: Math.round((s[`mix.${k}`] || 0) * 100), min: 0, max: 100, step: 5, onChange: (v) => set({ [`mix.${k}`]: v / 100 }) }))),
            window.SP_REACT.createElement(Toggle, { label: "Only people I've named", checked: s["people.only_named"], onChange: (v) => set({ "people.only_named": v }, true) })),
        window.SP_REACT.createElement(Section, { title: "Stories" },
            window.SP_REACT.createElement(Toggle, { label: "Stories", description: "Several photos from one trip or event, in order", checked: s["stories.enabled"], onChange: (v) => set({ "stories.enabled": v }, true) }),
            s["stories.enabled"] && (window.SP_REACT.createElement(window.SP_REACT.Fragment, null,
                window.SP_REACT.createElement(Slider, { label: "Share of slideshow", value: Math.round((s["stories.share"] || 0) * 100), min: 0, max: 80, step: 5, suffix: "%", onChange: (v) => set({ "stories.share": v / 100 }) }),
                window.SP_REACT.createElement(Toggle, { label: "Over the Years", checked: s["stories.over_the_years.enabled"], onChange: (v) => set({ "stories.over_the_years.enabled": v }, true) }),
                window.SP_REACT.createElement(Toggle, { label: "Then and Now", checked: s["stories.then_and_now.enabled"], onChange: (v) => set({ "stories.then_and_now.enabled": v }, true) })))),
        window.SP_REACT.createElement(Section, { title: "Never show" },
            window.SP_REACT.createElement(Text, { label: "Hide album", description: "Anything in this Immich album is skipped. Add photos from your phone.", value: s.hide_album || "", onCommit: (v) => set({ hide_album: v }, true) }),
            window.SP_REACT.createElement(ListEditor, { title: "People (names)", hint: "Name as in Immich", items: s.exclude_people, onChange: (v) => set({ exclude_people: v }, true) }),
            window.SP_REACT.createElement(ListEditor, { title: "Albums", hint: "Album name", items: s.exclude_albums, onChange: (v) => set({ exclude_albums: v }, true) }),
            window.SP_REACT.createElement(ListEditor, { title: "Kinds of photo (search phrases)", hint: "photo of a whiteboard", items: s.exclude_queries, onChange: (v) => set({ exclude_queries: v }, true) })),
        window.SP_REACT.createElement(Section, { title: "Updates" },
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement("div", { style: { fontSize: 12, opacity: 0.8 } },
                    "Installed ",
                    up?.installed || "unknown",
                    up?.latest ? ` · latest ${up.latest}` : "",
                    up?.checked ? ` · checked ${ago(up.checked)}` : "",
                    up?.error ? ` · ${up.error}` : "")),
            up?.available && up.notes && window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement("div", { style: { fontSize: 11, opacity: 0.7, whiteSpace: "pre-wrap" } }, up.notes)),
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", disabled: busy === "check", onClick: () => run("check", async () => {
                        const u = await checkUpdate();
                        setUp(u);
                        toast(u.error ? u.error : u.available ? `Version ${u.latest} is available` : "You're up to date");
                    }) }, busy === "check" ? "Checking…" : "Check for updates")),
            up?.available && (window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", disabled: busy === "apply", onClick: () => run("apply", async () => {
                        const r = await applyUpdate();
                        if (r.update)
                            setUp(r.update);
                        toast(r.message);
                    }) }, busy === "apply" ? "Updating…" : `Update to ${up.latest}`))),
            up?.can_rollback && (window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", description: "Puts back the version from before the last update", onClick: () => run("rollback", async () => {
                        const r = await rollbackUpdate();
                        if (r.update)
                            setUp(r.update);
                        toast(r.message);
                    }) }, "Go back to the previous version"))),
            window.SP_REACT.createElement(Toggle, { label: "Update automatically", description: "Checks about once a day and installs new releases of the screensaver", checked: s["update.auto"], onChange: (v) => set({ "update.auto": v }, true) }),
            window.SP_REACT.createElement(Text, { label: "GitHub repository", value: s["update.repo"] || "", onCommit: (v) => set({ "update.repo": v }, true) }),
            up?.plugin_updater ? (window.SP_REACT.createElement(window.SP_REACT.Fragment, null,
                window.SP_REACT.createElement(Toggle, { label: "Update this plugin silently too", description: "Installs new plugin versions in the background; Decky restarts for a moment afterwards", checked: s["update.auto_plugin"], onChange: (v) => set({ "update.auto_plugin": v }, true) }),
                up.plugin_stale && (window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                    window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", description: `This panel is ${up.plugin}; ${up.latest} is out`, onClick: async () => { const r = await updatePlugin(); toast(r.message); } }, "Update the plugin now"))),
                up.plugin_result?.message && window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                    window.SP_REACT.createElement("div", { style: { fontSize: 11, opacity: 0.7 } },
                        "Last plugin update: ",
                        up.plugin_result.message)))) : (up?.plugin_stale && (window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement("div", { style: { fontSize: 11, opacity: 0.7 } },
                    "This panel is version ",
                    up.plugin,
                    " (latest ",
                    up.latest,
                    "). Updating the panel needs root: run ",
                    window.SP_REACT.createElement("b", null, "bash install.sh --decky --self-update"),
                    " once to allow silent plugin updates, or re-run ",
                    window.SP_REACT.createElement("b", null, "bash install.sh --decky"),
                    " from the new release."))))),
        window.SP_REACT.createElement(Section, { title: "Maintenance" },
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", description: "Photos shown recently can appear again", onClick: async () => { await control("forget"); toast("Forgot what was shown recently"); } }, "Forget recently shown")),
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", onClick: async () => { await control("restart"); toast("Restarting the helper"); } }, "Restart helper")),
            st?.log && (window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement("div", { style: { fontSize: 10, lineHeight: 1.3, opacity: 0.7, whiteSpace: "pre-wrap", wordBreak: "break-word", maxHeight: 220, overflowY: "auto" } }, st.log.slice(-12).join("\n")))))));
};
const Icon = () => (window.SP_REACT.createElement("svg", { width: "1em", height: "1em", viewBox: "0 0 24 24", fill: "currentColor" },
    window.SP_REACT.createElement("path", { d: "M4 5a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5Zm3 11h10l-3.2-4.2-2.3 3-1.6-2L7 16Zm2-7.5a1.5 1.5 0 1 0 0 3 1.5 1.5 0 0 0 0-3Z" })));
var index = definePlugin(() => ({
    name: "Immich Screensaver",
    titleView: window.SP_REACT.createElement("div", { className: DFL.staticClasses.Title }, "Immich Screensaver"),
    content: window.SP_REACT.createElement(Panel, null),
    icon: window.SP_REACT.createElement(Icon, null),
    onDismount() { },
}));

export { index as default };
//# sourceMappingURL=index.js.map
