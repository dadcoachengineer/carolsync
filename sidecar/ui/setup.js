"use strict";
// The first-run setup wizard (setup_wizard.py does the work; this page asks and shows).

const $ = (id) => document.getElementById(id);
const PREVIEW_PX = 120;
const VOICE_LABELS = { any: "Every part", low: "Low part (male lead)", high: "High part (female lead)" };

const draft = { stream: "", fpp: null, props: [], playlist: "", accents: {} };
const ACCENT_DEFAULT = "#ff0000";                    // most vendor accents (bows, hats) are red; change it here

function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text !== undefined && text !== null) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}

async function api(path, body) {
  const opts = { method: body === undefined ? "GET" : "POST", headers: { Accept: "application/json" } };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const r = await fetch(path, opts);
  if (r.status === 401) { window.location.href = "/login"; throw new Error("Signed out"); }
  let data = null;
  try { data = await r.json(); } catch (_) { /* no body */ }
  if (!r.ok) {
    const err = new Error((data && data.error) || `CarolSync answered ${r.status}`);
    err.problems = (data && data.problems) || [];
    throw err;
  }
  return data;
}

function say(node, text, kind) {
  node.textContent = text || "";
  node.className = `small ${kind || ""}`.trim();
}

// ---- steps ----

const STEPS = [...document.querySelectorAll("#steps li")].map((li) => li.dataset.step);
let reached = 0;

function go(step) {
  const i = STEPS.indexOf(step);
  if (i < 0) return;
  reached = Math.max(reached, i);
  for (const pane of document.querySelectorAll(".pane")) pane.hidden = pane.dataset.pane !== step;
  document.querySelectorAll("#steps li").forEach((li, j) => {
    li.className = j === i ? "now" : j < i ? "done" : "";
    if (j === i) li.setAttribute("aria-current", "step"); else li.removeAttribute("aria-current");
  });
  if (step === "voices") renderVoices();
  if (step === "playlist") renderPlaylists();
  if (step === "done") renderSummary();
  const first = document.querySelector(`.pane[data-pane="${step}"] input, .pane[data-pane="${step}"] select`);
  if (first) first.focus();
}

document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-go]");
  if (b && !b.disabled) go(b.dataset.go);
});

// ---- welcome ----

let streamPort = 8010;                             // CAROLSYNC_STREAM_PORT, from /api/setup

api("/api/setup").then((s) => {
  $("version").textContent = s.version;
  streamPort = s.stream_port || streamPort;
  $("welcome-gpu").textContent = s.gpu
    ? "A graphics card was found: CarolSync will use it to pick out the singing voice."
    : "No graphics card found: CarolSync will use its lighter voice finder, which works best when the vocals are centered in the mix. You can switch later.";
  if (!s.icecast_password) {
    $("welcome-icecast").textContent = "ICECAST_SOURCE_PASSWORD isn't set in .env. Run install.sh (or add it to .env and restart CarolSync) before you finish.";
  }
}).catch(() => {});

// ---- radio ----

$("stream").addEventListener("input", () => { $("radio-next").disabled = true; say($("stream-result"), ""); });
$("stream-test").addEventListener("click", async () => {
  const url = $("stream").value.trim();
  const out = $("stream-result");
  say(out, "Listening...", "muted");
  $("stream-test").disabled = true;
  try {
    const r = await api("/api/setup/stream", { url });
    if (r.ok) {
      draft.stream = url;
      const what = r.title ? `Now playing: ${r.title}` : "Audio is coming through.";
      say(out, r.name ? `${what} (${r.name})` : what, "ok");
      $("radio-next").disabled = false;
    } else {
      say(out, r.error, "err");
    }
  } catch (e) {
    say(out, e.message, "err");
  } finally {
    $("stream-test").disabled = false;
  }
});

// ---- FPP ----

async function useFpp(host) {
  const out = $("fpp-result");
  say(out, `Connecting to ${host}...`, "muted");
  try {
    const info = await api("/api/setup/fpp", { host });
    draft.fpp = info;
    $("fpp-host").value = info.host;
    const models = info.models.length;
    say(out, `Connected to ${info.name} (FPP ${info.version}): ${models} pixel overlay model${models === 1 ? "" : "s"}, ` +
      `${info.playlists.length} playlist${info.playlists.length === 1 ? "" : "s"}.`, "ok");
    $("fpp-next").disabled = false;
    if (draft.props.length) relink();
  } catch (e) {
    say(out, e.message, "err");
    $("fpp-next").disabled = !draft.fpp;
  }
}

$("fpp-use").addEventListener("click", () => { const h = $("fpp-host").value.trim(); if (h) useFpp(h); });
$("fpp-host").addEventListener("keydown", (e) => { if (e.key === "Enter") $("fpp-use").click(); });
function notFound(searched) {                     // Find FPP came back empty: say where it looked
  return `No FPP answered${searched ? ` at ${searched}` : ""}. If FPP is on another network, or has another name, `
    + "type its address";
}

