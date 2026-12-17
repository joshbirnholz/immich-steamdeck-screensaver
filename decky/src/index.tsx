import { callable, definePlugin, toaster } from "@decky/api";
import {
  ButtonItem, DropdownItem, PanelSection, PanelSectionRow, SliderField, TextField, ToggleField, staticClasses,
} from "@decky/ui";
import { FC, ReactNode, useCallback, useEffect, useRef, useState } from "react";

type Settings = Record<string, any>;
type Status = {
  configured: boolean; installed: boolean; needs_install?: boolean; running: boolean; age?: number; now?: number;
  playlist_items?: number; stories?: number; built_at?: number; building?: boolean; error?: string;
  places?: { enabled: boolean; cached: number; pending: number }; shown_recently?: number; log?: string[];
};

const getSettings = callable<[], { exists: boolean; settings: Settings | null; error?: string }>("get_settings");
const saveSettings = callable<[Settings], { ok: boolean; error?: string; settings?: Settings }>("save_settings");
const getStatus = callable<[], Status>("get_status");
const testConnection = callable<[], { ok: boolean; user?: string; error?: string }>("test_connection");
const control = callable<[string], { ok: boolean }>("control");
const startHelper = callable<[], { ok: boolean; error?: string }>("start_helper");
type Update = { installed: string; plugin: string; latest: string; checked: number; error: string; available: boolean; plugin_stale: boolean; notes: string; can_rollback: boolean; plugin_updater: boolean; plugin_result: { when?: number; message?: string } };
const installScreensaver = callable<[], { ok: boolean; message: string; version?: string }>("install_screensaver");
const updatePlugin = callable<[], { ok: boolean; message: string }>("update_plugin");
const getUpdate = callable<[], Update>("get_update");
const checkUpdate = callable<[], Update>("check_update");
const applyUpdate = callable<[], { ok: boolean; message: string; update?: Update }>("apply_update");
const rollbackUpdate = callable<[], { ok: boolean; message: string; update?: Update }>("rollback_update");

const toast = (body: string) => toaster.toast({ title: "Immich Screensaver", body });

const ago = (t?: number) => {
  if (!t) return "not yet";
  const m = Math.round((Date.now() / 1000 - t) / 60);
  return m < 1 ? "just now" : m < 90 ? `${m} min ago` : `${Math.round(m / 60)} h ago`;
};

/* ---------- building blocks ---------- */

// A section that can be folded away; the panel is long and a controller has to scroll through all of it.
const Section: FC<{ title: string; open?: boolean; children: ReactNode }> = ({ title, open = false, children }) => {
  const [isOpen, setOpen] = useState(open);
  return (
    <PanelSection>
      <PanelSectionRow>
        <ButtonItem layout="below" onClick={() => setOpen(!isOpen)}>
          <b>{isOpen ? "▾" : "▸"} {title}</b>
        </ButtonItem>
      </PanelSectionRow>
      {isOpen && children}
    </PanelSection>
  );
};

// Text input that saves when the keyboard closes (or shortly after typing stops), not on every key.
const Text: FC<{ label: string; value: string; onCommit: (v: string) => void; password?: boolean; placeholder?: string; description?: string; clearAfter?: boolean }> =
  ({ label, value, onCommit, password, placeholder, description, clearAfter }) => {
    const [v, setV] = useState(value);
    const timer = useRef<number>();
    useEffect(() => setV(value), [value]);
    const commit = (x: string) => {
      window.clearTimeout(timer.current);
      if (x !== value) { onCommit(x); if (clearAfter) setV(""); }
    };
    return (
      <PanelSectionRow>
        <TextField
          label={label} description={description} value={v} bIsPassword={password} placeholder={placeholder}
          onChange={(e) => { setV(e.target.value); window.clearTimeout(timer.current); const x = e.target.value; timer.current = window.setTimeout(() => commit(x), 1800); }}
          onBlur={() => commit(v)}
        />
      </PanelSectionRow>
    );
  };

const Toggle: FC<{ label: string; description?: string; checked: boolean; onChange: (v: boolean) => void }> = (p) => (
  <PanelSectionRow><ToggleField label={p.label} description={p.description} checked={!!p.checked} onChange={p.onChange} /></PanelSectionRow>
);

const Slider: FC<{ label: string; value: number; min: number; max: number; step: number; suffix?: string; onChange: (v: number) => void }> = (p) => (
  <PanelSectionRow>
    <SliderField label={p.label} value={p.value} min={p.min} max={p.max} step={p.step} showValue valueSuffix={p.suffix} onChange={p.onChange} />
  </PanelSectionRow>
);

