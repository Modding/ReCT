"use strict";

const DISCLAIMER = "ReCT ist ein unabhängiges Community-Projekt und steht in keiner Verbindung zur RCT Power GmbH.";
const OFFLINE_S = 600;
const LIVE_VIEWS = ["live", "history", "details"];

const app = document.getElementById("app");
const state = {
  config: { allow_registration: false },
  me: null,
  sn: null,
  view: "live",
  menuOpen: false,
  snap: null,
  snapAt: 0,
  source: null,
  day: localDate(new Date()),
  month: localDate(new Date()).slice(0, 7),
  detailsFilter: "",
};

const F0 = new Intl.NumberFormat("de-DE", { maximumFractionDigits: 0 });
const F1 = new Intl.NumberFormat("de-DE", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const F2 = new Intl.NumberFormat("de-DE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

// ---------------------------------------------------------------- helpers

function localDate(d) {
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

const kw = (w) => (w == null ? "–" : F2.format(Math.abs(w) / 1000));
const kwh = (wh) => (wh == null ? "–" : F1.format(wh / 1000));

function ago(seconds) {
  if (seconds == null) return "nie";
  if (seconds < 60) return `vor ${Math.max(0, Math.round(seconds))} s`;
  if (seconds < 3600) return `vor ${Math.round(seconds / 60)} min`;
  if (seconds < 86400) return `vor ${Math.round(seconds / 3600)} h`;
  return `vor ${Math.round(seconds / 86400)} Tagen`;
}

function content() {
  return document.getElementById("content");
}

let toastTimer = null;
function toast(message) {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), 4000);
}

async function api(path, { method = "GET", body } = {}) {
  const options = { method, credentials: "same-origin", headers: {} };
  if (method === "POST") {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body ?? {});
  }
  const res = await fetch(path, options);
  let data = null;
  try {
    data = await res.json();
  } catch {
    // no JSON body
  }
  if (res.status === 401 && path !== "/api/login") {
    state.me = null;
    renderLogin();
    throw new Error("Bitte erneut anmelden");
  }
  if (!res.ok) throw new Error((data && data.error) || `Fehler ${res.status}`);
  return data;
}

// ---------------------------------------------------------------- start

async function boot() {
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
  try {
    state.config = await api("/api/config");
  } catch {
    // keep defaults
  }
  try {
    await loadMe();
  } catch {
    // renderLogin() already shown on 401
  }
}

async function loadMe() {
  state.me = await api("/api/me");
  const sns = state.me.inverters.map((i) => i.sn);
  const saved = localStorage.getItem("rect.sn");
  state.sn = sns.includes(state.sn) ? state.sn : sns.includes(saved) ? saved : sns[0] || null;
  setView(LIVE_VIEWS.includes(state.view) ? state.view : "live");
}

function setView(view) {
  state.view = view;
  state.menuOpen = false;
  render();
  if (view === "live" && state.sn && !document.hidden) openStream();
  else closeStream();
}

// ---------------------------------------------------------------- live stream

function openStream() {
  if (state.source && state.source.sn === state.sn) return;
  closeStream();
  const source = new EventSource(`/api/inverters/${encodeURIComponent(state.sn)}/stream`);
  source.sn = state.sn;
  source.onmessage = (event) => {
    state.snap = JSON.parse(event.data);
    state.snapAt = Date.now();
    if (state.view === "live") renderLive();
  };
  state.source = source;
}

function closeStream() {
  if (state.source) state.source.close();
  state.source = null;
}

document.addEventListener("visibilitychange", () => {
  if (!state.me) return;
  if (document.hidden) closeStream();
  else if (state.view === "live" && state.sn) openStream();
});

// ---------------------------------------------------------------- login

function renderLogin(mode = "login") {
  closeStream();
  const isLogin = mode === "login";
  app.innerHTML = `
    <div class="login">
      <section class="card login-card">
        <img src="/assets/icons/icon.svg" alt="" class="login-logo">
        <h1>ReCT</h1>
        <p class="muted">Live-Werte und Verlauf deiner PV-Anlage</p>
        <form data-form="${mode}">
          <label>Benutzername<input name="username" autocomplete="username" required></label>
          <label>Passwort<input name="password" type="password" required
            autocomplete="${isLogin ? "current-password" : "new-password"}" minlength="${isLogin ? 1 : 8}"></label>
          <button class="btn primary" type="submit">${isLogin ? "Anmelden" : "Konto erstellen"}</button>
        </form>
        ${state.config.allow_registration
          ? `<button class="link" data-action="${isLogin ? "show-register" : "show-login"}">${isLogin ? "Neues Konto erstellen" : "Zurück zur Anmeldung"}</button>`
          : ""}
        <p class="disclaimer">${DISCLAIMER}</p>
      </section>
    </div>`;
}

// ---------------------------------------------------------------- shell

const ICON_MENU = `<svg viewBox="0 0 24 24" class="ico-24"><path d="M4 7h16M4 12h16M4 17h16"/></svg>`;