$("fpp-find").addEventListener("click", async () => {
  const list = $("fpp-found");
  list.replaceChildren();
  $("fpp-find").disabled = true;
  say($("fpp-finding"), "Looking on this network (up to a minute)...", "muted");
  try {
    const r = await api("/api/setup/fpp/find", {});
    say($("fpp-finding"), r.found.length ? "Found:" : notFound(r.searched) + " below.", r.found.length ? "muted" : "warn");
    for (const f of r.found) {
      const li = el("li");
      const b = el("button", `${f.name}`);
      b.type = "button";
      b.append(el("span", ` ${f.host}, FPP ${f.version}`, "muted small"));
      b.addEventListener("click", async () => {
        list.querySelectorAll("button").forEach((x) => x.classList.remove("on"));
        await useFpp(f.host);
        if (draft.fpp && draft.fpp.host === f.host) b.classList.add("on");
      });
      li.append(b);
      list.append(li);
    }
  } catch (e) {
    say($("fpp-finding"), e.message, "err");
  } finally {
    $("fpp-find").disabled = false;
  }
});

// ---- props ----

let layoutProps = [];

$("layout").addEventListener("change", async () => {
  const file = $("layout").files[0];
  if (!file) return;
  const out = $("layout-result");
  say(out, `Reading ${file.name}...`, "muted");
  try {
    const r = await api("/api/setup/layout", { xml: await file.text() });
    layoutProps = r.props;
    draft.props = layoutProps.filter((p) => p.usable && p.overlay && p.overlay.fits)
      .map((p) => ({ name: p.name, overlay: p.overlay.name, voice: "any" }));
    matchedByName = draft.props.length > 0;
    renderProps();
  } catch (e) {
    say(out, e.message, "err");
  }
});

function relink() {                                  // FPP changed: match the layout's props again
  const models = (draft.fpp && draft.fpp.models) || [];
  draft.props = draft.props.filter((p) => models.some((m) => m.name === p.overlay));
  renderProps();
}

function chosen(name) { return draft.props.find((p) => p.name === name); }

function preview(p) {
  const canvas = el("canvas");
  canvas.setAttribute("role", "img");
  canvas.setAttribute("aria-label", `${p.name}, resting face`);
  const g = p.grid, cell = PREVIEW_PX / Math.max(g.w, g.h, 1), dpr = window.devicePixelRatio || 1;
  const w = Math.max(1, Math.round(g.w * cell)), h = Math.max(1, Math.round(g.h * cell));
  canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
  canvas.style.width = `${w}px`; canvas.style.height = `${h}px`;
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  drawNodes(ctx, g, cell, Math.max(1, Math.min(cell * 0.42, 6)), bytesOf(p.px));
  return canvas;
}

function overlayPicker(p) {
  const sel = el("select");
  sel.setAttribute("aria-label", `FPP overlay model for ${p.name}`);
  sel.append(new Option("Choose an FPP model", ""));
  const need = p.nodes * 3;
  const usedBy = Object.fromEntries(draft.props.filter((x) => x.name !== p.name && x.overlay).map((x) => [x.overlay, x.name]));
  for (const m of (draft.fpp && draft.fpp.models) || []) {
    const label = m.count < need ? `${m.name} (too small)` : usedBy[m.name] ? `${m.name} (used by ${usedBy[m.name]})` : m.name;
    const o = new Option(label, m.name);
    o.disabled = m.count < need || !!usedBy[m.name];
    o.title = `${m.count} channels from channel ${m.start}`;
    sel.append(o);
  }
  const c = chosen(p.name);
  sel.value = c ? c.overlay : "";
  sel.addEventListener("change", () => {
    const c2 = chosen(p.name);
    if (c2) c2.overlay = sel.value;
    renderProps();
  });
  return sel;
}

let matchedByName = false;                        // did any prop find its FPP model by name on upload?

function layoutSummary() {                         // the line above the props, kept in step with the ticks (#66)
  const usable = layoutProps.filter((p) => p.usable).length, n = draft.props.length;
  let text = `${usable} of ${layoutProps.length} prop${layoutProps.length === 1 ? "" : "s"} with faces can sing.`;
  if (usable && !n) {
    text += matchedByName ? " None is ticked: tick each prop that sings."
      : " None has an FPP overlay model with the same name, so none is ticked yet: tick each prop that sings, then pick its FPP model.";
  } else if (n) {
    text += ` ${n} ticked.`;
  }
  say($("layout-result"), text, usable && n ? "ok" : "warn");
}

