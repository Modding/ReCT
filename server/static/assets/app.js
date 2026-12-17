"use strict";

const VERSION = document.querySelector('meta[name="rect-version"]')?.content || "dev";
// Source code of this instance (AGPL-3.0: users of a network service get a link to the source).
const SOURCE_URL = "https://github.com/Modding/ReCT";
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
  lang: "en",
  loginMode: "login",
};

// ---------------------------------------------------------------- language

// All texts live in /assets/i18n/<code>.json; index.json lists the available languages.
// English is the reference: keys missing in another language fall back to it.
let languages = { en: "English" };
let fallback = {};
let strings = {};
let F0, F1, F2;

function lookup(table, key) {
  return key.split(".").reduce((node, part) => (node == null ? undefined : node[part]), table);
}

function has(key) {
  return typeof lookup(strings, key) === "string" || typeof lookup(fallback, key) === "string";
}

function t(key, vars = {}) {
  let text = lookup(strings, key);
  if (typeof text !== "string") text = lookup(fallback, key);
  if (typeof text !== "string") return key;
  return text.replace(/\{(\w+)\}/g, (match, name) => (name in vars ? vars[name] : match));
}

async function fetchJson(path) {
  const res = await fetch(path);
  if (!res.ok) throw new Error(`${path}: ${res.status}`);
  return res.json();
}

function preferredLanguage() {
  const saved = localStorage.getItem("rect.lang");
  if (saved && languages[saved]) return saved;
  for (const tag of navigator.languages || [navigator.language || ""]) {
    const code = tag.toLowerCase().split("-")[0];
    if (languages[code]) return code;
  }
  return "en";
}

async function setLanguage(code) {
  if (!languages[code]) code = "en";
  strings = code === "en" ? fallback : await fetchJson(`/assets/i18n/${code}.json?v=${VERSION}`).catch(() => fallback);
  state.lang = code;
  localStorage.setItem("rect.lang", code);
  document.documentElement.lang = code;
  const locale = t("locale");
  F0 = new Intl.NumberFormat(locale, { maximumFractionDigits: 0 });
  F1 = new Intl.NumberFormat(locale, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  F2 = new Intl.NumberFormat(locale, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

async function loadLanguages() {
  languages = await fetchJson(`/assets/i18n/index.json?v=${VERSION}`).catch(() => languages);
  fallback = await fetchJson(`/assets/i18n/en.json?v=${VERSION}`).catch(() => ({}));
  await setLanguage(preferredLanguage());
}

function languageSelect() {
  return `<select data-change="language" aria-label="${esc(t("common.language"))}">${Object.entries(languages)
    .map(([code, name]) => `<option value="${esc(code)}"${code === state.lang ? " selected" : ""}>${esc(name)}</option>`)
    .join("")}</select>`;
}

function footerTools() {
  const legal = state.config.legal || {};
  const links = ["imprint", "privacy"]
    .filter((kind) => legal[kind])
    .map((kind) => `<a href="${esc(legal[kind])}" target="_blank" rel="noopener">${t(`legal.${kind}`)}</a>`)
    .join("");
  return `<span class="footer-tools">${links}${languageSelect()}<a class="version" href="${SOURCE_URL}" target="_blank" rel="noopener">ReCT ${esc(VERSION)}</a></span>`;
}

function faultText(fault) {
  const code = fault.code ?? fault.field * 32 + fault.bit;
  const text = has(`faults.${code}`) ? t(`faults.${code}`) : t("faults.unknown");
  return t("faults.label", { code, text });
}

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
  if (seconds == null) return t("ago.never");
  if (seconds < 60) return t("ago.s", { n: Math.max(0, Math.round(seconds)) });
  if (seconds < 3600) return t("ago.min", { n: Math.round(seconds / 60) });
  if (seconds < 86400) return t("ago.h", { n: Math.round(seconds / 3600) });
  return t("ago.d", { n: Math.round(seconds / 86400) });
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
  const res = await send(path, options);
  if (!res.ok) await raise(res, path);
  try {
    return await res.json();
  } catch {
    return null; // no JSON body
  }
}

async function send(path, options) {
  try {
    return await fetch(path, options);
  } catch {
    throw new Error(t("errors.network"));
  }
}

// Throws the error of a failed response; a 401 means the session is gone.
async function raise(res, path) {
  let data = null;
  try {
    data = await res.json();
  } catch {
    // no JSON body
  }
  if (res.status === 401 && path !== "/api/login") {
    state.me = null;
    renderLogin();
    throw new Error(t("errors.session_expired"));
  }
  throw new Error(errorText(data && data.error, res.status));
}

// Fetches a file and saves it under the name the server gives.
async function download(path) {
  const res = await send(path, { credentials: "same-origin" });
  if (!res.ok) await raise(res, path);
  const blob = await res.blob();
  const match = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "");
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = match ? match[1] : "rect-export";
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}

// The server sends error codes; their texts are errors.<code> in the language files.
function errorText(code, status) {
  if (code && has(`errors.${code}`)) return t(`errors.${code}`);
  return code || t("errors.unknown", { status });
}

// ---------------------------------------------------------------- start

// A new release installs a new service worker; reload once it takes over, so the
// installed app never keeps running old code.
function registerServiceWorker() {
  if (!("serviceWorker" in navigator)) return;
  const hadController = Boolean(navigator.serviceWorker.controller);
  let reloading = false;
  navigator.serviceWorker.addEventListener("controllerchange", () => {
    if (hadController && !reloading) {
      reloading = true;
      location.reload();
    }
  });
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}

function checkForUpdate() {
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.getRegistration().then((reg) => reg && reg.update()).catch(() => {});
  }
}

