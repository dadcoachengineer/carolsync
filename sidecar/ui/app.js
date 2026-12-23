// CarolSync web UI: live status from /events (Server-Sent Events). Text only via textContent.
"use strict";

const $ = (id) => document.getElementById(id);

function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text !== undefined && text !== null) e.textContent = String(text);
  if (cls) e.className = cls;
  return e;
}

function num(v, digits = 0, unit = "") {
  if (v === null || v === undefined || Number.isNaN(v)) return "-";
  return Number(v).toFixed(digits) + unit;
}

function duration(s) {
  if (s === null || s === undefined) return "-";
  s = Math.floor(s);
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${m}m`;
  return m ? `${m}m ${s % 60}s` : `${s}s`;
}

function age(s) {
  return s === null || s === undefined ? "never" : `${num(s, 1)} s ago`;
}

// A "?" with a plain-words explanation, shown on hover or keyboard focus.
function tip(text) {
  const t = el("span", "?", "tip");
  t.tabIndex = 0;
  t.setAttribute("role", "note");
  t.setAttribute("aria-label", text);
  t.dataset.tip = text;
  return t;
}

const MODE_LABEL = { demucs: "Demucs (graphics card)", midside: "Mid/side (processor)", energy: "Loudness only" };
const modeLabel = (m) => MODE_LABEL[m] || m || "-";

const CHECK_TEXT = {
  audio: (c) => `Radio: last heard ${age(c.last_in_age_s)}, last passed on ${age(c.last_out_age_s)}`,
  analyzer: (c) => `Voice finder: ${c.ok ? "running" : "stopped"}${c.mode ? ` (${modeLabel(c.mode)})` : ""}`,
  fpp: (c, s) => c.gate_open === false ? `FPP: faces off until ${playlists(s)} plays`
    : `FPP: last face update ${age(c.last_write_age_s)}`,
};

function playlists(s) {                           // the gate's playlists, as the header names them
  const lists = (s && s.gate && s.gate.playlists) || [];
  return lists.length ? lists.join(" or ") : "your playlist";
}

function renderHealth(h, s) {
  const pill = $("health");
  pill.textContent = h.ok ? "Healthy" : "Unhealthy";
  pill.className = "pill " + (h.ok ? "ok" : "bad");
  const ul = $("checks");
  ul.replaceChildren(...Object.entries(h.checks).map(([name, c]) =>
    el("li", (CHECK_TEXT[name] || ((x) => name))(c, s), c.ok ? "ok" : "bad")));
}

function renderTitle(s) {
  const np = s.now_playing || {};
  $("title").textContent = np.title || "Nothing yet";
  $("title-since").textContent = np.since ? `since ${new Date(np.since * 1000).toLocaleTimeString()}` : "";
  const g = s.gate, lists = ((g && g.playlists) || []).join(" or ") || "none";
  $("gate").textContent = !g ? "" : !g.enabled ? "Faces always on (no playlist check)"
    : g.open ? `Faces on: ${lists} is playing` : `Faces off until ${lists} plays in FPP`;
}

function renderStats(s) {
  const w = (s.faces || {}).window || {}, f = s.faces || {}, a = s.analysis || {}, p = s.fpp || {};
  const rows = [
    ["Voice finder", modeLabel(s.mode), "How CarolSync picks the singing out of the music. Demucs needs a graphics card and works on any song; mid/side runs on any processor and works best when the vocals are centered."],
    ["On time (this minute)", num(w.hit_pct, 1, "%"), "Face updates that had the singing worked out in time. Near 100% is normal; lower means the computer is falling behind."],
    ["Face updates", num(f.updates), "Faces drawn since start, 50 a second while music plays."],
    ["Skipped", num(f.skipped), "Face updates dropped because the computer was busy. A few now and then is fine."],
    ["Waiting to analyse", num(a.backlog_s, 2, " s"), "Music received but not yet worked out. Should stay near 0."],
    ["Work per second", num(a.compute_s, 2, " s"), "How long working out one second of music takes. Must stay well under 1 s."],
    ["FPP response", p.write_ms_p50 === undefined ? "-" : `${num(p.write_ms_p50)} / ${num(p.write_ms_p95)} ms`, "How long FPP takes to accept a face update: the usual time, and the slowest 1 in 20."],
    ["FPP errors", num(p.errors), "Face updates FPP refused or didn't answer. The log says why."],
    ["Stream restarts", num(s.relocks), "Times the radio stream stopped and CarolSync picked it up again."],
    ["Songs", num((s.now_playing || {}).changes), "Song titles seen on the stream since start."],
    ["Running for", duration(s.uptime_s), null],
  ];
  const box = $("stats");
  if (box.children.length !== rows.length) {         // built once; later events update the values in place,
    box.replaceChildren(...rows.map(([k, , help]) => { // so an open tooltip is not pulled out from under you
      const d = el("div"), dt = el("dt", k);
      if (help) dt.append(" ", tip(help));
      d.append(dt, el("dd"));
      return d;
    }));
  }
  rows.forEach(([, v], i) => { box.children[i].lastChild.textContent = v; });
}

// ---- face preview: each prop's real pixels, drawn where its nodes sit in the xLights model ----
// The layout comes once from /api/faces/layout (the face map's node grid). Each faces event carries
// px: the exact RGB bytes the sidecar writes to FPP for that prop. While the gate is closed FPP shows
// nothing; the preview then shows what the prop would show, dimmed.

const TILE_PX = 150;                                 // longest side of a preview, CSS pixels
const faceTiles = new Map();
const faceLayout = { map: null, asked: false };

async function loadLayout() {
  faceLayout.asked = true;
  try {
    const r = await fetch("/api/faces/layout", { headers: { Accept: "application/json" } });
    if (!r.ok) throw new Error(String(r.status));
    faceLayout.map = await r.json();
    faceTiles.clear();                               // rebuild the tiles with their grids
  } catch (_) {
    faceLayout.asked = false;                        // try again with the next faces event
  }
}

function faceTile(name) {
  const canvas = el("canvas");
  canvas.setAttribute("role", "img");
  const fig = el("figure");
  const label = el("span", "", "muted small");
  const cap = el("figcaption", name);
  cap.append(el("br"), label);
  fig.append(canvas, cap);
  const tile = { fig, canvas, label, grid: (faceLayout.map || {})[name] || null };
  if (tile.grid) {
    const g = tile.grid, cell = TILE_PX / Math.max(g.w, g.h, 1), dpr = window.devicePixelRatio || 1;
    tile.cell = cell;
    tile.w = Math.max(1, Math.round(g.w * cell));
    tile.h = Math.max(1, Math.round(g.h * cell));
    tile.r = Math.max(1, Math.min(cell * 0.42, 6));
    canvas.width = Math.round(tile.w * dpr);
    canvas.height = Math.round(tile.h * dpr);
    canvas.style.width = `${tile.w}px`;
    canvas.style.height = `${tile.h}px`;
    tile.ctx = canvas.getContext("2d");
    tile.ctx.scale(dpr, dpr);
  } else {
    canvas.hidden = true;
  }
  return tile;
}

function drawFace(tile, name, p, px) {
  tile.fig.className = p && p.lit ? "" : "dark";
  const state = !p ? "waiting for audio" : `${p.shape} ${Math.round((p.openness || 0) * 100)}%${p.lit ? "" : ", not live"}`;
  tile.label.textContent = tile.grid || !faceLayout.map ? state : `${state} (no node layout in face_maps.json)`;
  tile.canvas.setAttribute("aria-label", `${name}: ${state}${p ? (p.eyes_closed ? ", eyes closed" : ", eyes open") : ""}`);
  if (!tile.grid || px === undefined) return;      // status events carry no pixels: keep the last frame
  const ctx = tile.ctx, buf = px ? bytesOf(px) : null;
  ctx.clearRect(0, 0, tile.w, tile.h);
  drawNodes(ctx, tile.grid, tile.cell, tile.r, buf);
}

function renderFaces(props, px) {
  if (!faceLayout.asked) loadLayout();
  const entries = Object.entries(props || {});
  const box = $("faces");
  if (entries.map(([n]) => n).join("\n") !== [...faceTiles.keys()].join("\n")) {
    faceTiles.clear();                             // prop list changed (first event, or a restart)
    for (const [name] of entries) faceTiles.set(name, faceTile(name));
    box.replaceChildren(...[...faceTiles.values()].map((t) => t.fig));
  }
  for (const [name, p] of entries) drawFace(faceTiles.get(name), name, p, px === undefined ? undefined : px[name] ?? null);
}

function renderProps(s) {
  renderFaces(s.props, s.px);
  const props = Object.entries(s.props || {});
  const body = $("props");
  if (!props.length) {
    const td = el("td", "No props yet", "muted");
    td.colSpan = 5;
    const tr = el("tr");
    tr.append(td);
    body.replaceChildren(tr);
  } else {
    body.replaceChildren(...props.map(([name, p]) => {
      const tr = el("tr", null, p && p.lit ? "" : "dim");
      tr.append(el("td", name));
      if (!p) {
        const td = el("td", "waiting for audio", "muted");
        td.colSpan = 4;
        tr.append(td);
        return tr;
      }
      const meter = el("meter");
      meter.min = 0; meter.max = 1; meter.value = p.openness;
      meter.title = num(p.openness, 2);
      const open = el("td");
      open.append(meter);
      tr.append(el("td", p.shape), open, el("td", p.eyes_closed ? "closed" : "open"), el("td", p.lit ? "yes" : "no"));
      return tr;
    }));
  }
  const d = s.director || {};
  $("singers").textContent = d.singers ? `${d.singers}${d.mode ? ` (${d.mode})` : ""}` : "-";
}

// ---- sync slider: PUT /api/sync applies face_offset_ms at once; POST /api/sync/save writes it to config.yaml ----

// want: the value to send next; latest: the last value asked for, until every change is in;
// saveAfter: Save pressed, to send once the changes before it are in (#98).
const sync = { editing: false, state: null, sending: false, want: null, latest: null, saveAfter: false };

function showSync(st) {
  sync.state = st;
  $("sync-card").hidden = false;
  if (!sync.editing) {
    $("sync-ms").textContent = st.face_offset_ms;
    $("sync-range").value = st.face_offset_ms;
    if (document.activeElement !== $("sync-input")) $("sync-input").value = st.face_offset_ms;
  }
  const differs = st.face_offset_ms !== st.config_face_offset_ms;
  $("sync-src").textContent = st.source === "web" ? "(set here)" : "(from config.yaml)";
  $("sync-note").textContent = !differs ? "Same as config.yaml."
    : `Not saved: config.yaml says ${st.config_face_offset_ms} ms, and a restart goes back to it.` +
      (st.can_save ? "" : ` To keep this value, set face_offset_ms: ${st.face_offset_ms} under sync: in config.yaml.`);
  $("sync-note").className = differs ? "warn small" : "muted small";
  $("sync-save").hidden = !differs || !st.can_save;
  $("sync-save").textContent = `Save ${st.face_offset_ms} ms to config.yaml`;
  $("sync-reset").hidden = !differs;
  $("sync-reset").textContent = `Back to config.yaml (${st.config_face_offset_ms} ms)`;
  $("sync-warn").hidden = st.budget_ok;
  $("sync-warn").textContent = `delay_ms (${st.delay_ms}) + face_offset_ms is below the separator latency ` +
    `(${st.separator_latency_ms} ms): faces will lag. Raise delay_ms in config.yaml.`;
}

// Every change counts: taps made while a change is on its way add up, and the newest value is sent
// as soon as that one is in. One request at a time, in order; Save goes after the changes before it.
async function pumpSync() {
  if (sync.sending) return;
  let req;
  if (sync.want !== null) {
    req = { url: "/api/sync", method: "PUT", body: JSON.stringify({ face_offset_ms: sync.want }), what: "applied" };
    sync.want = null;
  } else if (sync.saveAfter) {
    sync.saveAfter = false;
    req = { url: "/api/sync/save", method: "POST", body: "{}", what: "saved" };
  } else {
    sync.latest = null;
    sync.editing = false;
    return;
  }
  sync.sending = true;
  $("sync-err").textContent = "";
  $("sync-save").disabled = true;
  const giveUp = (msg) => {
    sync.want = null; sync.latest = null; sync.saveAfter = false; sync.editing = false;
    $("sync-err").textContent = msg;
  };
  try {
    const r = await fetch(req.url, { method: req.method, headers: { "Content-Type": "application/json" }, body: req.body });
    if (r.status === 401) { window.location.assign("/login"); return; }
    const body = await r.json();
    if (!r.ok) giveUp(body.error || `not ${req.what} (${r.status})`);
    else if (sync.want === null && !sync.saveAfter) { sync.editing = false; showSync(body); }
  } catch (e) {
    giveUp(`No connection to the sidecar; not ${req.what}.`);
  } finally {
    sync.sending = false;
    $("sync-save").disabled = false;
    pumpSync();
  }
}

function setOffset(ms) {
  sync.want = sync.latest = ms;
  sync.editing = true;
  $("sync-ms").textContent = ms;
  $("sync-range").value = ms;
  if (document.activeElement !== $("sync-input")) $("sync-input").value = ms;
  pumpSync();
}

function saveOffset() {
  sync.saveAfter = true;
  pumpSync();
}

// What a nudge adds to: the value last asked for, if it isn't in yet.
const offsetNow = () => (sync.latest !== null ? sync.latest : sync.state ? sync.state.face_offset_ms : null);

function clampOffset(v) {
  const max = sync.state ? sync.state.max_ms : 10000;
  return Math.max(0, Math.min(max, Math.round(v)));
}

function wireSync() {
  const range = $("sync-range");
  range.addEventListener("input", () => { sync.editing = true; $("sync-ms").textContent = range.value; });
  range.addEventListener("change", () => setOffset(Number(range.value)));        // on release
  // Dragged back to where it started: no change event, so stop holding the display here.
  ["pointerup", "blur"].forEach((ev) => range.addEventListener(ev, () => setTimeout(() => {
    if (sync.want === null && !sync.sending) sync.editing = false;
  }, 0)));
  $("sync-input").addEventListener("change", (e) => {
    const v = Number(e.target.value);
    if (e.target.value === "" || !Number.isFinite(v)) { $("sync-err").textContent = "Enter a number of milliseconds."; return; }
    e.target.value = clampOffset(v);
    setOffset(clampOffset(v));
  });
  document.querySelectorAll(".nudge button").forEach((b) => b.addEventListener("click", () => {
    const now = offsetNow();
    if (now === null) return;
    setOffset(clampOffset(now + Number(b.dataset.step)));
  }));
  $("sync-reset").addEventListener("click", () => sync.state && setOffset(sync.state.config_face_offset_ms));
  $("sync-save").addEventListener("click", saveOffset);
}

// ---- config editor: GET/PUT /api/config, POST /api/config/check ----

const cfg = { hash: null, loaded: "", writable: false };

const cfgDirty = () => $("cfg-text").value !== cfg.loaded;

function cfgState() {
  $("cfg-state").textContent = cfgDirty() ? "Unsaved changes" : "";
  $("cfg-save").disabled = !cfgDirty();
}

function list(title, items, cls) {
  const box = el("div");
  box.append(el("strong", title, cls));
  const ul = el("ul");
  items.forEach((t) => ul.append(el("li", t)));
  box.append(ul);
  return box;
}

function showCheck(r, savedMsg) {
  const out = [];
  if (savedMsg) out.push(el("p", savedMsg, "ok"));
  if (r.errors.length) out.push(list(`${r.errors.length} error(s): not saved`, r.errors, "err"));
  if (r.warnings.length) out.push(list(`${r.warnings.length} warning(s)`, r.warnings, "warn"));
  if (r.notes && r.notes.length) out.push(list("Notes", r.notes, "muted"));
  if (!r.errors.length) {
    if (r.unchanged) out.push(el("p", "No changes from config.yaml on disk.", "muted"));
    else if (!savedMsg) out.push(el("p", "No errors.", "ok"));
    if (r.live.length) out.push(list("Applies live (within about 2 s of saving)", r.live, ""));
    if (r.restart.length) out.push(list("Needs a restart", r.restart, "warn"));
    if (savedMsg && r.restart.length) {
      const b = el("button", "Restart now", "primary"), row = el("div", null, "row"), said = el("span", "", "small");
      b.type = "button";
      b.addEventListener("click", () => {
        b.disabled = true;
        restartNow((msg, cls) => { said.textContent = msg; said.className = `small ${cls}`; b.disabled = cls !== "err"; });
      });
      row.append(b, said);
      out.push(row);
    }
  }
  $("cfg-result").replaceChildren(...out);
}

async function cfgCall(method, url, body) {
  const r = await fetch(url, {
    method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined,
  });
  if (r.status === 401) { window.location.assign("/login"); throw new Error("signed out"); }
  return { status: r.status, body: await r.json() };
}

function cfgError(msg) { $("cfg-result").replaceChildren(el("p", msg, "err")); }

async function cfgLoad() {
  if (cfgDirty() && !window.confirm("Discard your unsaved changes and reload config.yaml from disk?")) return;
  try {
    const { status, body } = await cfgCall("GET", "/api/config");
    if (status !== 200) { cfgError(body.error || `failed (${status})`); return; }
    cfg.hash = body.hash; cfg.loaded = body.text; cfg.writable = body.writable;
    $("cfg-text").value = body.text;
    $("cfg-save").hidden = !body.writable;
    $("cfg-mode").textContent = (body.writable
      ? `Editing ${body.path}. Save checks first and keeps the previous file as config.yaml.bak.`
      : `Read-only: ${body.readonly_reason} You can still check edits here, then copy the lines you changed ` +
        "into config.yaml" + (body.masked ? " (not the whole text: its password line is only a placeholder)." : "."))
      + (body.masked ? " The Icecast password is hidden; leave its line as is to keep it." : "");
    $("cfg-result").replaceChildren();
    cfgState();
  } catch (e) { if (e.message !== "signed out") cfgError("No connection to the sidecar."); }
}

async function cfgCheck() {
  try {
    const { status, body } = await cfgCall("POST", "/api/config/check", { text: $("cfg-text").value });
    if (status !== 200) { cfgError(body.error || `failed (${status})`); return; }
    showCheck(body);
  } catch (e) { if (e.message !== "signed out") cfgError("No connection to the sidecar."); }
}

async function cfgSave() {
  try {
    const text = $("cfg-text").value;
    const { status, body } = await cfgCall("PUT", "/api/config", { text, base: cfg.hash });
    if (status === 200) {
      if (body.saved) { cfg.hash = body.hash; cfg.loaded = text; }
      showCheck(body, body.saved ? "Saved. The sidecar applies it within about 2 s." : null);
      cfgState();
    } else if (status === 422) {
      showCheck(body);
    } else {
      cfgError(body.error || `failed (${status})`);
    }
  } catch (e) { if (e.message !== "signed out") cfgError("No connection to the sidecar; not saved."); }
}

function wireConfig() {
  $("config-card").addEventListener("toggle", () => { if ($("config-card").open && cfg.hash === null) cfgLoad(); });
  $("cfg-text").addEventListener("input", cfgState);
  $("cfg-check").addEventListener("click", cfgCheck);
  $("cfg-save").addEventListener("click", cfgSave);
  $("cfg-reload").addEventListener("click", cfgLoad);
  window.addEventListener("beforeunload", (e) => { if (cfg.hash !== null && cfgDirty()) e.preventDefault(); });
}

// ---- log tail: "log" events (the server masks secrets before they get here) ----

const LEVELS = { debug: 0, info: 1, warning: 2, error: 3, critical: 4 };
const logs = { lines: [], tags: new Set(), held: 0 };

function logMatches(e) {
  const min = LEVELS[$("log-level").value] ?? 1;
  const tag = $("log-tag").value;
  const q = $("log-filter").value.trim().toLowerCase();
  return (LEVELS[e.level] ?? 1) >= min && (!tag || e.tag === tag)
    && (!q || `${e.tag || ""} ${e.msg}`.toLowerCase().includes(q));
}

function logLine(e) {
  const d = el("div", null, `l lv-${e.level}`);
  const time = new Date(e.ts * 1000).toLocaleTimeString([], { hour12: false });
  d.append(el("span", `${time} `, "t"), el("span", `${e.tag ? `[${e.tag}] ` : ""}${e.msg}`));
  if (e.exc) {
    const det = el("details");
    det.append(el("summary", "traceback"), el("pre", e.exc));
    d.append(det);
  }
  return d;
}

function atBottom(box) { return box.scrollHeight - box.scrollTop - box.clientHeight < 40; }

function logRender() {
  const box = $("log");
  const shown = logs.lines.filter(logMatches);
  box.replaceChildren(...shown.map(logLine));
  box.scrollTop = box.scrollHeight;
  logs.held = 0;
  $("log-count").textContent = `${shown.length} of ${logs.lines.length} lines`;
}

function logTags(lines) {
  let added = false;
  for (const e of lines) if (e.tag && !logs.tags.has(e.tag)) { logs.tags.add(e.tag); added = true; }
  if (!added) return;
  const sel = $("log-tag"), cur = sel.value;
  sel.replaceChildren(el("option", "all"), ...[...logs.tags].sort().map((t) => el("option", t)));
  sel.options[0].value = "";
  sel.value = cur;
}

function logAdd(lines) {
  $("log-card").hidden = false;
  logs.lines.push(...lines);
  if (logs.lines.length > 500) logs.lines.splice(0, logs.lines.length - 500);
  logTags(lines);
  if ($("log-pause").checked) {
    logs.held += lines.length;
    $("log-count").textContent = `paused, ${logs.held} new`;
    return;
  }
  const box = $("log");
  const follow = atBottom(box);
  for (const e of lines) if (logMatches(e)) box.append(logLine(e));
  while (box.childElementCount > 500) box.firstElementChild.remove();
  if (follow) box.scrollTop = box.scrollHeight;
  $("log-count").textContent = `${box.childElementCount} of ${logs.lines.length} lines`;
}

function notFound(searched) {                     // Find FPP came back empty: say where it looked
  return `No FPP answered${searched ? ` at ${searched}` : ""}. If FPP is on another network, or has another name, `
    + "type its address";
}

function wireLogs() {
  for (const id of ["log-level", "log-tag", "log-pause"]) $(id).addEventListener("change", logRender);
  $("log-filter").addEventListener("input", logRender);
}

function render(msg) {
  const s = msg.status;
  $("version").textContent = s.version || "";
  $("signout").hidden = !msg.auth;
  renderHealth(msg.health, s);
  renderTitle(s);
  renderStats(s);
  renderProps(s);
  if (msg.sync) showSync(msg.sync);
  if (msg.pairing) renderPairing(msg.pairing);
  conn.health = msg.health;
  conn.snap = s;
  connHealth();
}

// ---- connected apps: allow or deny a pairing request, remove a device (pairing.py) ----

const pairShown = { asks: null, devices: null };

async function pairCall(url, body) {
  const r = await fetch(url, {
    method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify(body),
  });
  if (r.status === 401) { window.location.assign("/login"); throw new Error("signed out"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `failed (${r.status})`);
  return data;
}

function renderPairing(p) {
  const asks = p.pending || [], devices = p.devices || [];
  const askKey = asks.map((a) => a.id).join(",");
  if (askKey !== pairShown.asks) {                 // rebuilt only when the requests change, not every second
    pairShown.asks = askKey;
    const box = $("pair-requests");
    box.hidden = !asks.length;
    box.replaceChildren(...asks.map((a) => {
      const form = el("form", null, "row");
      const text = el("p");
      text.append(el("strong", a.name), " wants to connect.", el("br"),
        el("span", `Asked from ${a.from}. Type the code it shows to allow it.`, "muted small"));
      const code = el("input");
      code.type = "text"; code.inputMode = "numeric"; code.maxLength = 4; code.autocomplete = "off";
      code.className = "pair-code"; code.placeholder = "0000";
      code.setAttribute("aria-label", `Code shown by ${a.name}`);
      const err = el("p", "", "err small");
      const allow = el("button", "Allow", "primary");
      allow.type = "submit";
      const deny = el("button", "Deny");
      deny.type = "button";
      const decide = async (yes) => {
        form.querySelectorAll("button, input").forEach((x) => { x.disabled = true; });
        try {
          await pairCall("/api/pair/decide", { id: a.id, allow: yes, code: code.value });
          text.textContent = yes ? `Allowed ${a.name}.` : `Denied ${a.name}.`;
        } catch (e) {
          err.textContent = e.message;
          form.querySelectorAll("button, input").forEach((x) => { x.disabled = false; });
        }
      };
      form.addEventListener("submit", (ev) => { ev.preventDefault(); decide(true); });
      deny.addEventListener("click", () => decide(false));
      form.append(text, code, allow, deny, err);
      return form;
    }));
  }
  const devKey = devices.map((d) => d.id).join(",");
  if (devKey !== pairShown.devices) {
    pairShown.devices = devKey;
    $("pair-card").hidden = false;
    const ul = $("pair-devices");
    ul.replaceChildren(...(devices.length ? devices.map((d) => {
      const li = el("li", null, "row");
      const since = d.created ? `connected ${new Date(d.created * 1000).toLocaleDateString()}` : "";
      const rm = el("button", "Remove");
      rm.type = "button";
      rm.addEventListener("click", async () => {
        if (!window.confirm(`Remove ${d.name}? It will need to connect again.`)) return;
        try { await pairCall("/api/pair/remove", { id: d.id }); } catch (e) { li.append(el("span", e.message, "err small")); }
      });
      li.append(el("span", d.name, "name"), el("span", since, "muted small"), rm);
      return li;
    }) : [el("li", "None yet.", "muted")]));
  }
}

$("key-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const out = $("key-new"), name = $("key-name").value.trim() || "Home Assistant";
  const button = ev.submitter || $("key-form").querySelector("button");
  button.disabled = true;
  out.hidden = false;
  try {
    const r = await pairCall("/api/pair/add", { name });
    const key = el("input", null, "code");
    key.type = "text"; key.readOnly = true; key.value = r.token;
    key.setAttribute("aria-label", `Key for ${r.device.name}`);
    key.addEventListener("focus", () => key.select());
    out.replaceChildren(el("p", `The key for ${r.device.name}. Copy it now; it isn't shown again:`), key,
      el("p", "For Home Assistant: the word Bearer, a space, then this key, in secrets.yaml (see the Home Assistant link above).",
        "muted small"));
    $("key-name").value = "";
    key.focus();
  } catch (e) {
    out.replaceChildren(el("p", e.message, "err small"));
  } finally {
    button.disabled = false;
  }
});