function renderProps() {
  if (layoutProps.length) layoutSummary();
  const box = $("props");
  box.replaceChildren();
  for (const p of layoutProps) {
    const card = el("figure", null, `prop${p.usable ? "" : " off"}`);
    if (p.usable) card.append(preview(p));
    const cap = el("figcaption");
    const tick = el("input");
    tick.type = "checkbox";
    tick.id = `prop-${layoutProps.indexOf(p)}`;
    tick.disabled = !p.usable;
    tick.checked = !!chosen(p.name);
    tick.addEventListener("change", () => {
      if (tick.checked) draft.props.push({ name: p.name, overlay: p.overlay && p.overlay.fits ? p.overlay.name : "", voice: "any" });
      else draft.props = draft.props.filter((x) => x.name !== p.name);
      renderProps();
    });
    const label = el("label", p.name);
    label.htmlFor = tick.id;
    const head = el("div", null, "check");
    if (p.usable) head.append(tick);
    head.append(label);
    cap.append(head);
    if (p.usable) {
      cap.append(el("span", `${p.nodes} lights`, "muted small"));
      if (chosen(p.name)) {
        const sel = overlayPicker(p);
        sel.id = `overlay-${layoutProps.indexOf(p)}`;
        const l = el("label", "Lit through FPP model", "muted small");
        l.htmlFor = sel.id;
        cap.append(l, sel);
      }
      const c = chosen(p.name);
      if (!p.overlay && !(c && c.overlay)) {
        cap.append(el("span", c ? "No FPP model has this name: pick the one that lights it."
          : "No FPP model has this name. Tick it to pick one, or add one in FPP (Input/Output Setup > Pixel Overlay Models).", "warn small"));
      }
      else if (p.overlay && !p.overlay.fits) cap.append(el("span", `FPP model ${p.overlay.name} is smaller than this prop. Make it match the prop in xLights.`, "warn small"));
    } else {
      cap.append(el("span", p.reason || "Can't be used.", "muted small"));
    }
    card.append(cap);
    box.append(card);
  }
  renderAccents();
  const used = draft.props.map((p) => p.overlay).filter(Boolean);
  const dup = used.length !== new Set(used).size;
  $("props-next").disabled = !draft.props.length || draft.props.some((p) => !p.overlay) || dup;
  if (dup) say($("layout-result"), "Two props use the same FPP model. Give each its own.", "err");
}

// Accents (a bow, a hat): one color per name, as faces.colors.accents keeps them; Off leaves one dark.
// The importer already leaves out submodels made only of face parts, so what is listed here is lit by default.
function renderAccents() {
  const names = [...new Set(draft.props.flatMap((c) => (layoutProps.find((p) => p.name === c.name) || {}).accents || []))].sort();
  const box = $("accents");
  box.hidden = !names.length;
  const list = $("accent-list");
  list.replaceChildren();
  for (const name of names) {
    if (!(name in draft.accents)) draft.accents[name] = ACCENT_DEFAULT;
    const i = names.indexOf(name);
    const lit = el("input");
    lit.type = "checkbox"; lit.id = `accent-lit-${i}`; lit.checked = draft.accents[name] !== null;
    const color = el("input");
    color.type = "color"; color.id = `accent-${i}`;
    color.value = draft.accents[name] || ACCENT_DEFAULT;
    color.disabled = !lit.checked;
    color.setAttribute("aria-label", `${name} color`);
    lit.addEventListener("change", () => {
      color.disabled = !lit.checked;
      draft.accents[name] = lit.checked ? color.value : null;
    });
    color.addEventListener("input", () => { draft.accents[name] = color.value; });
    const label = el("label", `${name}: lit`);
    label.htmlFor = lit.id;
    const row = el("div", null, "row");
    row.append(lit, label, color);
    list.append(row);
  }
}

// ---- voices ----

function renderVoices() {
  const box = $("voices");
  box.replaceChildren();
  for (const p of draft.props) {
    const row = el("div", null, "row");
    const sel = el("select");
    sel.setAttribute("aria-label", `Voice for ${p.name}`);
    for (const [v, text] of Object.entries(VOICE_LABELS)) sel.append(new Option(text, v));
    sel.value = p.voice;
    sel.addEventListener("change", () => { p.voice = sel.value; voiceNote(); });
    row.append(el("span", p.name, "name"), sel);
    box.append(row);
  }
  voiceNote();
}

function voiceNote() {                               // the split needs both parts, or it stays off
  const low = draft.props.some((p) => p.voice === "low"), high = draft.props.some((p) => p.voice === "high");
  $("voices-note").textContent = low === high ? ""
    : `No prop has the ${low ? "high" : "low"} part, so every prop will still sing everything. Give at least one prop the ${low ? "high" : "low"} part to split the duet.`;
}

// ---- playlist ----