function render() {
  const inverters = state.me.inverters;
  const current = inverters.find((i) => i.sn === state.sn);
  const title =
    inverters.length > 1
      ? `<select class="inv-select" data-change="select-inverter" aria-label="Anlage">${inverters
          .map((i) => `<option value="${esc(i.sn)}"${i.sn === state.sn ? " selected" : ""}>${esc(i.name || i.sn)}</option>`)
          .join("")}</select>`
      : esc(current ? current.name || current.sn : "ReCT");
  const tab = (view, label) =>
    `<button class="tab${state.view === view ? " active" : ""}" data-action="view" data-view="${view}">${label}</button>`;
  const item = (view, label) => `<button class="menu-item" data-action="view" data-view="${view}">${label}</button>`;
  app.innerHTML = `
    <header class="bar">
      <img src="/assets/icons/icon.svg" class="bar-logo" alt="">
      <div class="bar-title">${title}</div>
      <button class="icon-btn" data-action="menu" aria-label="Menü" aria-expanded="${state.menuOpen}">${ICON_MENU}</button>
    </header>
    ${state.menuOpen
      ? `<nav class="menu">
          ${state.sn ? item("live", "Live") : ""}
          ${item("pair", "Anlage hinzufügen")}
          ${state.sn ? item("share", "Anlage teilen") : ""}
          ${item("password", "Passwort ändern")}
          ${state.me.is_admin ? item("admin", "Verwaltung") : ""}
          <button class="menu-item" data-action="logout">Abmelden (${esc(state.me.username)})</button>
        </nav>`
      : ""}
    ${state.sn && LIVE_VIEWS.includes(state.view)
      ? `<nav class="tabs">${tab("live", "Live")}${tab("history", "Verlauf")}${tab("details", "Details")}</nav>`
      : ""}
    <main id="content" class="content"></main>
    <footer class="disclaimer">${DISCLAIMER}</footer>`;
  renderView();
}

function renderView() {
  const views = {
    live: renderLive,
    history: renderHistory,
    details: renderDetails,
    pair: renderPair,
    share: renderShare,
    password: renderPassword,
    admin: renderAdmin,
  };
  if (!state.sn && LIVE_VIEWS.includes(state.view)) return renderEmpty();
  Promise.resolve(views[state.view]()).catch((err) => toast(err.message));
}

function renderEmpty() {
  content().innerHTML = `
    <section class="card center">
      <h2>Noch keine Anlage</h2>
      <p class="muted">Füge deine Anlage mit ihren Seriennummern hinzu${state.me.is_admin ? " oder weise sie dir in der Verwaltung zu" : ""}.</p>
      <button class="btn primary" data-action="view" data-view="pair">Anlage hinzufügen</button>
      ${state.me.is_admin ? `<button class="btn" data-action="view" data-view="admin">Verwaltung</button>` : ""}
    </section>`;
}

// ---------------------------------------------------------------- live view

const C = 150;
const R = 105;
const ANGLE = { pv: 210, grid: 330, bat: 90, ext: 30 };

function pos(angle) {
  const rad = (angle * Math.PI) / 180;
  return [C + R * Math.cos(rad), C + R * Math.sin(rad)];
}

function pathBetween(from, to) {
  const [x1, y1] = pos(ANGLE[from]);
  if (to === "house") return `M${x1} ${y1} L${C} ${C}`;
  const [x2, y2] = pos(ANGLE[to]);
  const delta = ((ANGLE[to] - ANGLE[from] + 540) % 360) - 180;
  return `M${x1} ${y1} A${R} ${R} 0 0 ${delta > 0 ? 1 : 0} ${x2} ${y2}`;
}

// Splits the measured powers into source -> sink flows for the animation.
function computeFlows(p, hasBattery, hasExt) {
  const supply = {
    pv: Math.max(p.pv || 0, 0),
    ext: hasExt ? Math.max(p.ext || 0, 0) : 0,
    bat: hasBattery ? Math.max(p.battery || 0, 0) : 0,
    grid: Math.max(p.grid || 0, 0),
  };
  const demand = {
    house: Math.max(p.house || 0, 0),
    bat: hasBattery ? Math.max(-(p.battery || 0), 0) : 0,
    grid: Math.max(-(p.grid || 0), 0),
  };
  const order = [
    ["pv", ["house", "bat", "grid"]],
    ["ext", ["house", "bat", "grid"]],
    ["bat", ["house", "grid"]],
    ["grid", ["house", "bat"]],
  ];
  const flows = [];
  for (const [source, sinks] of order) {
    for (const sink of sinks) {
      const amount = Math.min(supply[source], demand[sink]);
      if (amount > 20) flows.push([source, sink]);
      supply[source] -= amount;
      demand[sink] -= amount;
    }
  }
  return flows;
}