// ---- connections: the radio station and FPP, tested and saved one value at a time (connections.py) ----

const CONN = {
  stream: {
    title: "Radio station", label: "Stream address", placeholder: "https://radio.example.com/stream.mp3",
    help: "The station's own stream address, often ending in .mp3 or .aac. CarolSync listens to it and passes it on, delayed, to your listeners.",
    check: "audio",
  },
  fpp: {
    title: "FPP", label: "FPP's name or IP address", placeholder: "fpp.local",
    help: "The Falcon Player that runs your show. CarolSync sends the faces to its overlay models and opens the faces while the playlist they wait for plays.",
    check: "fpp",
  },
  mqtt: {
    title: "Home Assistant", label: "MQTT broker address", placeholder: "homeassistant.local",
    help: "CarolSync shows up in Home Assistant as a device, with no integration to install: running, faces singing, "
      + "now playing, on time, the face offset and a Restart button. Use the MQTT broker Home Assistant uses, such as "
      + "its Mosquitto add-on, with :port if it isn't 1883. Leave the address empty to turn it off.",
    check: "mqtt",
  },
};
const conn = { data: null, health: null, snap: null, tiles: null, open: null, force: false, restarting: false };

async function connCall(method, url, body) {
  const r = await fetch(url, {
    method, headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (r.status === 401) { window.location.assign("/login"); throw new Error("signed out"); }
  return { status: r.status, body: await r.json().catch(() => ({})) };
}

function shownValue(name, v) {
  if (!v) return name === "mqtt" ? "Off" : "not set";
  if (name !== "stream") return v;
  try { const u = new URL(v); return u.host + u.pathname; } catch (_) { return v; }   // never shows a user:password@
}

const RESTART_TEXT = "A saved change is used after a restart. The faces pause for a few seconds.";

function renderConnections() {          // rebuilt only when the settings change; the status updates in place
  const d = conn.data;
  if (!d) return;
  $("conn-card").hidden = false;
  conn.tiles = {};
  $("conn-tiles").replaceChildren(...Object.entries(CONN).filter(([name]) => d[name]).map(([name, c]) => {
    const it = d[name];
    const tile = el("button", null, "conn-tile");
    tile.type = "button";
    const status = el("span", "", "muted small");
    tile.append(el("span", c.title, "name"), el("span", shownValue(name, it.restart ? it.running : it.value), "value"));
    if (it.restart) tile.append(el("span", `Changed to ${shownValue(name, it.value)}; used after a restart.`, "warn small"));
    else tile.append(status);
    tile.append(el("span", "Change", "edit"));
    tile.addEventListener("click", () => connOpen(name));
    conn.tiles[name] = { tile, status, waiting: it.restart };
    return tile;
  }));
  const waiting = d.stream.restart || d.fpp.restart || (d.mqtt && d.mqtt.restart);
  $("conn-restart").hidden = !waiting;
  if (waiting && !conn.restarting) { $("conn-restart-text").textContent = RESTART_TEXT; $("conn-restart-btn").disabled = false; }
  connHealth();
}

function mqttStatus(t) {
  const m = conn.snap && conn.snap.mqtt, set = conn.data && conn.data.mqtt && conn.data.mqtt.value;
  if (t.waiting) return;
  t.tile.className = "conn-tile" + (!m ? "" : m.connected ? " ok" : " bad");
  t.status.textContent = !set ? "Not set up" : !m ? "Not running" : m.connected ? "Connected; CarolSync is in Home Assistant"
    : (m.error || "Connecting...");
}

function connHealth() {
  if (!conn.tiles || !conn.health) return;
  for (const [name, t] of Object.entries(conn.tiles)) {
    if (name === "mqtt") { mqttStatus(t); continue; }
    const check = conn.health.checks[CONN[name].check];
    if (!check) continue;
    t.tile.className = "conn-tile" + (t.waiting ? "" : check.ok ? " ok" : " bad");
    t.status.textContent = CHECK_TEXT[CONN[name].check](check, conn.snap).replace(/^[^:]+: /, "");
  }
}

async function connLoad() {
  try {
    const { status, body } = await connCall("GET", "/api/connections");
    if (status === 404) return;                                  // an older sidecar, or no editor
    if (status !== 200) { $("conn-err").textContent = body.error || `failed (${status})`; return; }
    conn.data = body;
    $("conn-err").textContent = "";
    renderConnections();
  } catch (e) { if (e.message !== "signed out") $("conn-err").textContent = "No connection to the sidecar."; }
}

function connSay(...nodes) { $("conn-result").replaceChildren(...nodes); }

function connButtons(busy) {
  ["conn-test", "conn-save", "conn-find", "conn-value", "conn-user"].forEach((id) => { $(id).disabled = busy; });
  $("conn-pass").disabled = busy || !!(conn.data && conn.data.mqtt && conn.data.mqtt.password_from_env);
}

function connBody(name) {
  const body = { name, value: $("conn-value").value };
  if (name === "mqtt") { body.username = $("conn-user").value; body.password = $("conn-pass").value; }
  return body;
}

function connOpen(name) {
  const c = CONN[name], it = conn.data[name];
  conn.open = name; conn.force = false;
  $("conn-title").textContent = c.title;
  $("conn-help").textContent = c.help;
  $("conn-label").textContent = c.label;
  $("conn-value").value = it.value || "";
  $("conn-value").placeholder = c.placeholder;
  $("conn-find").hidden = name !== "fpp";
  $("conn-mqtt").hidden = name !== "mqtt";
  if (name === "mqtt") {
    $("conn-user").value = it.username || "";
    $("conn-pass").value = "";
    $("conn-pass").placeholder = it.password_saved ? "Saved; leave empty to keep it" : "";
    $("conn-pass-help").textContent = it.password_from_env ? "The password is MQTT_PASSWORD in .env; change it there."
      : "Kept in the mqtt_password file in CarolSync's config folder, not in config.yaml.";
  }
  $("conn-found").hidden = true;
  $("conn-found").replaceChildren();
  $("conn-save").hidden = !conn.data.writable;
  $("conn-save").textContent = "Save";
  $("conn-restart-now").hidden = true;
  $("conn-test").hidden = false;
  $("conn-cancel").textContent = "Cancel";
  connButtons(false);
  connSay(...(conn.data.writable ? [] : [el("p", `Can't save here: ${conn.data.readonly_reason} Test still works.`, "warn")]));
  $("conn-dialog").showModal();
  $("conn-value").focus();
}

function testResult(name, r) {
  if (!r.ok) return [el("p", r.error, "err")];
  if (name === "mqtt") return [el("p", `Connected to ${r.broker}: the broker takes this user name and password.`, "ok")];
  if (name === "stream") {
    const what = [r.name, r.title ? `Now playing: ${r.title}` : null].filter(Boolean).join(". ");
    return [el("p", `Works${what ? `: ${what}` : ""}.`, "ok")];
  }
  const out = [el("p", `Found ${r.name}, FPP ${r.version}, with ${r.models} overlay model${r.models === 1 ? "" : "s"}.`, "ok")];
  if (r.missing_props.length) out.push(list("Props this FPP has no overlay model for (they stay dark):", r.missing_props, "warn"));
  if (r.missing_playlists.length) out.push(list("Playlists this FPP doesn't have (the faces wait for one):", r.missing_playlists, "warn"));
  return out;
}

async function connTest() {
  const name = conn.open;
  connSay(el("p", name === "stream" ? "Listening to the stream..." : name === "mqtt" ? "Connecting to the broker..."
    : "Asking FPP...", "muted"));
  const { status, body } = await connCall("POST", "/api/connections/test", connBody(name));
  if (status !== 200) { connSay(el("p", body.error || `failed (${status})`, "err")); return null; }
  connSay(...testResult(name, body));
  return body;
}

async function connSave() {
  const name = conn.open;
  connButtons(true);
  try {
    const turningOff = name === "mqtt" && !$("conn-value").value.trim();
    if (!conn.force && !turningOff) {
      const t = await connTest();
      if (!t || conn.open !== name) return;
      const warned = t.ok && name === "fpp" && (t.missing_props.length || t.missing_playlists.length);
      if (!t.ok || warned) {
        conn.force = true;
        $("conn-save").textContent = "Save anyway";
        $("conn-result").append(el("p", t.ok ? "Save anyway if you'll add them in FPP next."
          : "Save anyway if it is only off for now.", "muted small"));
        return;
      }
    }
    const { status, body } = await connCall("PUT", "/api/connections", Object.assign(connBody(name), { base: conn.data.hash }));
    if (conn.open !== name) { await connLoad(); return; }      // closed meanwhile: the tiles still show it
    if (status === 200 && body.saved) {
      connSay(el("p", "Saved. CarolSync uses it after a restart; the faces pause for a few seconds.", "ok"));
      $("conn-save").hidden = true; $("conn-test").hidden = true;
      $("conn-restart-now").hidden = false;
      $("conn-cancel").textContent = "Later";
      await connLoad();
    } else if (status === 200) {
      connSay(el("p", "That is already the setting.", "muted"));
      await connLoad();
    } else if (status === 422) {
      connSay(list("Not saved:", body.errors || [], "err"));
    } else {
      connSay(el("p", body.error || `failed (${status})`, "err"));
      if (status === 409) await connLoad();                  // the next Save uses the file as it is now
    }
  } catch (e) {
    if (e.message !== "signed out") connSay(el("p", "No connection to the sidecar; not saved.", "err"));
  } finally {
    connButtons(false);
  }
}

async function restartNow(say) {
  try {
    const { status, body } = await connCall("POST", "/api/restart", {});
    if (status !== 200) { say(body.error || `failed (${status})`, "err"); return; }
    conn.restarting = true;
    say("Restarting. This page reconnects by itself in a few seconds.", "muted");
  } catch (e) { if (e.message !== "signed out") say("No connection to the sidecar.", "err"); }
}

function bannerSay(msg, cls) {
  $("conn-restart").hidden = false;
  $("conn-restart-text").textContent = msg;
  $("conn-restart-btn").disabled = cls !== "err";
}

function wireConnections() {
  $("conn-form").addEventListener("submit", (ev) => { ev.preventDefault(); if (!$("conn-save").hidden) connSave(); });
  ["conn-value", "conn-user", "conn-pass"].forEach((id) =>
    $(id).addEventListener("input", () => { conn.force = false; $("conn-save").textContent = "Save"; }));
  $("conn-test").addEventListener("click", async () => {
    connButtons(true);
    try { await connTest(); } catch (e) { if (e.message !== "signed out") connSay(el("p", "No connection to the sidecar.", "err")); }
    finally { connButtons(false); }
  });
  $("conn-cancel").addEventListener("click", () => $("conn-dialog").close());
  $("conn-dialog").addEventListener("close", () => { $("conn-test").hidden = false; conn.open = null; });
  $("conn-find").addEventListener("click", async () => {
    const ul = $("conn-found");
    connButtons(true);
    connSay(el("p", "Looking for FPP on this network...", "muted"));
    try {
      const { body } = await connCall("POST", "/api/connections/fpp/find", {});
      const found = body.found || [];
      connSay(...(found.length ? [] : [el("p", notFound(body.searched) + ".", "warn")]));
      ul.replaceChildren(...found.map((f) => {
        const li = el("li"), b = el("button", `${f.name} (${f.host}), FPP ${f.version}`);
        b.type = "button";
        b.addEventListener("click", () => { $("conn-value").value = f.host; ul.hidden = true; connSay(); conn.force = false; });
        li.append(b);
        return li;
      }));
      ul.hidden = !found.length;
    } catch (e) { if (e.message !== "signed out") connSay(el("p", "No connection to the sidecar.", "err")); }
    finally { connButtons(false); }
  });
  $("conn-restart-now").addEventListener("click", () => { $("conn-dialog").close(); $("conn-restart-btn").disabled = true; restartNow(bannerSay); });
  $("conn-restart-btn").addEventListener("click", () => { $("conn-restart-btn").disabled = true; restartNow(bannerSay); });
}

// ---- sign-in: the web password and the access code (auth.py /api/access) ----

async function accessCall(url, body) {
  const r = await fetch(url, {
    method: body === undefined ? "GET" : "POST",
    headers: body === undefined ? { Accept: "application/json" } : { "Content-Type": "application/json", Accept: "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (r.status === 401) { window.location.assign("/login"); throw new Error("signed out"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) { const e = new Error(data.error || `failed (${r.status})`); e.status = r.status; throw e; }
  return data;
}

function say(id, text, cls) {
  const p = $(id);
  p.textContent = text;
  p.className = `small ${cls || ""}`;
}

async function accessLoad() {
  try {
    const a = await accessCall("/api/access");
    $("access-code").value = a.token;
    $("access-new").hidden = a.from_env;
    if (a.from_env) say("access-msg", "This code is CAROLSYNC_TOKEN in .env: change it there, then restart CarolSync.", "muted");
    $("access-card").hidden = false;
  } catch (e) {
    $("access-card").hidden = true;                       // no sign-in on this server (localhost only), or an old one
  }
}

function wireAccess() {
  $("pw-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if ($("pw-new").value !== $("pw-confirm").value) { say("pw-msg", "The two new passwords don't match.", "err"); return; }
    const button = $("pw-form").querySelector("button");
    button.disabled = true;
    try {
      await accessCall("/api/access/password", { current: $("pw-current").value, new: $("pw-new").value });
      $("pw-form").reset();
      say("pw-msg", "Password changed.", "ok");
    } catch (e) {
      say("pw-msg", e.message, "err");
    } finally {
      button.disabled = false;
    }
  });
  $("access-form").addEventListener("submit", (ev) => ev.preventDefault());
  $("access-show").addEventListener("click", () => {
    const shown = $("access-code").type === "text";
    $("access-code").type = shown ? "password" : "text";
    $("access-show").textContent = shown ? "Show" : "Hide";
  });
  $("access-copy").addEventListener("click", async () => {
    const input = $("access-code");
    try {
      await navigator.clipboard.writeText(input.value);   // only on https or localhost
    } catch (_) {
      const type = input.type;
      input.type = "text"; input.select(); document.execCommand("copy"); input.type = type;
    }
    say("access-msg", "Copied.", "ok");
  });
  $("access-new").addEventListener("click", () => { $("access-confirm").hidden = false; $("access-new").disabled = true; });
  $("access-new-no").addEventListener("click", () => { $("access-confirm").hidden = true; $("access-new").disabled = false; });
  $("access-new-yes").addEventListener("click", async () => {
    $("access-new-yes").disabled = true;
    try {
      const r = await accessCall("/api/access/token", {});
      $("access-code").value = r.token;            // stays hidden: Show or Copy when you need it (#64)
      $("access-code").type = "password"; $("access-show").textContent = "Show";
      say("access-msg", "New code saved. Show or Copy it, and give it to the scripts and tools that used the old one.", "ok");
    } catch (e) {
      say("access-msg", e.message, "err");
    } finally {
      $("access-new-yes").disabled = false;
      $("access-confirm").hidden = true;
      $("access-new").disabled = false;
    }
  });
}

function connect() {
  const es = new EventSource("/events");
  es.addEventListener("open", () => {
    $("conn").textContent = "";
    logs.lines = []; $("log").replaceChildren();          // each connection resends the recent lines
    faceLayout.asked = false; faceLayout.map = null;      // a restart may bring new face maps
    conn.restarting = false;
    connLoad();                                           // and new connection settings
  });
  es.addEventListener("log", (e) => logAdd(JSON.parse(e.data).lines));
  es.addEventListener("status", (e) => render(JSON.parse(e.data)));
  es.addEventListener("faces", (e) => { const f = JSON.parse(e.data); renderProps({ props: f.props, director: f.director, px: f.px }); });
  es.addEventListener("error", async () => {
    $("conn").textContent = "reconnecting...";
    $("health").textContent = "No connection";                 // the last status is no longer current
    $("health").className = "pill";
    if (es.readyState !== EventSource.CLOSED) return;     // the browser retries by itself
    // closed for good: signed out, or too many viewers. Find out which, then retry.
    try {
      const r = await fetch("/status", { headers: { Accept: "application/json" } });
      if (r.status === 401) { window.location.assign("/login"); return; }
    } catch (_) { /* server down: keep retrying */ }
    setTimeout(connect, 5000);
  });
}

wireSync();
wireConfig();
wireConnections();
wireLogs();
wireAccess();
accessLoad();
connect();