function renderPlaylists() {
  const sel = $("playlist");
  const lists = (draft.fpp && draft.fpp.playlists) || [];
  sel.replaceChildren(new Option(lists.length ? "Choose a playlist" : "No playlists in FPP yet", ""));
  for (const name of lists) sel.append(new Option(name, name));
  sel.value = lists.includes(draft.playlist) ? draft.playlist : "";
  $("playlist-next").disabled = !sel.value;
}

$("playlist").addEventListener("change", () => {
  draft.playlist = $("playlist").value;
  $("playlist-next").disabled = !draft.playlist;
});
$("playlist-refresh").addEventListener("click", async () => {
  if (!draft.fpp) return;
  try {
    draft.fpp = await api("/api/setup/fpp", { host: draft.fpp.host });
    relink();
  } catch (_) { /* keep the old list */ }
  renderPlaylists();
});

// ---- finish ----

function renderSummary() {
  const dl = $("summary");
  dl.replaceChildren();
  const add = (k, v) => { const d = el("div"); d.append(el("dt", k), el("dd", v)); dl.append(d); };
  add("Radio stream", draft.stream);
  add("FPP", draft.fpp ? draft.fpp.host : "-");
  const part = { any: "every part", low: "low part", high: "high part" };
  add("Singing props", draft.props.map((p) => `${p.name} (${part[p.voice]}, FPP model ${p.overlay})`).join("\n"));
  add("Playlist", draft.playlist || "-");
  const acc = Object.entries(usedAccents()).map(([n, c]) => `${n} ${c}`);
  if (acc.length) add("Accent colors", acc.join("\n"));
  $("finish-result").replaceChildren();
}

$("finish").addEventListener("click", async () => {
  const out = $("finish-result");
  out.replaceChildren(el("p", "Saving...", "muted"));
  $("finish").disabled = true;
  try {
    const r = await api("/api/setup/finish", {
      stream: draft.stream, playlist: draft.playlist,
      props: draft.props.map(({ name, overlay, voice }) => ({ name, overlay, voice })),
      accents: usedAccents(),
    });
    const box = [el("p", "Saved. CarolSync is starting.", "ok"), nextSteps()];
    box.push(el("p", "This browser stays signed in. Other browsers and phones sign in with the password you chose. "
      + "Scripts and tools use the access code on the dashboard's Sign-in card.", "muted small"));
    const go = el("button", "Starting...");
    go.type = "button";
    go.className = "primary";
    go.disabled = true;
    go.addEventListener("click", () => { window.location.href = "/"; });
    const row = el("div", null, "row");
    row.append(go);
    box.push(row);
    waitForStart(() => { go.disabled = false; go.textContent = "Open the dashboard"; });
    out.replaceChildren(...box);
    $("finish-nav").hidden = true;
  } catch (e) {
    const box = [el("p", e.message, "err")];
    if (e.problems && e.problems.length) {
      const ul = el("ul");
      for (const m of e.problems) ul.append(el("li", m));
      box.push(ul);
    }
    out.replaceChildren(...box);
    $("finish").disabled = false;
  }
});

function usedAccents() {                           // only the accents of props still ticked
  const names = new Set(draft.props.flatMap((c) => (layoutProps.find((p) => p.name === c.name) || {}).accents || []));
  return Object.fromEntries(Object.entries(draft.accents).filter(([n, c]) => names.has(n) && c));
}

function nextSteps() {                             // what FPP needs, which the wizard doesn't change
  const box = el("div");
  const stream = `http://${window.location.hostname}:${streamPort}/carolsync.mp3`;
  box.append(el("strong", "Then, in FPP:"));
  const ol = el("ol");
  const li1 = el("li", "Install the After Hours Music plugin from the Plugin Manager if it isn't there, and set its stream to ");
  li1.append(el("code", stream), ".");
  const li2 = el("li", `Make sure the playlist ${draft.playlist} starts After Hours: the faces move only while it plays.`);
  const li3 = el("li", "Play it, watch a prop, and line the mouths up with the sound on the dashboard's Sync card (docs/calibration.md).");
  ol.append(li1, li2, li3);
  box.append(ol);
  return box;
}

function waitForStart(ready) {                     // /healthz is open; only setup mode answers setup: true
  const started = Date.now();
  const tick = async () => {
    try {
      const r = await fetch("/healthz", { headers: { Accept: "application/json" } });
      const body = await r.json();
      if (!body.setup) { ready(); return; }
    } catch (_) { /* restarting */ }
    if (Date.now() - started < 120000) setTimeout(tick, 1500);
    else $("finish-result").append(el("p", "CarolSync hasn't come back yet. Check its log: docker compose logs sidecar", "warn"));
  };
  setTimeout(tick, 2000);
}

go("welcome");