// An editable list of strings: select an entry to remove it, type below to add one.
const ListEditor: FC<{ title: string; hint: string; items: string[]; onChange: (v: string[]) => void }> = ({ title, hint, items, onChange }) => {
  const [draft, setDraft] = useState("");
  return (
    <>
      <PanelSectionRow><div style={{ fontSize: 12, opacity: 0.7 }}>{title}</div></PanelSectionRow>
      {items.length === 0 && <PanelSectionRow><div style={{ fontSize: 12, opacity: 0.5 }}>none</div></PanelSectionRow>}
      {items.map((it, i) => (
        <PanelSectionRow key={it + i}>
          <ButtonItem layout="below" onClick={() => onChange(items.filter((_, j) => j !== i))} description="Select to remove">{it}</ButtonItem>
        </PanelSectionRow>
      ))}
      <PanelSectionRow>
        <TextField label="Add" placeholder={hint} value={draft} onChange={(e) => setDraft(e.target.value)} />
      </PanelSectionRow>
      <PanelSectionRow>
        <ButtonItem layout="below" disabled={!draft.trim()} onClick={() => { onChange([...items, draft.trim()]); setDraft(""); }}>Add to list</ButtonItem>
      </PanelSectionRow>
    </>
  );
};

/* ---------- the panel ---------- */