const ICONS = {
  pv: `<path d="M-12 6 L-8 -6 H12 L8 6 Z M-10 0 H10 M-2 -6 L-4 6 M5 -6 L3 6"/>`,
  house: `<path d="M-11 1 L0 -9 L11 1 M-8 -1 V10 H8 V-1 M-2 10 V4 H2 V10"/>`,
  grid: `<path d="M-7 11 L-2 -10 H2 L7 11 M-11 -5 H11 M-9 1 H9 M-4 -5 L5 1 M4 -5 L-5 1"/>`,
  ext: `<path d="M-4 -10 V-4 M4 -10 V-4 M-8 -4 H8 V0 A8 8 0 0 1 -8 0 Z M0 8 V12"/>`,
};

function batteryIcon(soc) {
  const level = Math.max(0, Math.min(100, soc ?? 0));
  return `<rect x="-11" y="1" width="20" height="11" rx="2"/><path d="M11 4.5 V8.5"/>
    <rect x="-9" y="3" width="${(16 * level) / 100}" height="7" class="bat-fill"/>`;
}

function node(kind, value, extra = "") {
  const [x, y] = kind === "house" ? [C, C] : pos(ANGLE[kind]);
  return `
    <g class="node node-${kind}" transform="translate(${x} ${y})">
      <circle r="27" class="node-bg"/>
      <g class="ico">${extra || ICONS[kind]}</g>
    </g>
    <text x="${x}" y="${y + 44}" class="node-value">${kw(value)}</text>
    <text x="${x}" y="${y + 56}" class="node-unit">kW</text>`;
}

function flowSvg(s) {
  const p = s.power;
  const kinds = ["pv", "grid", ...(s.has_battery ? ["bat"] : []), ...(s.has_ext ? ["ext"] : [])];
  const spokes = kinds.map((k) => `<path d="${pathBetween(k, "house")}" class="spoke"/>`).join("");
  const flows = s.online
    ? computeFlows(p, s.has_battery, s.has_ext)
        .map(([from, to]) => `<path d="${pathBetween(from, to)}" class="stream stream-${from}"/>`)
        .join("")
    : "";
  const soc = p.soc;
  return `
    <svg viewBox="0 0 300 320" class="flow" role="img" aria-label="Energiefluss">
      <circle cx="${C}" cy="${C}" r="${R}" class="ring"/>
      ${spokes}
      ${flows}
      <text x="${C}" y="${C - 58}" class="brand-mark">ReCT</text>
      ${node("pv", p.pv)}
      ${node("grid", p.grid)}
      ${s.has_ext ? node("ext", p.ext) : ""}
      ${s.has_battery
        ? node("bat", p.battery, `<text y="-7" class="soc">${soc == null ? "–" : F0.format(soc)} %</text>${batteryIcon(soc)}`)
        : ""}
      ${node("house", p.house)}
    </svg>`;
}

function statusRows(s) {
  if (!s.online) return [["Anlage", ["OFFLINE", "warn"]]];
  const p = s.power;
  const grid = p.grid || 0;
  const imported = Math.max(grid, 0);
  const house = Math.max(p.house || 0, 0);
  const rows = [
    ["Erzeugung", (p.pv || 0) > 20 ? ["ERZEUGUNG", "ok"] : ["KEINE", "idle"]],
    ["Verbrauch", imported < 50 ? ["UNABHÄNGIG", "ok"] : imported < house - 50 ? ["TEILWEISE NETZ", "warn"] : ["NETZBEZUG", "warn"]],
    ["Netz", Math.abs(grid) < 50 ? ["UNABHÄNGIG", "ok"] : grid > 0 ? ["BEZUG", "warn"] : ["EINSPEISUNG", "ok"]],
  ];
  if (s.has_battery) {
    const b = p.battery || 0;
    rows.push(["Batterie", b < -20 ? ["LADUNG", "ok"] : b > 20 ? ["ENTLADUNG", "warn"] : ["STANDBY", "idle"]]);
  }
  if (s.has_ext) rows.push(["Extern (S0)", (p.ext || 0) > 20 ? ["AKTIV", "ok"] : ["KEINE", "idle"]]);
  return rows;
}

function devicesCard(s) {
  if (!s.online || !s.devices || !s.devices.length) return "";
  const battery = (w) => (w == null ? "–" : `${kw(w)} kW ${w > 20 ? "↓" : w < -20 ? "↑" : ""}`);
  return `
    <section class="card">
      <h2>Geräte</h2>
      <table class="list devices">
        <tr><th></th><th>PV</th>${s.has_battery ? "<th>Batterie</th><th>SOC</th>" : ""}</tr>
        ${s.devices
          .map(
            (d) => `<tr>
              <td><strong>${esc(d.name || d.sn)}</strong><br><small class="muted">${d.role === "master" ? "Master" : "Slave"}</small></td>
              <td class="num">${kw(d.pv)} kW</td>
              ${s.has_battery ? `<td class="num">${battery(d.battery)}</td><td class="num">${d.soc == null ? "–" : F0.format(d.soc)} %</td>` : ""}
            </tr>`
          )
          .join("")}
      </table>
      ${s.has_battery ? `<p class="hint muted">Batterie: ↓ entlädt, ↑ lädt.</p>` : ""}
    </section>`;
}

