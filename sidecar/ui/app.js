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

const CHECK_TEXT = {
  audio: (c) => `Audio: last read ${age(c.last_in_age_s)}, last sent ${age(c.last_out_age_s)}`,
  analyzer: (c) => `Analyzer: ${c.ok ? "running" : "stopped"}${c.mode ? ` (${c.mode})` : ""}`,
  fpp: (c) => c.gate_open === false ? "FPP: gate closed, faces idle"
    : `FPP: last write ${age(c.last_write_age_s)}`,
};

function renderHealth(h) {
  const pill = $("health");
  pill.textContent = h.ok ? "Healthy" : "Unhealthy";
  pill.className = "pill " + (h.ok ? "ok" : "bad");
  const ul = $("checks");
  ul.replaceChildren(...Object.entries(h.checks).map(([name, c]) =>
    el("li", (CHECK_TEXT[name] || ((x) => name))(c), c.ok ? "ok" : "bad")));
}

function renderTitle(s) {
  const np = s.now_playing || {};
  $("title").textContent = np.title || "Nothing yet";
  $("title-since").textContent = np.since ? `since ${new Date(np.since * 1000).toLocaleTimeString()}` : "";
  const g = s.gate;
  $("gate").textContent = !g ? "" : !g.enabled ? "Gate off: faces always on"
    : `Gate ${g.open ? "open" : "closed"} (playlists: ${(g.playlists || []).join(", ") || "none"})`;
}

function renderStats(s) {
  const w = (s.faces || {}).window || {}, f = s.faces || {}, a = s.analysis || {}, p = s.fpp || {};
  const rows = [
    ["Mode", s.mode || "-"],
    ["Hit rate (this minute)", num(w.hit_pct, 1, "%")],
    ["Face updates", num(f.updates)],
    ["Skipped", num(f.skipped)],
    ["Backlog", num(a.backlog_s, 2, " s")],
    ["Compute / block", num(a.compute_s, 2, " s")],
    ["FPP write p50 / p95", p.write_ms_p50 === undefined ? "-" : `${num(p.write_ms_p50)} / ${num(p.write_ms_p95)} ms`],
    ["FPP errors", num(p.errors)],
    ["Relocks", num(s.relocks)],
    ["Title changes", num((s.now_playing || {}).changes)],
    ["Uptime", duration(s.uptime_s)],
  ];
  $("stats").replaceChildren(...rows.map(([k, v]) => {
    const d = el("div");
    d.append(el("dt", k), el("dd", v));
    return d;
  }));
}

// ---- face preview: a neutral face per prop, the same inputs the rig in faces.py gets ----
// The real prop's mouth is a fixed set of pixels per shape; openness changes its brightness, not its
// size, with a floor for the closed shapes so a mouth still shows. The preview does the same.

const SVG = "http://www.w3.org/2000/svg";
const ellipse = (rx, ry) => `M${50 - rx} 68 a${rx} ${ry} 0 1 0 ${2 * rx} 0 a${rx} ${ry} 0 1 0 ${-2 * rx} 0 z`;
const MOUTHS = {                                   // the Papagayo set, as in faces.SHAPES
  AI: ellipse(18, 12),
  E: ellipse(20, 6),
  etc: ellipse(13, 7),
  FV: "M33 65 h34 v6 h-34 z",
  L: "M35 62 h30 v9 a7 7 0 0 1 -7 7 h-16 a7 7 0 0 1 -7 -7 z",
  MBP: "M33 67 h34 v3 h-34 z",
  O: ellipse(11, 11),
  U: ellipse(6, 6),
  WQ: ellipse(7, 10),
  rest: "M35 65 q15 9 30 0 q-15 5 -30 0 z",
};
const CLOSED = ["rest", "MBP"];
const faceTiles = new Map();

function svgEl(tag, attrs) {
  const e = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  return e;
}

function faceTile(name) {
  const svg = svgEl("svg", { viewBox: "0 0 100 100", role: "img" });
  const parts = {
    outline: svgEl("circle", { cx: 50, cy: 50, r: 45, class: "outline" }),
    eyes: svgEl("path", { class: "eye" }),
    mouth: svgEl("path", { class: "mouth" }),
  };
  svg.append(parts.outline, parts.eyes, parts.mouth);
  const fig = el("figure");
  const label = el("span", "", "muted small");
  const cap = el("figcaption", name);
  cap.append(el("br"), label);
  fig.append(svg, cap);
  return { fig, svg, label, ...parts };
}

function mouthLevel(shape, openness) {
  const k = 0.25 + 0.75 * Math.max(0, Math.min(1, openness || 0));
  return CLOSED.includes(shape) ? Math.max(k, 0.6) : k;
}

function drawFace(tile, name, p) {
  if (!p) {
    tile.fig.className = "dark";
    tile.label.textContent = "waiting for audio";
    tile.svg.setAttribute("aria-label", `${name}: waiting for audio`);
    tile.eyes.setAttribute("d", "");
    tile.mouth.setAttribute("d", MOUTHS.rest);
    tile.mouth.style.opacity = 0.3;
    return;
  }
  const shape = MOUTHS[p.shape] ? p.shape : "rest";
  tile.fig.className = p.lit ? "" : "dark";
  tile.outline.style.opacity = Math.max(0, Math.min(1, p.outline_k ?? 1));
  tile.eyes.setAttribute("d", p.eyes_closed ? "M27 38 h14 M59 38 h14"
    : "M28 38 a6 6 0 1 0 12 0 a6 6 0 1 0 -12 0 M60 38 a6 6 0 1 0 12 0 a6 6 0 1 0 -12 0");
  tile.mouth.setAttribute("d", MOUTHS[shape]);
  tile.mouth.style.opacity = mouthLevel(shape, p.openness);
  tile.label.textContent = p.lit ? `${shape} ${Math.round((p.openness || 0) * 100)}%` : `${shape} (dark)`;
  tile.svg.setAttribute("aria-label", `${name}: ${shape}, ${p.eyes_closed ? "eyes closed" : "eyes open"}`);
}

function renderFaces(props) {
  const entries = Object.entries(props || {});
  const box = $("faces");
  if (entries.map(([n]) => n).join("\n") !== [...faceTiles.keys()].join("\n")) {
    faceTiles.clear();                             // prop list changed (first event, or a restart)
    for (const [name] of entries) faceTiles.set(name, faceTile(name));
    box.replaceChildren(...[...faceTiles.values()].map((t) => t.fig));
  }
  for (const [name, p] of entries) drawFace(faceTiles.get(name), name, p);
}

function renderProps(s) {
  renderFaces(s.props);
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

function render(msg) {
  const s = msg.status;
  $("version").textContent = s.version || "";
  $("signout").hidden = !msg.auth;
  renderHealth(msg.health);
  renderTitle(s);
  renderStats(s);
  renderProps(s);
}

function connect() {
  const es = new EventSource("/events");
  es.addEventListener("open", () => { $("conn").textContent = ""; });
  es.addEventListener("status", (e) => render(JSON.parse(e.data)));
  es.addEventListener("faces", (e) => { const f = JSON.parse(e.data); renderProps({ props: f.props, director: f.director }); });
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

connect();