async function boot() {
  registerServiceWorker();
  await loadLanguages();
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
  if (!document.hidden) checkForUpdate();
  if (!state.me) return;
  if (document.hidden) closeStream();
  else if (state.view === "live" && state.sn) openStream();
});

// ---------------------------------------------------------------- login

function renderLogin(mode = "login") {
  closeStream();
  state.loginMode = mode;
  const isLogin = mode === "login";
  app.innerHTML = `
    <div class="login">
      <section class="card login-card">
        <img src="/assets/icons/icon.svg" alt="" class="login-logo">
        <h1>ReCT</h1>
        <p class="muted">${t("app.tagline")}</p>
        <form data-form="${mode}">
          <label>${t("login.username")}<input name="username" autocomplete="username" required></label>
          <label>${t("login.password")}<input name="password" type="password" required
            autocomplete="${isLogin ? "current-password" : "new-password"}" minlength="${isLogin ? 1 : 8}"></label>
          <button class="btn primary" type="submit">${t(isLogin ? "login.submit" : "login.register_submit")}</button>
        </form>
        ${state.config.allow_registration
          ? `<button class="link" data-action="${isLogin ? "show-register" : "show-login"}">${t(isLogin ? "login.to_register" : "login.to_login")}</button>`
          : ""}
        <p class="disclaimer">${t("app.disclaimer")}${footerTools()}</p>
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
      ? `<select class="inv-select" data-change="select-inverter" aria-label="${esc(t("status.plant"))}">${inverters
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
      <button class="icon-btn" data-action="menu" aria-label="${esc(t("common.menu"))}" aria-expanded="${state.menuOpen}">${ICON_MENU}</button>
    </header>
    ${state.menuOpen
      ? `<nav class="menu">
          ${state.sn ? item("live", t("menu.live")) : ""}
          ${item("pair", t("menu.pair"))}
          ${state.sn ? item("share", t("menu.share")) : ""}
          ${item("password", t("menu.password"))}
          ${state.me.api || state.me.api_keys ? item("keys", t("menu.keys")) : ""}
          ${state.me.export ? item("export", t("menu.export")) : ""}
          ${state.me.is_admin ? item("admin", t("menu.admin")) : ""}
          <button class="menu-item" data-action="logout">${t("menu.logout", { name: esc(state.me.username) })}</button>
        </nav>`
      : ""}
    ${state.sn && LIVE_VIEWS.includes(state.view)
      ? `<nav class="tabs">${tab("live", t("tabs.live"))}${tab("history", t("tabs.history"))}${tab("details", t("tabs.details"))}</nav>`
      : ""}
    <main id="content" class="content"></main>
    <footer class="disclaimer">${t("app.disclaimer")}${footerTools()}</footer>`;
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
    keys: renderKeys,
    export: renderExport,
    admin: renderAdmin,
  };
  if (!state.sn && LIVE_VIEWS.includes(state.view)) return renderEmpty();
  Promise.resolve(views[state.view]()).catch((err) => toast(err.message));
}

function renderEmpty() {
  content().innerHTML = `
    <section class="card center">
      <h2>${t("empty.title")}</h2>
      <p class="muted">${t(state.me.is_admin ? "empty.text_admin" : "empty.text")}</p>
      <button class="btn primary" data-action="view" data-view="pair">${t("empty.pair")}</button>
      ${state.me.is_admin ? `<button class="btn" data-action="view" data-view="admin">${t("empty.admin")}</button>` : ""}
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
    <text x="${x}" y="${y + 56}" class="node-unit">${t("common.kw")}</text>`;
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
    <svg viewBox="0 0 300 320" class="flow" role="img" aria-label="${esc(t("flow.title"))}">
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
  if (!s.online) return [[t("status.plant"), [t("status.offline"), "warn"]]];
  const p = s.power;
  const grid = p.grid || 0;
  const imported = Math.max(grid, 0);
  const house = Math.max(p.house || 0, 0);
  const rows = [
    ["generation", (p.pv || 0) > 20 ? ["producing", "ok"] : ["none", "idle"]],
    ["consumption", imported < 50 ? ["independent", "ok"] : imported < house - 50 ? ["partly_grid", "warn"] : ["grid_draw", "warn"]],
    ["grid", Math.abs(grid) < 50 ? ["independent", "ok"] : grid > 0 ? ["import", "warn"] : ["export", "ok"]],
  ];
  if (s.has_battery) {
    const b = p.battery || 0;
    rows.push(["battery", b < -20 ? ["charging", "ok"] : b > 20 ? ["discharging", "warn"] : ["standby", "idle"]]);
  }
  if (s.has_ext) rows.push(["ext", (p.ext || 0) > 20 ? ["active", "ok"] : ["none", "idle"]]);
  return rows.map(([label, [badge, cls]]) => [t(`status.${label}`), [t(`status.${badge}`), cls]]);
}

function devicesCard(s) {
  if (!s.online || !s.devices || !s.devices.length) return "";
  const battery = (w) => (w == null ? "–" : `${kw(w)} ${t("common.kw")} ${w > 20 ? "↓" : w < -20 ? "↑" : ""}`);
  return `
    <section class="card">
      <h2>${t("devices.title")}</h2>
      <table class="list devices">
        <tr><th></th><th>${t("devices.pv")}</th>${s.has_battery ? `<th>${t("devices.battery")}</th><th>${t("devices.soc")}</th>` : ""}</tr>
        ${s.devices
          .map(
            (d) => `<tr>
              <td><strong>${esc(d.name || d.sn)}</strong><br><small class="muted">${t(d.role === "master" ? "devices.master" : "devices.slave")}</small></td>
              <td class="num">${kw(d.pv)} ${t("common.kw")}</td>
              ${s.has_battery ? `<td class="num">${battery(d.battery)}</td><td class="num">${d.soc == null ? "–" : F0.format(d.soc)} %</td>` : ""}
            </tr>`
          )
          .join("")}
      </table>
      ${s.has_battery ? `<p class="hint muted">${t("devices.hint")}</p>` : ""}
    </section>`;
}

function todayCard(s) {
  const d = s.today;
  const autarky = d.house_wh > 0 ? Math.max(0, Math.min(100, 100 * (1 - d.import_wh / d.house_wh))) : null;
  const tiles = [
    ["generation", kwh(d.pv_wh)],
    ...(s.has_ext ? [["ext", kwh(d.ext_wh)]] : []),
    ["consumption", kwh(d.house_wh)],
    ["import", kwh(d.import_wh)],
    ["export", kwh(d.export_wh)],
    ...(s.has_battery ? [["charged", kwh(d.charge_wh)], ["discharged", kwh(d.discharge_wh)]] : []),
    ["autarky", autarky == null ? "–" : F0.format(autarky), "%"],
  ];
  return `
    <section class="card">
      <h2>${t("today.title")}</h2>
      <div class="tiles">${tiles
        .map(([key, value, unit = t("common.kwh")]) => `<div class="tile"><span class="tile-label">${t(`today.${key}`)}</span><span class="tile-value">${value} <small>${unit}</small></span></div>`)
        .join("")}</div>
    </section>`;
}

function banners(s) {
  let out = "";
  if (!s.online) out += `<div class="banner warn">${t("banner.offline", { age: ago(currentAge()) })}</div>`;
  if (s.faults.length) {
    const list = s.faults.map((f) => `<li>${esc(faultText(f))}</li>`).join("");
    out += `<div class="banner danger">${t("banner.faults")}<ul class="fault-list">${list}</ul></div>`;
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
    c.innerHTML = `<section class="card center muted">${t("flow.waiting")}</section>`;
    return;
  }
  c.innerHTML = `
    ${banners(s)}
    <section class="card">
      <h2 class="flow-title">${t("flow.title")}</h2>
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
  el.textContent = t("flow.age", { age: ago(age) });
  if (state.snap.online && age != null && age > OFFLINE_S) {
    state.snap.online = false;
    renderLive();
  }
}
setInterval(updateAge, 1000);

// ---------------------------------------------------------------- history

const CW = 360;
const CH = 210;
const PAD = { l: 34, r: 30, t: 22, b: 22 };  // t leaves room for the unit above the axis

function niceTicks(min, max, count = 4) {
  if (max - min < 1e-9) max = min + 1;
  const raw = (max - min) / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const n = raw / mag;
  const step = (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * mag;
  // The axis must reach past the extremes: round the lower end down and the upper end up.
  const first = Math.floor(min / step + 1e-9);
  const last = Math.ceil(max / step - 1e-9);
  const ticks = [];
  for (let i = first; i <= last; i++) ticks.push(Number((i * step).toFixed(6)));
  return ticks;
}

function dayChart(data) {
  const idx = Object.fromEntries(data.fields.map((f, i) => [f, i]));
  const rows = data.rows;
  if (!rows.length) return `<p class="muted center">${t("history.no_day")}</p>`;
  const get = (r, f) => r[idx[f]];
  const sum = (...values) => (values.every((v) => v == null) ? null : values.reduce((a, v) => a + (v || 0), 0));
  const diff = (a, b) => (a == null && b == null ? null : (a || 0) - (b || 0));
  const hasExt = rows.some((r) => get(r, "ext") > 0);
  const hasBattery = rows.some((r) => get(r, "soc") != null);
  const series = [
    { name: t("history.generation"), cls: "s-pv", v: rows.map((r) => sum(get(r, "pv1"), get(r, "pv2"), get(r, "pv_slave"))) },
    ...(hasExt ? [{ name: t("history.ext"), cls: "s-ext", v: rows.map((r) => get(r, "ext")) }] : []),
    { name: t("history.consumption"), cls: "s-house", v: rows.map((r) => get(r, "house")) },
    { name: t("history.grid"), cls: "s-grid", v: rows.map((r) => diff(get(r, "grid_in"), get(r, "grid_out"))) },
    ...(hasBattery ? [{ name: t("history.battery"), cls: "s-bat", v: rows.map((r) => diff(get(r, "bat_out"), get(r, "bat_in"))) }] : []),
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
  svg += `<text x="4" y="10" class="tick">${t("common.kw")}</text>`;
  if (hasBattery) {
    for (const pct of [0, 50, 100]) svg += `<text x="${CW - PAD.r + 4}" y="${ySoc(pct) + 3}" class="tick">${pct}%</text>`;
    svg += `<path d="${line(rows.map((r) => get(r, "soc")), ySoc)}" class="series s-soc"/>`;
  }
  for (const s of series) svg += `<path d="${line(s.v.map((v) => (v == null ? null : v / 1000)), y)}" class="series ${s.cls}"/>`;
  svg += `</svg>`;
  const legend = [...series, ...(hasBattery ? [{ name: t("history.soc"), cls: "s-soc" }] : [])]
    .map((s) => `<span class="legend-item"><i class="swatch ${s.cls}"></i>${s.name}</span>`)
    .join("");
  return `${svg}<div class="legend">${legend}</div>
    <p class="hint muted">${t("history.hint_grid")}${hasBattery ? ` ${t("history.hint_battery")}` : ""}</p>`;
}

function monthChart(data) {
  const idx = Object.fromEntries(data.fields.map((f, i) => [f, i]));
  const byDay = Object.fromEntries(data.rows.map((r) => [r[idx.day], r]));
  const [year, month] = data.month.split("-").map(Number);
  const days = new Date(year, month, 0).getDate();
  const totals = Object.fromEntries(data.fields.slice(1).map((f) => [f, 0]));
  for (const r of data.rows) for (const f of data.fields.slice(1)) totals[f] += r[idx[f]] || 0;
  if (!data.rows.length) return `<p class="muted center">${t("history.no_month")}</p>`;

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
  svg += `<text x="4" y="10" class="tick">${t("common.kwh")}</text>`;
  values.forEach(([pv, house], i) => {
    const x0 = PAD.l + i * slot;
    const w = Math.max(1, slot / 2 - 1);
    svg += `<rect x="${x0 + 0.5}" y="${y(pv)}" width="${w}" height="${CH - PAD.b - y(pv)}" class="col s-pv"/>`;
    svg += `<rect x="${x0 + 0.5 + w}" y="${y(house)}" width="${w}" height="${CH - PAD.b - y(house)}" class="col s-house"/>`;
    if ((i + 1) % 5 === 0 || i === 0) {
      svg += `<text x="${x0 + slot / 2}" y="${CH - 6}" class="tick" text-anchor="middle">${i + 1}</text>`;
    }
  });
  svg += `</svg>`;
  const autarky = totals.house_wh > 0 ? Math.max(0, 100 * (1 - totals.import_wh / totals.house_wh)) : null;
  const tiles = [
    ["generation", kwh(totals.pv_wh)],
    ["consumption", kwh(totals.house_wh)],
    ["import", kwh(totals.import_wh)],
    ["export", kwh(totals.export_wh)],
    ["autarky", autarky == null ? "–" : F0.format(autarky), "%"],
  ];
  return `${svg}
    <div class="legend"><span class="legend-item"><i class="swatch s-pv"></i>${t("history.generation")}</span><span class="legend-item"><i class="swatch s-house"></i>${t("history.consumption")}</span></div>
    <div class="tiles">${tiles
      .map(([key, v, u = t("common.kwh")]) => `<div class="tile"><span class="tile-label">${t(`today.${key}`)}</span><span class="tile-value">${v} <small>${u}</small></span></div>`)
      .join("")}</div>`;
}

async function renderHistory() {
  const [year, month] = state.month.split("-").map(Number);
  const monthName = new Intl.DateTimeFormat(t("locale"), { month: "long", year: "numeric" }).format(new Date(year, month - 1, 1));
  content().innerHTML = `
    <section class="card">
      <div class="card-head">
        <button class="icon-btn" data-action="day-step" data-step="-1" aria-label="${esc(t("history.prev_day"))}">‹</button>
        <input type="date" value="${state.day}" data-change="day" aria-label="${esc(t("history.day"))}">
        <button class="icon-btn" data-action="day-step" data-step="1" aria-label="${esc(t("history.next_day"))}">›</button>
      </div>
      <div id="day-chart" class="muted center">${t("common.loading")}</div>
    </section>
    <section class="card">
      <div class="card-head">
        <button class="icon-btn" data-action="month-step" data-step="-1" aria-label="${esc(t("history.prev_month"))}">‹</button>
        <strong>${esc(monthName)}</strong>
        <button class="icon-btn" data-action="month-step" data-step="1" aria-label="${esc(t("history.next_month"))}">›</button>
      </div>
      <div id="month-chart" class="muted center">${t("common.loading")}</div>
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
  content().innerHTML = `<section class="card muted center">${t("common.loading")}</section>`;
  const rows = await api(`/api/inverters/${encodeURIComponent(state.sn)}/details`);
  if (state.view !== "details") return;
  const value = (v) => (typeof v === "number" && !Number.isInteger(v) ? F2.format(v) : String(v));
  content().innerHTML = `
    <section class="card">
      <input type="search" placeholder="${esc(t("details.filter"))}" value="${esc(state.detailsFilter)}" data-input="details-filter" class="filter">
      <p class="muted hint">${t("details.hint")}</p>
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
      <h2>${t("pair.title")}</h2>
      <p class="muted">${t("pair.text")}</p>
      <form data-form="pair">
        <label>${t("pair.inverter_sn")}<input name="inverter_sn" required autocomplete="off" placeholder="${esc(t("pair.example", { sn: "0000A000000000" }))}"></label>
        <label>${t("pair.battery_sn")}<input name="battery_sn" required autocomplete="off"></label>
        <button class="btn primary" type="submit">${t("pair.submit")}</button>
      </form>
      <p class="muted hint">${t("pair.hint")}</p>
    </section>`;
}

async function renderShare() {
  if (!state.sn) return renderEmpty();
  content().innerHTML = `<section class="card muted center">${t("common.loading")}</section>`;
  const users = await api(`/api/inverters/${encodeURIComponent(state.sn)}/users`);
  if (state.view !== "share") return;
  const current = state.me.inverters.find((i) => i.sn === state.sn);
  content().innerHTML = `
    <section class="card">
      <h2>${t("share.title")}</h2>
      <p class="muted">${t("share.current", { name: esc(current ? current.name || current.sn : state.sn) })}</p>
      <div class="chips">${users.map((u) => `<span class="chip chip-plain">${esc(u)}</span>`).join("")}</div>
      <form data-form="share" class="share-form">
        <label>${t("share.username")}<input name="username" required autocomplete="off"></label>
        <button class="btn primary" type="submit">${t("share.submit")}</button>
      </form>
      <p class="muted hint">${t("share.hint")}</p>
    </section>`;
}

function renderPassword() {
  content().innerHTML = `
    <section class="card">
      <h2>${t("password.title")}</h2>
      <form data-form="password">
        <label>${t("password.current")}<input name="current" type="password" required autocomplete="current-password"></label>
        <label>${t("password.new")}<input name="new" type="password" required minlength="8" autocomplete="new-password"></label>
        <button class="btn primary" type="submit">${t("password.submit")}</button>
      </form>
    </section>`;
}

function keyScope(key, label) {
  if (key.inverters === "all") return t("keys.all_short");
  return key.inverters.map(label).join(", ") || "–";
}

function keyRow(key, label, actionPrefix, extra = "") {
  const now = Date.now() / 1000;
  const used = key.last_used_at ? t("keys.last_used", { when: ago(now - key.last_used_at) }) : t("keys.never_used");
  const formats = [key.json ? "JSON" : "", key.metrics ? "Prometheus" : ""].filter(Boolean).join(" + ");
  return `
    <div class="key${key.disabled ? " key-locked" : ""}">
      <div class="row"><strong>${esc(key.name)}</strong> <span class="mono muted">${esc(key.prefix)}…</span>
        ${key.disabled ? `<span class="badge warn">${t("keys.locked")}</span>` : ""}</div>
      <small class="muted">${esc(formats)} · ${esc(keyScope(key, label))} · ${used}</small>
      <div class="row">
        <button class="btn small" data-action="${actionPrefix}-lock" data-key="${key.id}" data-disabled="${key.disabled ? 0 : 1}">${t(key.disabled ? "keys.unlock" : "keys.lock")}</button>
        <button class="btn small danger" data-action="${actionPrefix}-delete" data-key="${key.id}" data-name="${esc(key.name)}"${extra}>${t("keys.delete")}</button>
      </div>
    </div>`;
}

async function renderKeys() {
  content().innerHTML = `<section class="card muted center">${t("common.loading")}</section>`;
  const res = await api("/api/keys");
  if (state.view !== "keys") return;
  const inverters = state.me.inverters;
  const label = (sn) => {
    const inv = inverters.find((i) => i.sn === sn);
    return inv && inv.name ? `${inv.name} (${sn})` : sn;
  };
  const token = state.newToken;
  state.newToken = null;
  const origin = location.origin;
  content().innerHTML = `
    ${token
      ? `<section class="card">
          <h2>${t("keys.title")}</h2>
          <p><strong>${t("keys.created")}</strong></p>
          <div class="row"><input class="mono token" readonly value="${esc(token)}" aria-label="${esc(t("keys.title"))}">
            <button class="btn small primary" data-action="copy-token">${t("keys.copy")}</button></div>
        </section>`
      : ""}
    <section class="card">
      <h2>${t("keys.list")}</h2>
      ${res.allowed ? "" : `<p class="muted">${t("keys.not_allowed")}</p>`}
      ${res.keys.map((k) => keyRow(k, label, "key")).join("") || `<p class="muted">${t("keys.none")}</p>`}
    </section>
    ${res.allowed
      ? `<section class="card">
          <h2>${t("keys.new")}</h2>
          <p class="muted">${t("keys.intro")}</p>
          <form data-form="api-key">
            <label>${t("keys.name")}<input name="name" required maxlength="64" autocomplete="off" placeholder="${esc(t("keys.name_placeholder"))}"></label>
            <fieldset>
              <legend>${t("keys.inverters")}</legend>
              <label class="check"><input name="all" type="checkbox" data-change="key-all" checked> ${t("keys.all")}</label>
              ${inverters
                .map((i) => `<label class="check"><input name="sn" type="checkbox" value="${esc(i.sn)}" disabled> ${esc(label(i.sn))}</label>`)
                .join("")}
            </fieldset>
            <fieldset>
              <legend>${t("keys.formats")}</legend>
              <label class="check"><input name="json" type="checkbox" checked> ${t("keys.json")}</label>
              <label class="check"><input name="metrics" type="checkbox"> ${t("keys.metrics")}</label>
            </fieldset>
            <button class="btn primary" type="submit">${t("keys.create")}</button>
          </form>
        </section>
        <section class="card">
          <h2>${t("keys.usage")}</h2>
          <p class="muted hint">${esc(t("keys.usage_text"))}</p>
          <pre class="mono code">GET ${esc(origin)}/api/v1/inverters
GET ${esc(origin)}/api/v1/inverters/&lt;sn&gt;/live
GET ${esc(origin)}/api/v1/inverters/&lt;sn&gt;/day?date=YYYY-MM-DD
GET ${esc(origin)}/api/v1/inverters/&lt;sn&gt;/month?month=YYYY-MM
GET ${esc(origin)}/api/v1/metrics</pre>
        </section>`
      : ""}`;
}

// Start and end date of a quick choice in the export form; "all" leaves the start open.
function exportRange(preset) {
  const today = localDate(new Date());
  const ranges = {
    today: [today, today],
    month: [`${today.slice(0, 7)}-01`, today],
    year: [`${today.slice(0, 4)}-01-01`, today],
    all: ["", today],
  };
  return ranges[preset];
}

function renderExport() {
  if (!state.me.export) return setView("live");
  const inverters = state.me.inverters;
  const label = (i) => (i.name ? `${i.name} (${i.sn})` : i.sn);
  const [from, to] = exportRange("month");
  const option = (value, key, selected = false) => `<option value="${value}"${selected ? " selected" : ""}>${t(key)}</option>`;
  const sep = state.lang === "de" ? "semicolon" : "comma";
  content().innerHTML = `
    <section class="card">
      <h2>${t("export.title")}</h2>
      <p class="muted">${t("export.intro")}</p>
      <form data-form="export">
        <fieldset>
          <legend>${t("export.inverters")}</legend>
          <label class="check"><input name="all" type="checkbox" data-change="key-all" checked> ${t("export.all")}</label>
          ${inverters.map((i) => `<label class="check"><input name="sn" type="checkbox" value="${esc(i.sn)}" disabled> ${esc(label(i))}</label>`).join("")}
        </fieldset>
        <fieldset>
          <legend>${t("export.range")}</legend>
          <label>${t("export.preset")}<select name="preset" data-change="export-preset">
            ${["today", "month", "year", "all", "custom"].map((p) => option(p, `export.preset_${p}`, p === "month")).join("")}
          </select></label>
          <div class="row dates">
            <label>${t("export.from")}<input name="from" type="date" value="${from}" data-change="export-date"></label>
            <label>${t("export.to")}<input name="to" type="date" value="${to}" data-change="export-date"></label>
          </div>
        </fieldset>
        <label>${t("export.resolution")}<select name="resolution">
          ${["5min", "day", "month", "all"].map((r) => option(r, `export.res_${r}`, r === "day")).join("")}
        </select></label>
        <label>${t("export.format")}<select name="format" data-change="export-format">
          ${["csv", "json", "xlsx", "ods", "influx"].map((f) => option(f, `export.fmt_${f}`)).join("")}
        </select></label>
        <label data-csv>${t("export.separator")}<select name="sep">
          ${["semicolon", "comma"].map((v) => option(v, `export.sep_${v}`, v === sep)).join("")}
        </select></label>
        <button class="btn primary" type="submit">${t("export.download")}</button>
      </form>
    </section>
    <section class="card">
      <h2>${t("export.full_title")}</h2>
      <p class="muted">${t("export.full_text")}</p>
      <button class="btn" data-action="export-full">${t("export.full_button")}</button>
    </section>
    <p class="muted hint">${t("export.retention", { days: state.me.retention_days })}</p>`;
}

// Downloads an export; the button stays disabled while the server builds the file.
async function runExport(params, button) {
  button.disabled = true;
  toast(t("export.preparing"));
  try {
    await download(`/api/export?${new URLSearchParams(params)}`);
    toast(t("export.done"));
  } finally {
    button.disabled = false;
  }
}

async function refreshKeysCount() {
  state.me = await api("/api/me");
}

async function renderAdmin() {
  content().innerHTML = `<section class="card muted center">${t("common.loading")}</section>`;
  const [users, inverters, legal, apiSettings, exportSettings] = await Promise.all([
    api("/api/admin/users"),
    api("/api/admin/inverters"),
    api("/api/admin/legal"),
    api("/api/admin/api"),
    api("/api/admin/export"),
  ]);
  const modes = { api: apiSettings.mode, export: exportSettings.mode };
  // Badge and grant button of a feature the admin enables per user ("selected").
  const badge = (u, feature) =>
    modes[feature] === "selected" && u[`${feature}_enabled`] ? ` <span class="badge ok">${t(`admin.${feature}_badge`)}</span>` : "";
  const grant = (u, feature) =>
    modes[feature] === "selected"
      ? `<button class="btn small" data-action="admin-access" data-feature="${feature}" data-user="${u.id}" data-enabled="${u[`${feature}_enabled`] ? 0 : 1}">${t(u[`${feature}_enabled`] ? `admin.${feature}_revoke` : `admin.${feature}_grant`)}</button>`
      : "";
  const accessCard = (feature) => `
    <section class="card">
      <h2>${t(`admin.${feature}_title`)}</h2>
      <p class="muted hint">${t(`admin.${feature}_help`)}</p>
      <form data-form="admin-access">
        <input type="hidden" name="feature" value="${feature}">
        <label>${t("admin.access_mode")}<select name="mode">${["off", "all", "selected"]
          .map((m) => `<option value="${m}"${modes[feature] === m ? " selected" : ""}>${t(`admin.access_mode_${m}`)}</option>`)
          .join("")}</select></label>
        <button class="btn primary" type="submit">${t("admin.access_save")}</button>
      </form>
    </section>`;
  if (state.view !== "admin") return;
  const label = (sn) => {
    const inv = inverters.find((i) => i.sn === sn);
    return inv && inv.name ? `${inv.name} (${sn})` : sn;
  };
  const options = inverters.map((i) => `<option value="${esc(i.sn)}">${esc(label(i.sn))}</option>`).join("");
  const now = Date.now() / 1000;
  content().innerHTML = `
    <section class="card">
      <h2>${t("admin.users")}</h2>
      ${users
        .map(
          (u) => `
        <div class="admin-user">
          <div class="row"><strong>${esc(u.username)}</strong>${u.is_admin ? ` <span class="badge idle">${t("admin.admin_badge")}</span>` : ""}${badge(u, "api")}${badge(u, "export")}</div>
          <div class="chips">${
            u.inverters
              .map((sn) => `<span class="chip">${esc(label(sn))}<button class="chip-x" data-action="admin-unlink" data-user="${u.id}" data-sn="${esc(sn)}" aria-label="${esc(t("admin.remove_link"))}">×</button></span>`)
              .join("") || `<span class="muted">${t("admin.no_inverters")}</span>`
          }</div>
          ${inverters.length
            ? `<div class="row"><select data-link-select="${u.id}" aria-label="${esc(t("admin.inverter_select"))}">${options}</select>
               <button class="btn small" data-action="admin-link" data-user="${u.id}">${t("admin.assign")}</button></div>`
            : ""}
          <div class="row">
            <button class="btn small" data-action="admin-reset" data-user="${u.id}" data-name="${esc(u.username)}">${t("admin.reset")}</button>
            ${grant(u, "api")}${grant(u, "export")}
            ${u.id !== state.me.id ? `<button class="btn small danger" data-action="admin-delete" data-user="${u.id}" data-name="${esc(u.username)}">${t("admin.delete")}</button>` : ""}
          </div>
          ${u.api_keys.length
            ? `<details class="admin-keys"><summary>${t("admin.api_keys")} (${u.api_keys.length})</summary>${u.api_keys
                .map((k) => keyRow(k, label, "admin-key", ` data-user-name="${esc(u.username)}"`))
                .join("")}</details>`
            : ""}
        </div>`
        )
        .join("")}
    </section>
    <section class="card">
      <h2>${t("admin.new_user")}</h2>
      <form data-form="admin-create">
        <label>${t("admin.username")}<input name="username" required autocomplete="off"></label>
        <label>${t("admin.password")}<input name="password" type="password" required minlength="8" autocomplete="new-password"></label>
        <label class="check"><input name="is_admin" type="checkbox"> ${t("admin.is_admin")}</label>
        <button class="btn primary" type="submit">${t("admin.create")}</button>
      </form>
    </section>
    <section class="card">
      <h2>${t("admin.inverters")}</h2>
      ${inverters.length
        ? `<table class="list">${inverters
            .map(
              (i) => `<tr>
                <td><strong>${esc(i.name || i.sn)}</strong><br><small class="muted mono">${esc(i.sn)}</small></td>
                <td><span class="badge ${i.online ? "ok" : "warn"}">${t(i.online ? "admin.online" : "admin.offline")}</span><br><small class="muted">${ago(now - i.last_seen)}</small></td>
                <td><small>${esc(i.users.join(", ") || "–")}</small></td>
              </tr>`
            )
            .join("")}</table>`
        : `<p class="muted">${t("admin.none_connected")}</p>`}
    </section>
    ${accessCard("api")}
    ${accessCard("export")}
    <section class="card">
      <h2>${t("legal.title")}</h2>
      <p class="muted hint">${t("legal.help")}</p>
      <form data-form="admin-legal">
        ${["imprint", "privacy"]
          .map(
            (kind) => `
          <h3>${t(`legal.${kind}`)}</h3>
          <label>${t("legal.url")}<input name="${kind}_url" type="url" value="${esc(legal[`${kind}_url`])}" placeholder="https://"></label>
          <label>${t("legal.html")}<textarea name="${kind}_html" rows="6" maxlength="50000">${esc(legal[`${kind}_html`])}</textarea></label>`
          )
          .join("")}
        <button class="btn primary" type="submit">${t("legal.save")}</button>
      </form>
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
    toast(t("pair.done"));
  },
  async share(data, form) {
    await api(`/api/inverters/${encodeURIComponent(state.sn)}/share`, { method: "POST", body: { username: data.username } });
    form.reset();
    toast(t("share.done", { name: data.username }));
    await renderShare();
  },
  async password(data) {
    await api("/api/me/password", { method: "POST", body: { current: data.current, new: data.new } });
    toast(t("password.done"));
    setView("live");
  },
  async "admin-legal"(data) {
    const res = await api("/api/admin/legal", { method: "POST", body: data });
    state.config.legal = res.legal;
    toast(t("legal.saved"));
    render();
  },
  async "api-key"(data, form) {
    const all = form.elements.all.checked;
    const res = await api("/api/keys", {
      method: "POST",
      body: {
        name: data.name,
        inverters: all ? "all" : [...form.querySelectorAll('input[name="sn"]:checked')].map((el) => el.value),
        json: form.elements.json.checked,
        metrics: form.elements.metrics.checked,
      },
    });
    state.newToken = res.token;
    await refreshKeysCount();
    render();
  },
  async "admin-access"(data) {
    await api(`/api/admin/${data.feature}`, { method: "POST", body: { mode: data.mode } });
    toast(t(`admin.${data.feature}_saved`));
    await refreshKeysCount();
    render();
  },
  async export(data, form) {
    const params = {
      inverters: form.elements.all.checked
        ? "all"
        : [...form.querySelectorAll('input[name="sn"]:checked')].map((el) => el.value).join(","),
      from: data.from,
      to: data.to,
      resolution: data.resolution,
      format: data.format,
      sep: data.sep,
    };
    await runExport(params, form.querySelector("button[type=submit]"));
  },
  async "admin-create"(data, form) {
    await api("/api/admin/users", {
      method: "POST",
      body: { username: data.username, password: data.password, is_admin: data.is_admin === "on" },
    });
    form.reset();
    toast(t("admin.created"));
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
    const password = prompt(t("admin.reset_prompt", { name: el.dataset.name }));
    if (!password) return;
    await api(`/api/admin/users/${el.dataset.user}/password`, { method: "POST", body: { password } });
    toast(t("admin.reset_done"));
  },
  async "copy-token"() {
    const input = document.querySelector("input.token");
    try {
      await navigator.clipboard.writeText(input.value);
    } catch {
      input.select();
      document.execCommand("copy");
    }
    toast(t("keys.copied"));
  },
  async "key-lock"(el) {
    await api(`/api/keys/${el.dataset.key}`, { method: "POST", body: { disabled: el.dataset.disabled === "1" } });
    await renderKeys();
  },
  async "key-delete"(el) {
    if (!confirm(t("keys.delete_confirm", { name: el.dataset.name }))) return;
    await api(`/api/keys/${el.dataset.key}`, { method: "DELETE" });
    await refreshKeysCount();
    if (state.me.api || state.me.api_keys) await renderKeys();
    else setView("live");
  },
  async "admin-key-lock"(el) {
    await api(`/api/admin/keys/${el.dataset.key}`, { method: "POST", body: { disabled: el.dataset.disabled === "1" } });
    await renderAdmin();
  },
  async "admin-key-delete"(el) {
    if (!confirm(t("admin.key_delete_confirm", { name: el.dataset.name, user: el.dataset.userName }))) return;
    await api(`/api/admin/keys/${el.dataset.key}`, { method: "DELETE" });
    await refreshAfterAdminChange();
  },
  async "admin-access"(el) {
    await api(`/api/admin/users/${el.dataset.user}/${el.dataset.feature}`, {
      method: "POST",
      body: { enabled: el.dataset.enabled === "1" },
    });
    await refreshAfterAdminChange();
  },
  async "export-full"(el) {
    const form = document.querySelector('form[data-form="export"]');
    const params = { inverters: "all", resolution: "all", format: form.elements.format.value, sep: form.elements.sep.value };
    await runExport(params, el);
  },
  async "admin-delete"(el) {
    if (!confirm(t("admin.delete_confirm", { name: el.dataset.name }))) return;
    await api(`/api/admin/users/${el.dataset.user}`, { method: "DELETE" });
    await renderAdmin();
  },
};

async function refreshAfterAdminChange() {
  await renderAdmin();
  const me = await api("/api/me");
  const changed =
    JSON.stringify(me.inverters) !== JSON.stringify(state.me.inverters) ||
    me.api !== state.me.api ||
    me.api_keys !== state.me.api_keys ||
    me.export !== state.me.export;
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
  if (el.dataset.change === "language") {
    setLanguage(el.value).then(() => (state.me ? render() : renderLogin(state.loginMode)));
  } else if (el.dataset.change === "select-inverter") {
    state.sn = el.value;
    state.snap = null;
    localStorage.setItem("rect.sn", state.sn);
    closeStream();
    setView(state.view);
  } else if (el.dataset.change === "export-preset" && el.value !== "custom") {
    const [from, to] = exportRange(el.value);
    el.form.elements.from.value = from;
    el.form.elements.to.value = to;
  } else if (el.dataset.change === "export-date") {
    el.form.elements.preset.value = "custom";
  } else if (el.dataset.change === "export-format") {
    el.form.querySelector("[data-csv]").hidden = el.value !== "csv";
  } else if (el.dataset.change === "key-all") {
    el.form.querySelectorAll('input[name="sn"]').forEach((box) => (box.disabled = el.checked));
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