const Panel: FC = () => {
  const [s, setS] = useState<Settings | null>(null);
  const [exists, setExists] = useState(true);
  const [st, setSt] = useState<Status | null>(null);
  const [busy, setBusy] = useState("");
  const [up, setUp] = useState<Update | null>(null);
  const [loadError, setLoadError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [newHeader, setNewHeader] = useState({ name: "", value: "" });
  const pending = useRef<Settings>({});
  const timer = useRef<number>();

  const refreshStatus = useCallback(() => { getStatus().then(setSt).catch(() => {}); }, []);
  useEffect(() => {
    setLoadError("");
    let alive = true;
    const slow = window.setTimeout(() => { if (alive) setLoadError("The plugin's background part didn't answer. It may have failed to start."); }, 8000);
    getSettings().then((r) => {
      if (!alive) return;
      window.clearTimeout(slow);
      if (r.settings) { setS(r.settings); setExists(r.exists); setLoadError(""); } else setLoadError(r.error || "Couldn't read the settings.");
    }).catch((e) => { if (alive) { window.clearTimeout(slow); setLoadError(`The plugin's background part isn't responding (${String(e).slice(0, 120)}).`); } });
    refreshStatus();
    getUpdate().then(setUp).catch(() => {});
    const id = window.setInterval(refreshStatus, 3000);
    return () => { alive = false; window.clearTimeout(slow); window.clearInterval(id); };
  }, [refreshStatus, attempt]);

  // Changes are shown at once and sent together a moment later (a slider drag is many changes).
  const flush = useCallback(async () => {
    const patch = pending.current; pending.current = {};
    if (!Object.keys(patch).length) return;
    const r = await saveSettings(patch);
    if (!r.ok) { toast(r.error || "Couldn't save"); getSettings().then((g) => setS(g.settings)); }
    else if (r.settings) setS(r.settings);
  }, []);
  const set = useCallback((patch: Settings, now = false) => {
    setS((prev) => ({ ...(prev || {}), ...patch }));
    pending.current = { ...pending.current, ...patch };
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(flush, now ? 0 : 900);
  }, [flush]);
  useEffect(() => () => { window.clearTimeout(timer.current); flush(); }, [flush]);

  const run = async (name: string, fn: () => Promise<void>) => { setBusy(name); try { await fn(); } finally { setBusy(""); } };

  if (!s) {
    return (
      <PanelSection>
        <PanelSectionRow><div style={{ fontSize: 13 }}>{loadError || "Loading…"}</div></PanelSectionRow>
        {loadError && (
          <>
            <PanelSectionRow><div style={{ fontSize: 11, opacity: 0.7 }}>Details are in Decky's log for this plugin: ~/homebrew/logs/Immich Screensaver/</div></PanelSectionRow>
            <PanelSectionRow><ButtonItem layout="below" onClick={() => setAttempt(attempt + 1)}>Try again</ButtonItem></PanelSectionRow>
          </>
        )}
      </PanelSection>
    );
  }

  const mixTotal = ["memories", "people", "nature", "favorites"].reduce((a, k) => a + (s[`mix.${k}`] || 0), 0) || 1;
  const stateLine = !st ? "…" : st.needs_install ? "The screensaver isn't installed on this Deck yet"
    : !st.configured ? "Needs a server address and login"
    : !st.running ? "Helper isn't running"
    : st.error ? `Problem: ${st.error}`
    : st.building && !st.playlist_items ? "Building the first playlist…"
    : `Running · ${st.playlist_items} photos, ${st.stories} stories · built ${ago(st.built_at)}`;

  return (
    <>
      <PanelSection title="Status">
        <PanelSectionRow><div style={{ fontSize: 13 }}>{stateLine}</div></PanelSectionRow>
        {st?.running && st.places?.enabled && (
          <PanelSectionRow>
            <div style={{ fontSize: 12, opacity: 0.7 }}>
              Place names: {st.places.cached} looked up{st.places.pending ? `, ${st.places.pending} to go` : ""}
              {st.building ? " · rebuilding playlist…" : ""}
            </div>
          </PanelSectionRow>
        )}
        {st?.needs_install && (
          <PanelSectionRow>
            <ButtonItem layout="below" disabled={busy === "install"} description="Downloads the latest release from GitHub and sets it up" onClick={() => run("install", async () => {
              const r = await installScreensaver();
              toast(r.ok ? `Installed ${r.version}. Enter your Immich address and login below, then pick "immich-photos" under Settings > Customization > Screensaver.` : `Install failed: ${r.message}`);
              refreshStatus(); getUpdate().then(setUp).catch(() => {}); getSettings().then((g) => { setS(g.settings); setExists(g.exists); }).catch(() => {});
            })}>{busy === "install" ? "Installing…" : "Install screensaver"}</ButtonItem>
          </PanelSectionRow>
        )}
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={busy === "test" || !!st?.needs_install} onClick={() => run("test", async () => {
            const r = await testConnection();
            toast(r.ok ? `Connected to Immich as ${r.user}` : `Can't connect: ${r.error}`);
          })}>{busy === "test" ? "Testing…" : "Test connection"}</ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={!st?.running || !!st?.needs_install} onClick={async () => { await control("rebuild"); toast("Building a fresh playlist"); }}>Rebuild playlist now</ButtonItem>
        </PanelSectionRow>
        {up?.available && (
          <PanelSectionRow><div style={{ fontSize: 13, color: "#8fd18f" }}>Update available: {up.latest} (you have {up.installed || "?"})</div></PanelSectionRow>
        )}
        {st && st.installed && !st.needs_install && !st.running && (
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={async () => { const r = await startHelper(); toast(r.ok ? "Helper started" : `Couldn't start it: ${r.error || "unknown"}`); setTimeout(refreshStatus, 2500); }}>Start helper</ButtonItem>
          </PanelSectionRow>
        )}
      </PanelSection>

      <Section title="Connection" open={!exists || (st ? !st.configured : false)}>
        <Text label="Immich address" placeholder="https://photos.example.com" value={s.server_url || ""} onCommit={(v) => set({ server_url: v }, true)} />
        <PanelSectionRow>
          <DropdownItem label="Sign in with" selectedOption={s.auth_mode} rgOptions={[{ data: "key", label: "API key" }, { data: "login", label: "Email and password" }]}
            onChange={(o) => set({ auth_mode: o.data }, true)} />
        </PanelSectionRow>
        {s.auth_mode === "key" ? (
          <Text label="API key" password clearAfter value="" placeholder={s.has_api_key ? "saved - type to replace" : "paste key"} onCommit={(v) => v && set({ api_key: v }, true)} />
        ) : (
          <>
            <Text label="Email" value={s.email || ""} onCommit={(v) => set({ email: v }, true)} />
            <Text label="Password" password clearAfter value="" placeholder={s.has_password ? "saved - type to replace" : "password"} onCommit={(v) => v && set({ password: v }, true)} />
          </>
        )}
        <PanelSectionRow><div style={{ fontSize: 12, opacity: 0.7 }}>Request headers (for a reverse proxy or gate)</div></PanelSectionRow>
        {(s.header_names as string[]).map((n) => (
          <PanelSectionRow key={n}>
            <ButtonItem layout="below" description="Value is hidden. Select to remove." onClick={async () => { const r = await saveSettings({ headers_remove: [n] }); if (r.settings) setS(r.settings); }}>{n}</ButtonItem>
          </PanelSectionRow>
        ))}
        <PanelSectionRow><TextField label="Header name" placeholder="X-Proxy-Token" value={newHeader.name} onChange={(e) => setNewHeader({ ...newHeader, name: e.target.value })} /></PanelSectionRow>
        <PanelSectionRow><TextField label="Header value" bIsPassword value={newHeader.value} onChange={(e) => setNewHeader({ ...newHeader, value: e.target.value })} /></PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={!newHeader.name.trim()} onClick={async () => {
            const r = await saveSettings({ headers_set: { [newHeader.name.trim()]: newHeader.value } });
            if (r.ok && r.settings) { setS(r.settings); setNewHeader({ name: "", value: "" }); } else toast(r.error || "Couldn't save the header");
          }}>Save header</ButtonItem>
        </PanelSectionRow>
      </Section>

      <Section title="Slideshow">
        <Slider label="Seconds per photo" value={s["player.seconds_per_photo"]} min={5} max={60} step={1} suffix=" s" onChange={(v) => set({ "player.seconds_per_photo": v })} />
        <Slider label="Crossfade" value={s["player.transition_seconds"]} min={0.5} max={6} step={0.5} suffix=" s" onChange={(v) => set({ "player.transition_seconds": v })} />
        <Toggle label="Slow zoom (Ken Burns)" checked={s["player.ken_burns"]} onChange={(v) => set({ "player.ken_burns": v }, true)} />
        <Toggle label="Show photos side by side" description="Portraits together, and the 2- and 3-up layouts" checked={s["player.pair_portraits"]} onChange={(v) => set({ "player.pair_portraits": v }, true)} />
        <Toggle label="Show clock" checked={s["player.show_clock"]} onChange={(v) => set({ "player.show_clock": v }, true)} />
      </Section>

      <Section title="Captions & places">
        <Toggle label="Show captions" checked={s["player.show_captions"]} onChange={(v) => set({ "player.show_captions": v }, true)} />
        <PanelSectionRow>
          <DropdownItem label="When to caption" selectedOption={s["captions.mode"]}
            rgOptions={[{ data: "smart", label: "When it's interesting" }, { data: "always", label: "Every photo" }, { data: "never", label: "Never" }]}
            onChange={(o) => set({ "captions.mode": o.data }, true)} />
        </PanelSectionRow>
        <Toggle label="Look up venue names" description="Sends photo GPS positions (about 100 m precision) to OpenStreetMap to name places. Results are cached."
          checked={s["places.provider"] === "nominatim"} onChange={(v) => set({ "places.provider": v ? "nominatim" : "off" }, true)} />
        <ListEditor title="Home places (never captioned)" hint="Orlando, Florida" items={s["captions.home_places"]} onChange={(v) => set({ "captions.home_places": v }, true)} />
      </Section>

      <Section title="Photo mix">
        <Slider label="Playlist size" value={s.playlist_size} min={100} max={600} step={50} onChange={(v) => set({ playlist_size: v })} />
        {(["memories", "people", "nature", "favorites"] as const).map((k) => (
          <Slider key={k} label={`${k[0].toUpperCase()}${k.slice(1)} (${Math.round(((s[`mix.${k}`] || 0) / mixTotal) * 100)}%)`}
            value={Math.round((s[`mix.${k}`] || 0) * 100)} min={0} max={100} step={5} onChange={(v) => set({ [`mix.${k}`]: v / 100 })} />
        ))}
        <Toggle label="Only people I've named" checked={s["people.only_named"]} onChange={(v) => set({ "people.only_named": v }, true)} />
      </Section>

      <Section title="Stories">
        <Toggle label="Stories" description="Several photos from one trip or event, in order" checked={s["stories.enabled"]} onChange={(v) => set({ "stories.enabled": v }, true)} />
        {s["stories.enabled"] && (
          <>
            <Slider label="Share of slideshow" value={Math.round((s["stories.share"] || 0) * 100)} min={0} max={80} step={5} suffix="%" onChange={(v) => set({ "stories.share": v / 100 })} />
            <Toggle label="Over the Years" checked={s["stories.over_the_years.enabled"]} onChange={(v) => set({ "stories.over_the_years.enabled": v }, true)} />
            <Toggle label="Then and Now" checked={s["stories.then_and_now.enabled"]} onChange={(v) => set({ "stories.then_and_now.enabled": v }, true)} />
          </>
        )}
      </Section>

      <Section title="Never show">
        <Text label="Hide album" description="Anything in this Immich album is skipped. Add photos from your phone." value={s.hide_album || ""} onCommit={(v) => set({ hide_album: v }, true)} />
        <ListEditor title="People (names)" hint="Name as in Immich" items={s.exclude_people} onChange={(v) => set({ exclude_people: v }, true)} />
        <ListEditor title="Albums" hint="Album name" items={s.exclude_albums} onChange={(v) => set({ exclude_albums: v }, true)} />
        <ListEditor title="Kinds of photo (search phrases)" hint="photo of a whiteboard" items={s.exclude_queries} onChange={(v) => set({ exclude_queries: v }, true)} />
      </Section>

      <Section title="Updates">
        <PanelSectionRow>
          <div style={{ fontSize: 12, opacity: 0.8 }}>
            Installed {up?.installed || "unknown"}{up?.latest ? ` · latest ${up.latest}` : ""}{up?.checked ? ` · checked ${ago(up.checked)}` : ""}
            {up?.error ? ` · ${up.error}` : ""}
          </div>
        </PanelSectionRow>
        {up?.available && up.notes && <PanelSectionRow><div style={{ fontSize: 11, opacity: 0.7, whiteSpace: "pre-wrap" }}>{up.notes}</div></PanelSectionRow>}
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={busy === "check"} onClick={() => run("check", async () => {
            const u = await checkUpdate(); setUp(u);
            toast(u.error ? u.error : u.available ? `Version ${u.latest} is available` : "You're up to date");
          })}>{busy === "check" ? "Checking…" : "Check for updates"}</ButtonItem>
        </PanelSectionRow>
        {up?.available && (
          <PanelSectionRow>
            <ButtonItem layout="below" disabled={busy === "apply"} onClick={() => run("apply", async () => {
              const r = await applyUpdate(); if (r.update) setUp(r.update); toast(r.message);
            })}>{busy === "apply" ? "Updating…" : `Update to ${up.latest}`}</ButtonItem>
          </PanelSectionRow>
        )}
        {up?.can_rollback && (
          <PanelSectionRow>
            <ButtonItem layout="below" description="Puts back the version from before the last update" onClick={() => run("rollback", async () => {
              const r = await rollbackUpdate(); if (r.update) setUp(r.update); toast(r.message);
            })}>Go back to the previous version</ButtonItem>
          </PanelSectionRow>
        )}
        <Toggle label="Update automatically" description="Checks about once a day and installs new releases of the screensaver"
          checked={s["update.auto"]} onChange={(v) => set({ "update.auto": v }, true)} />
        <Text label="GitHub repository" value={s["update.repo"] || ""} onCommit={(v) => set({ "update.repo": v }, true)} />
        {up?.plugin_updater ? (
          <>
            <Toggle label="Update this plugin silently too" description="Installs new plugin versions in the background; Decky restarts for a moment afterwards"
              checked={s["update.auto_plugin"]} onChange={(v) => set({ "update.auto_plugin": v }, true)} />
            {up.plugin_stale && (
              <PanelSectionRow>
                <ButtonItem layout="below" description={`This panel is ${up.plugin}; ${up.latest} is out`} onClick={async () => { const r = await updatePlugin(); toast(r.message); }}>Update the plugin now</ButtonItem>
              </PanelSectionRow>
            )}
            {up.plugin_result?.message && <PanelSectionRow><div style={{ fontSize: 11, opacity: 0.7 }}>Last plugin update: {up.plugin_result.message}</div></PanelSectionRow>}
          </>
        ) : (
          up?.plugin_stale && (
            <PanelSectionRow>
              <div style={{ fontSize: 11, opacity: 0.7 }}>
                This panel is version {up.plugin} (latest {up.latest}). Updating the panel needs root: run <b>bash install.sh --decky --self-update</b> once to allow silent plugin updates, or re-run <b>bash install.sh --decky</b> from the new release.
              </div>
            </PanelSectionRow>
          )
        )}
      </Section>

      <Section title="Maintenance">
        <PanelSectionRow>
          <ButtonItem layout="below" description="Photos shown recently can appear again" onClick={async () => { await control("forget"); toast("Forgot what was shown recently"); }}>Forget recently shown</ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={async () => { await control("restart"); toast("Restarting the helper"); }}>Restart helper</ButtonItem>
        </PanelSectionRow>
        {st?.log && (
          <PanelSectionRow>
            <div style={{ fontSize: 10, lineHeight: 1.3, opacity: 0.7, whiteSpace: "pre-wrap", wordBreak: "break-word", maxHeight: 220, overflowY: "auto" }}>
              {st.log.slice(-12).join("\n")}
            </div>
          </PanelSectionRow>
        )}
      </Section>
    </>
  );
};

const Icon = () => (
  <svg width="1em" height="1em" viewBox="0 0 24 24" fill="currentColor">
    <path d="M4 5a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5Zm3 11h10l-3.2-4.2-2.3 3-1.6-2L7 16Zm2-7.5a1.5 1.5 0 1 0 0 3 1.5 1.5 0 0 0 0-3Z" />
  </svg>
);

export default definePlugin(() => ({
  name: "Immich Screensaver",
  titleView: <div className={staticClasses.Title}>Immich Screensaver</div>,
  content: <Panel />,
  icon: <Icon />,
  onDismount() {},
}));