function todayCard(s) {
  const t = s.today;
  const autarky = t.house_wh > 0 ? Math.max(0, Math.min(100, 100 * (1 - t.import_wh / t.house_wh))) : null;
  const tiles = [
    ["Erzeugung", kwh(t.pv_wh), "kWh"],
    ...(s.has_ext ? [["Extern (S0)", kwh(t.ext_wh), "kWh"]] : []),
    ["Verbrauch", kwh(t.house_wh), "kWh"],
    ["Netzbezug", kwh(t.import_wh), "kWh"],
    ["Einspeisung", kwh(t.export_wh), "kWh"],
    ...(s.has_battery ? [["Batterie geladen", kwh(t.charge_wh), "kWh"], ["Batterie entladen", kwh(t.discharge_wh), "kWh"]] : []),
    ["Autarkie", autarky == null ? "–" : F0.format(autarky), "%"],
  ];
  return `
    <section class="card">
      <h2>Heute</h2>
      <div class="tiles">${tiles
        .map(([label, value, unit]) => `<div class="tile"><span class="tile-label">${label}</span><span class="tile-value">${value} <small>${unit}</small></span></div>`)
        .join("")}</div>
    </section>`;
}

function banners(s) {
  let out = "";
  if (!s.online) out += `<div class="banner warn">Anlage offline. Letzte Daten ${ago(currentAge())}.</div>`;
  if (s.faults.length) {
    const list = s.faults.map((f) => `Feld ${f.field} Bit ${f.bit}`).join(", ");
    out += `<div class="banner danger">Fehler gemeldet: ${esc(list)}</div>`;
  }
  return out;
}

function currentAge() {
  if (!state.snap || state.snap.age_s == null) return null;
  return state.snap.age_s + (Date.now() - state.snapAt) / 1000;
}

function renderLive() {
  const c = content();
  if (!c) return;
  const s = state.snap;
  if (!s || s.sn !== state.sn) {
    c.innerHTML = `<section class="card center muted">Warte auf Daten …</section>`;
    return;
  }
  c.innerHTML = `
    ${banners(s)}
    <section class="card">
      <h2 class="flow-title">Energiefluss</h2>
      ${flowSvg(s)}
      <table class="status">${statusRows(s)
        .map(([label, [text, cls]]) => `<tr><td>${label}</td><td><span class="badge ${cls}">${text}</span></td></tr>`)
        .join("")}</table>
      <p class="age muted" id="age"></p>
    </section>
    ${devicesCard(s)}
    ${todayCard(s)}`;
  updateAge();
}

function updateAge() {
  const el = document.getElementById("age");
  if (!el || !state.snap) return;
  const age = currentAge();
  el.textContent = `Stand: ${ago(age)}`;
  if (state.snap.online && age != null && age > OFFLINE_S) {
    state.snap.online = false;
    renderLive();
  }
}
setInterval(updateAge, 1000);

// ---------------------------------------------------------------- history

const CW = 360;
const CH = 210;
const PAD = { l: 34, r: 30, t: 10, b: 22 };

