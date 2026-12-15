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

function renderProps(s) {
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