function niceTicks(min, max, count = 4) {
  if (max - min < 1e-9) max = min + 1;
  const raw = (max - min) / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const n = raw / mag;
  const step = (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * mag;
  const ticks = [];
  for (let v = Math.floor(min / step) * step; v <= max + step * 1e-6; v += step) ticks.push(Number(v.toFixed(6)));
  return ticks;
}

function dayChart(data) {
  const idx = Object.fromEntries(data.fields.map((f, i) => [f, i]));
  const rows = data.rows;
  if (!rows.length) return `<p class="muted center">Keine Daten für diesen Tag.</p>`;
  const get = (r, f) => r[idx[f]];
  const sum = (...values) => (values.every((v) => v == null) ? null : values.reduce((a, v) => a + (v || 0), 0));
  const diff = (a, b) => (a == null && b == null ? null : (a || 0) - (b || 0));
  const hasExt = rows.some((r) => get(r, "ext") > 0);
  const hasBattery = rows.some((r) => get(r, "soc") != null);
  const series = [
    { name: "Erzeugung", cls: "s-pv", v: rows.map((r) => sum(get(r, "pv1"), get(r, "pv2"), get(r, "pv_slave"))) },
    ...(hasExt ? [{ name: "Extern", cls: "s-ext", v: rows.map((r) => get(r, "ext")) }] : []),
    { name: "Verbrauch", cls: "s-house", v: rows.map((r) => get(r, "house")) },
    { name: "Netz", cls: "s-grid", v: rows.map((r) => diff(get(r, "grid_in"), get(r, "grid_out"))) },
    ...(hasBattery ? [{ name: "Batterie", cls: "s-bat", v: rows.map((r) => diff(get(r, "bat_out"), get(r, "bat_in"))) }] : []),
  ];
  const ts = rows.map((r) => get(r, "ts"));
  const all = series.flatMap((s) => s.v).filter((v) => v != null).map((v) => v / 1000);
  const ticks = niceTicks(Math.min(0, ...all), Math.max(0, ...all));
  const yMin = ticks[0];
  const yMax = ticks[ticks.length - 1];
  const x = (t) => PAD.l + ((t - data.start) / (data.end - data.start)) * (CW - PAD.l - PAD.r);
  const y = (kwValue) => CH - PAD.b - ((kwValue - yMin) / (yMax - yMin)) * (CH - PAD.t - PAD.b);
  const ySoc = (pct) => CH - PAD.b - (pct / 100) * (CH - PAD.t - PAD.b);

  const line = (values, scale) => {
    let d = "";
    let prev = null;
    values.forEach((v, i) => {
      if (v == null) {
        prev = null;
        return;
      }
      const gap = prev != null && ts[i] - ts[prev] > 2 * data.bucket_s;
      d += `${prev == null || gap ? "M" : "L"}${x(ts[i]).toFixed(1)} ${scale(v).toFixed(1)} `;
      prev = i;
    });
    return d;
  };

  let svg = `<svg viewBox="0 0 ${CW} ${CH}" class="chart">`;
  for (const t of ticks) {
    svg += `<line x1="${PAD.l}" x2="${CW - PAD.r}" y1="${y(t)}" y2="${y(t)}" class="${t === 0 ? "axis-zero" : "grid-line"}"/>`;
    svg += `<text x="${PAD.l - 4}" y="${y(t) + 3}" class="tick" text-anchor="end">${F1.format(t)}</text>`;
  }
  for (let h = 0; h <= 24; h += 6) {
    const xs = x(data.start + h * 3600);
    svg += `<text x="${xs}" y="${CH - 6}" class="tick" text-anchor="middle">${h}:00</text>`;
  }
  svg += `<text x="4" y="${PAD.t + 2}" class="tick">kW</text>`;
  if (hasBattery) {
    for (const pct of [0, 50, 100]) svg += `<text x="${CW - PAD.r + 4}" y="${ySoc(pct) + 3}" class="tick">${pct}%</text>`;
    svg += `<path d="${line(rows.map((r) => get(r, "soc")), ySoc)}" class="series s-soc"/>`;
  }
  for (const s of series) svg += `<path d="${line(s.v.map((v) => (v == null ? null : v / 1000)), y)}" class="series ${s.cls}"/>`;
  svg += `</svg>`;
  const legend = [...series, ...(hasBattery ? [{ name: "SOC", cls: "s-soc" }] : [])]
    .map((s) => `<span class="legend-item"><i class="swatch ${s.cls}"></i>${s.name}</span>`)
    .join("");
  return `${svg}<div class="legend">${legend}</div>
    <p class="hint muted">Netz: + Bezug, − Einspeisung.${hasBattery ? " Batterie: + Entladung, − Ladung." : ""}</p>`;
}

function monthChart(data) {
  const idx = Object.fromEntries(data.fields.map((f, i) => [f, i]));
  const byDay = Object.fromEntries(data.rows.map((r) => [r[idx.day], r]));
  const [year, month] = data.month.split("-").map(Number);
  const days = new Date(year, month, 0).getDate();
  const totals = Object.fromEntries(data.fields.slice(1).map((f) => [f, 0]));
  for (const r of data.rows) for (const f of data.fields.slice(1)) totals[f] += r[idx[f]] || 0;
  if (!data.rows.length) return `<p class="muted center">Keine Daten für diesen Monat.</p>`;

  const values = [];
  for (let d = 1; d <= days; d++) {
    const r = byDay[`${data.month}-${String(d).padStart(2, "0")}`];
    values.push(r ? [(r[idx.pv_wh] || 0) / 1000, (r[idx.house_wh] || 0) / 1000] : [0, 0]);
  }
  const ticks = niceTicks(0, Math.max(...values.flat(), 0.1));
  const yMax = ticks[ticks.length - 1];
  const slot = (CW - PAD.l - 6) / days;
  const y = (v) => CH - PAD.b - (v / yMax) * (CH - PAD.t - PAD.b);
  let svg = `<svg viewBox="0 0 ${CW} ${CH}" class="chart">`;
  for (const t of ticks) {
    svg += `<line x1="${PAD.l}" x2="${CW - 6}" y1="${y(t)}" y2="${y(t)}" class="grid-line"/>`;
    svg += `<text x="${PAD.l - 4}" y="${y(t) + 3}" class="tick" text-anchor="end">${F0.format(t)}</text>`;
  }
  svg += `<text x="4" y="${PAD.t + 2}" class="tick">kWh</text>`;
  values.forEach(([pv, house], i) => {
    const x0 = PAD.l + i * slot;
    const w = Math.max(1, slot / 2 - 1);
    svg += `<rect x="${x0 + 0.5}" y="${y(pv)}" width="${w}" height="${CH - PAD.b - y(pv)}" class="bar s-pv"/>`;
    svg += `<rect x="${x0 + 0.5 + w}" y="${y(house)}" width="${w}" height="${CH - PAD.b - y(house)}" class="bar s-house"/>`;
    if ((i + 1) % 5 === 0 || i === 0) {
      svg += `<text x="${x0 + slot / 2}" y="${CH - 6}" class="tick" text-anchor="middle">${i + 1}</text>`;
    }
  });
  svg += `</svg>`;
  const autarky = totals.house_wh > 0 ? Math.max(0, 100 * (1 - totals.import_wh / totals.house_wh)) : null;
  const tiles = [
    ["Erzeugung", kwh(totals.pv_wh), "kWh"],
    ["Verbrauch", kwh(totals.house_wh), "kWh"],
    ["Netzbezug", kwh(totals.import_wh), "kWh"],
    ["Einspeisung", kwh(totals.export_wh), "kWh"],
    ["Autarkie", autarky == null ? "–" : F0.format(autarky), "%"],
  ];
  return `${svg}
    <div class="legend"><span class="legend-item"><i class="swatch s-pv"></i>Erzeugung</span><span class="legend-item"><i class="swatch s-house"></i>Verbrauch</span></div>
    <div class="tiles">${tiles
      .map(([l, v, u]) => `<div class="tile"><span class="tile-label">${l}</span><span class="tile-value">${v} <small>${u}</small></span></div>`)
      .join("")}</div>`;
}

const MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember"];

async function renderHistory() {
  const [year, month] = state.month.split("-").map(Number);
  content().innerHTML = `
    <section class="card">
      <div class="card-head">
        <button class="icon-btn" data-action="day-step" data-step="-1" aria-label="Vorheriger Tag">‹</button>
        <input type="date" value="${state.day}" data-change="day" aria-label="Tag">
        <button class="icon-btn" data-action="day-step" data-step="1" aria-label="Nächster Tag">›</button>
      </div>
      <div id="day-chart" class="muted center">Lade …</div>
    </section>
    <section class="card">
      <div class="card-head">
        <button class="icon-btn" data-action="month-step" data-step="-1" aria-label="Vorheriger Monat">‹</button>
        <strong>${MONTHS[month - 1]} ${year}</strong>
        <button class="icon-btn" data-action="month-step" data-step="1" aria-label="Nächster Monat">›</button>
      </div>
      <div id="month-chart" class="muted center">Lade …</div>
    </section>`;
  const sn = encodeURIComponent(state.sn);
  const [day, monthData] = await Promise.all([
    api(`/api/inverters/${sn}/day?date=${state.day}`),
    api(`/api/inverters/${sn}/month?month=${state.month}`),
  ]);
  if (state.view !== "history") return;
  const dayEl = document.getElementById("day-chart");
  const monthEl = document.getElementById("month-chart");
  dayEl.className = "";
  monthEl.className = "";
  dayEl.innerHTML = dayChart(day);
  monthEl.innerHTML = monthChart(monthData);
}

// ---------------------------------------------------------------- details

async function renderDetails() {
  content().innerHTML = `<section class="card muted center">Lade …</section>`;
  const rows = await api(`/api/inverters/${encodeURIComponent(state.sn)}/details`);
  if (state.view !== "details") return;
  const value = (v) => (typeof v === "number" && !Number.isInteger(v) ? F2.format(v) : String(v));
  content().innerHTML = `
    <section class="card">
      <input type="search" placeholder="Filtern …" value="${esc(state.detailsFilter)}" data-input="details-filter" class="filter">
      <p class="muted hint">Alle Werte, die die Anlage zuletzt gesendet hat. Fehlerbits: fault[0..3].flt.</p>
      <table class="list details">${rows
        .map(
          (r) => `<tr data-search="${esc(`${r.name} ${r.desc}`.toLowerCase())}">
            <td><span class="mono">${esc(r.name)}</span><br><small class="muted">${esc(r.desc)}</small></td>
            <td class="num">${esc(value(r.value))} ${esc(r.unit)}<br><small class="muted">${ago(r.age_s)}</small></td>
          </tr>`
        )
        .join("")}</table>
    </section>`;
  applyDetailsFilter();
}

function applyDetailsFilter() {
  const needle = state.detailsFilter.toLowerCase();
  for (const row of document.querySelectorAll("tr[data-search]")) row.hidden = needle && !row.dataset.search.includes(needle);
}

// ---------------------------------------------------------------- forms

function renderPair() {
  content().innerHTML = `
    <section class="card">
      <h2>Anlage hinzufügen</h2>
      <p class="muted">Die Anlage muss schon mit diesem Server verbunden sein. Die Seriennummern stehen in der Hersteller-App oder auf dem Typenschild.</p>
      <form data-form="pair">
        <label>Seriennummer Wechselrichter<input name="inverter_sn" required autocomplete="off" placeholder="z. B. 0000A000000000"></label>
        <label>Seriennummer einer Batterie (BMS oder ein beliebiges Modul)<input name="battery_sn" required autocomplete="off"></label>
        <button class="btn primary" type="submit">Hinzufügen</button>
      </form>
      <p class="muted hint">Gehört die Anlage schon jemandem, kann der Besitzer sie unter „Anlage teilen“ für dich freigeben. Anlagen ohne Batterie weist der Admin zu.</p>
    </section>`;
}

async function renderShare() {
  if (!state.sn) return renderEmpty();
  content().innerHTML = `<section class="card muted center">Lade …</section>`;
  const users = await api(`/api/inverters/${encodeURIComponent(state.sn)}/users`);
  if (state.view !== "share") return;
  const current = state.me.inverters.find((i) => i.sn === state.sn);
  content().innerHTML = `
    <section class="card">
      <h2>Anlage teilen</h2>
      <p class="muted">${esc(current ? current.name || current.sn : state.sn)} sehen zurzeit:</p>
      <div class="chips">${users.map((u) => `<span class="chip chip-plain">${esc(u)}</span>`).join("")}</div>
      <form data-form="share" class="share-form">
        <label>Benutzername der Person, die die Anlage sehen soll<input name="username" required autocomplete="off"></label>
        <button class="btn primary" type="submit">Teilen</button>
      </form>
      <p class="muted hint">Die Person braucht schon ein Konto. Alle, mit denen die Anlage geteilt ist, haben dieselben Rechte. Entfernen kann nur der Admin.</p>
    </section>`;
}

function renderPassword() {
  content().innerHTML = `
    <section class="card">
      <h2>Passwort ändern</h2>
      <form data-form="password">
        <label>Aktuelles Passwort<input name="current" type="password" required autocomplete="current-password"></label>
        <label>Neues Passwort<input name="new" type="password" required minlength="8" autocomplete="new-password"></label>
        <button class="btn primary" type="submit">Speichern</button>
      </form>
    </section>`;
}

async function renderAdmin() {
  content().innerHTML = `<section class="card muted center">Lade …</section>`;
  const [users, inverters] = await Promise.all([api("/api/admin/users"), api("/api/admin/inverters")]);
  if (state.view !== "admin") return;
  const label = (sn) => {
    const inv = inverters.find((i) => i.sn === sn);
    return inv && inv.name ? `${inv.name} (${sn})` : sn;
  };
  const options = inverters.map((i) => `<option value="${esc(i.sn)}">${esc(label(i.sn))}</option>`).join("");
  const now = Date.now() / 1000;
  content().innerHTML = `
    <section class="card">
      <h2>Benutzer</h2>
      ${users
        .map(
          (u) => `
        <div class="admin-user">
          <div class="row"><strong>${esc(u.username)}</strong>${u.is_admin ? ` <span class="badge idle">ADMIN</span>` : ""}</div>
          <div class="chips">${
            u.inverters
              .map((sn) => `<span class="chip">${esc(label(sn))}<button class="chip-x" data-action="admin-unlink" data-user="${u.id}" data-sn="${esc(sn)}" aria-label="Zuweisung entfernen">×</button></span>`)
              .join("") || `<span class="muted">Keine Anlagen</span>`
          }</div>
          ${inverters.length
            ? `<div class="row"><select data-link-select="${u.id}" aria-label="Anlage">${options}</select>
               <button class="btn small" data-action="admin-link" data-user="${u.id}">Zuweisen</button></div>`
            : ""}
          <div class="row">
            <button class="btn small" data-action="admin-reset" data-user="${u.id}" data-name="${esc(u.username)}">Passwort zurücksetzen</button>
            ${u.id !== state.me.id ? `<button class="btn small danger" data-action="admin-delete" data-user="${u.id}" data-name="${esc(u.username)}">Löschen</button>` : ""}
          </div>
        </div>`
        )
        .join("")}
    </section>
    <section class="card">
      <h2>Neuer Benutzer</h2>
      <form data-form="admin-create">
        <label>Benutzername<input name="username" required autocomplete="off"></label>
        <label>Passwort<input name="password" type="password" required minlength="8" autocomplete="new-password"></label>
        <label class="check"><input name="is_admin" type="checkbox"> Admin</label>
        <button class="btn primary" type="submit">Anlegen</button>
      </form>
    </section>
    <section class="card">
      <h2>Anlagen</h2>
      ${inverters.length
        ? `<table class="list">${inverters
            .map(
              (i) => `<tr>
                <td><strong>${esc(i.name || i.sn)}</strong><br><small class="muted mono">${esc(i.sn)}</small></td>
                <td><span class="badge ${i.online ? "ok" : "warn"}">${i.online ? "ONLINE" : "OFFLINE"}</span><br><small class="muted">${ago(now - i.last_seen)}</small></td>
                <td><small>${esc(i.users.join(", ") || "–")}</small></td>
              </tr>`
            )
            .join("")}</table>`
        : `<p class="muted">Noch keine Anlage verbunden.</p>`}
    </section>`;
}

const forms = {
  async login(data) {
    await api("/api/login", { method: "POST", body: { username: data.username, password: data.password } });
    await loadMe();
  },
  async register(data) {
    await api("/api/register", { method: "POST", body: { username: data.username, password: data.password } });
    await loadMe();
  },
  async pair(data) {
    const res = await api("/api/pair", { method: "POST", body: { inverter_sn: data.inverter_sn, battery_sn: data.battery_sn } });
    state.sn = res.sn;
    localStorage.setItem("rect.sn", res.sn);
    state.view = "live";
    await loadMe();
    toast("Anlage hinzugefügt");
  },
  async share(data, form) {
    await api(`/api/inverters/${encodeURIComponent(state.sn)}/share`, { method: "POST", body: { username: data.username } });
    form.reset();
    toast(`Geteilt mit ${data.username}`);
    await renderShare();
  },
  async password(data) {
    await api("/api/me/password", { method: "POST", body: { current: data.current, new: data.new } });
    toast("Passwort geändert");
    setView("live");
  },
  async "admin-create"(data, form) {
    await api("/api/admin/users", {
      method: "POST",
      body: { username: data.username, password: data.password, is_admin: data.is_admin === "on" },
    });
    form.reset();
    toast("Benutzer angelegt");
    await renderAdmin();
  },
};

const actions = {
  menu() {
    state.menuOpen = !state.menuOpen;
    render();
  },
  view(el) {
    setView(el.dataset.view);
  },
  "show-register"() {
    renderLogin("register");
  },
  "show-login"() {
    renderLogin("login");
  },
  async logout() {
    closeStream();
    await api("/api/logout", { method: "POST" });
    state.me = null;
    renderLogin();
  },
  "day-step"(el) {
    const d = new Date(`${state.day}T12:00:00`);
    d.setDate(d.getDate() + Number(el.dataset.step));
    state.day = localDate(d);
    renderHistory().catch((err) => toast(err.message));
  },
  "month-step"(el) {
    const [y, m] = state.month.split("-").map(Number);
    const d = new Date(y, m - 1 + Number(el.dataset.step), 1);
    state.month = localDate(d).slice(0, 7);
    renderHistory().catch((err) => toast(err.message));
  },
  async "admin-link"(el) {
    const select = document.querySelector(`select[data-link-select="${el.dataset.user}"]`);
    await api("/api/admin/links", { method: "POST", body: { user_id: Number(el.dataset.user), sn: select.value } });
    await refreshAfterAdminChange();
  },
  async "admin-unlink"(el) {
    await api(`/api/admin/links/${el.dataset.user}/${encodeURIComponent(el.dataset.sn)}`, { method: "DELETE" });
    await refreshAfterAdminChange();
  },
  async "admin-reset"(el) {
    const password = prompt(`Neues Passwort für ${el.dataset.name} (mindestens 8 Zeichen):`);
    if (!password) return;
    await api(`/api/admin/users/${el.dataset.user}/password`, { method: "POST", body: { password } });
    toast("Passwort zurückgesetzt");
  },
  async "admin-delete"(el) {
    if (!confirm(`Benutzer ${el.dataset.name} wirklich löschen?`)) return;
    await api(`/api/admin/users/${el.dataset.user}`, { method: "DELETE" });
    await renderAdmin();
  },
};

async function refreshAfterAdminChange() {
  await renderAdmin();
  const me = await api("/api/me");
  const changed = JSON.stringify(me.inverters) !== JSON.stringify(state.me.inverters);
  state.me = me;
  if (changed) {
    const sns = me.inverters.map((i) => i.sn);
    if (!sns.includes(state.sn)) state.sn = sns[0] || null;
    render();
  }
}

document.addEventListener("click", (event) => {
  const el = event.target.closest("[data-action]");
  if (!el) {
    if (state.menuOpen && !event.target.closest(".menu")) {
      state.menuOpen = false;
      render();
    }
    return;
  }
  event.preventDefault();
  Promise.resolve(actions[el.dataset.action](el)).catch((err) => toast(err.message));
});

document.addEventListener("submit", async (event) => {
  const form = event.target.closest("form[data-form]");
  if (!form) return;
  event.preventDefault();
  const button = form.querySelector("button[type=submit]");
  if (button) button.disabled = true;
  try {
    await forms[form.dataset.form](Object.fromEntries(new FormData(form)), form);
  } catch (err) {
    toast(err.message);
  } finally {
    if (button) button.disabled = false;
  }
});

document.addEventListener("change", (event) => {
  const el = event.target;
  if (el.dataset.change === "select-inverter") {
    state.sn = el.value;
    state.snap = null;
    localStorage.setItem("rect.sn", state.sn);
    closeStream();
    setView(state.view);
  } else if (el.dataset.change === "day" && el.value) {
    state.day = el.value;
    renderHistory().catch((err) => toast(err.message));
  }
});

document.addEventListener("input", (event) => {
  if (event.target.dataset.input === "details-filter") {
    state.detailsFilter = event.target.value;
    applyDetailsFilter();
  }
});

boot();
