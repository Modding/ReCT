"use strict";

const VERSION = document.querySelector('meta[name="rect-version"]')?.content || "dev";
// Source code of this instance (AGPL-3.0: users of a network service get a link to the source).
const SOURCE_URL = "https://github.com/Modding/ReCT";
const OFFLINE_S = 600;
const LIVE_VIEWS = ["live", "history", "details"];
// Features the admin switches per instance or per user (see rect/access.py).
const FEATURES = ["api", "export", "notify", "economics", "forecast", "battery", "monitoring", "reports"];

const app = document.getElementById("app");
const state = {
  config: { allow_registration: false, brand: { name: "ReCT", footer: "", rev: "0", custom: false } },
  me: null,
  sn: null,
  view: "live",
  menuOpen: false,
  snap: null,
  snapAt: 0,
  source: null,
  day: localDate(new Date()),
  month: localDate(new Date()).slice(0, 7),
  year: new Date().getFullYear(),
  detailsFilter: "",
  eco: { mode: "month", period: localDate(new Date()).slice(0, 7) },
  fc: { day: 0, year: new Date().getFullYear() },
  rep: { mode: "month", period: localDate(new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)).slice(0, 7) },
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
  if (typeof text !== "string") return esc(key);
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
  const b = brand();
  // The source link always stays (AGPL-3.0), with or without branding.
  const source = `<a class="version" href="${SOURCE_URL}" target="_blank" rel="noopener">${b.custom ? `${esc(t("app.powered_by"))} ` : ""}ReCT ${esc(VERSION)}</a>`;
  const footer = b.footer ? `<span class="brand-footer">${esc(b.footer)}</span>` : "";
  return `<span class="footer-tools">${footer}${links}${languageSelect()}${source}</span>`;
}

function brand() {
  return state.config.brand || { name: "ReCT", footer: "", rev: "0", custom: false };
}

// Long instance names shrink so they stay between the PV and grid nodes. A presentation
// attribute, not a style attribute: the CSP blocks inline styles.
function brandMarkSize() {
  const length = brand().name.length;
  return length > 8 ? Math.max(6, Math.round((13 * 8) / length)) : 13;
}

function logoUrl() {
  return `/brand/logo?v=${encodeURIComponent(brand().rev)}`;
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

function historyStatus(h, now) {
  if (h.running) return t("history_import.running");
  if (h.requested) return t("history_import.waiting");
  if (!h.last_done) return t("history_import.never");
  return t("history_import.done", { samples: F0.format(h.samples), days: F0.format(h.days), ago: ago(now - h.last_done) });
}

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
        <img src="${logoUrl()}" alt="" class="login-logo">
        <h1>${esc(brand().name)}</h1>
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
      : esc(current ? current.name || current.sn : brand().name);
  const tab = (view, label) =>
    `<button class="tab${state.view === view ? " active" : ""}" data-action="view" data-view="${view}">${label}</button>`;
  const item = (view, label) => `<button class="menu-item" data-action="view" data-view="${view}">${label}</button>`;
  app.innerHTML = `
    <header class="bar">
      <img src="${logoUrl()}" class="bar-logo" alt="">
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
          ${state.me.notify ? item("notify", t("menu.notify")) : ""}
          ${state.me.economics && state.sn ? item("economics", t("menu.economics")) : ""}
          ${state.me.forecast && state.sn ? item("forecast", t("menu.forecast")) : ""}
          ${state.me.battery && state.sn ? item("battery", t("menu.battery")) : ""}
          ${state.me.monitoring && state.sn ? item("monitoring", t("menu.monitoring")) : ""}
          ${state.me.reports && state.sn ? item("report", t("menu.reports")) : ""}
          ${state.me.is_admin
            ? item("admin", t("menu.admin") + (state.me.open_pair_requests ? ` <span class="badge warn">${state.me.open_pair_requests}</span>` : ""))
            : ""}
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
    notify: renderNotify,
    economics: renderEconomics,
    forecast: renderForecast,
    battery: renderBattery,
    monitoring: renderMonitoring,
    report: renderReport,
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
      <text x="${C}" y="${C - 58}" class="brand-mark" font-size="${brandMarkSize()}">${esc(brand().name)}</text>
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
    // days with a clock change have 23 or 25 hours; the change is at night, before 6:00
    const xs = x(h === 0 ? data.start : data.end - (24 - h) * 3600);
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

// Bars for generation and consumption; each slot opens the period behind it.
// slots: { label, title, pv, house, prev, action, value }, energy in Wh; pv null: no data.
function energyChart(slots) {
  const hasPrev = slots.some((s) => s.prev != null);
  const ticks = niceTicks(0, Math.max(...slots.flatMap((s) => [s.pv, s.house, s.prev]).map((v) => (v || 0) / 1000), 0.1));
  const yMax = ticks[ticks.length - 1];
  const slot = (CW - PAD.l - 6) / slots.length;
  const y = (v) => CH - PAD.b - (v / yMax) * (CH - PAD.t - PAD.b);
  let svg = `<svg viewBox="0 0 ${CW} ${CH}" class="chart">`;
  for (const t of ticks) {
    svg += `<line x1="${PAD.l}" x2="${CW - 6}" y1="${y(t)}" y2="${y(t)}" class="grid-line"/>`;
    svg += `<text x="${PAD.l - 4}" y="${y(t) + 3}" class="tick" text-anchor="end">${F0.format(t)}</text>`;
  }
  svg += `<text x="4" y="10" class="tick">${t("common.kwh")}</text>`;
  const pad = Math.max(0.5, slot > 20 ? slot * 0.12 : 0.5);
  const w = Math.min(28, Math.max(1, slot / 2 - pad - 0.5));
  slots.forEach((s, i) => {
    const x0 = PAD.l + i * slot;
    const mid = x0 + slot / 2;
    let bars = "";
    if (s.pv != null) {
      const pv = s.pv / 1000;
      const house = (s.house || 0) / 1000;
      bars += `<rect x="${mid - w}" y="${y(pv)}" width="${w}" height="${CH - PAD.b - y(pv)}" class="col s-pv"/>`;
      bars += `<rect x="${mid}" y="${y(house)}" width="${w}" height="${CH - PAD.b - y(house)}" class="col s-house"/>`;
    }
    if (s.prev != null) bars += `<line x1="${mid - w - 1}" x2="${mid + 1}" y1="${y(s.prev / 1000)}" y2="${y(s.prev / 1000)}" class="prev-line"/>`;
    if (s.pv != null) {
      const text = `${s.title}: ${t("history.generation")} ${kwh(s.pv)} ${t("common.kwh")}, ${t("history.consumption")} ${kwh(s.house)} ${t("common.kwh")}`;
      svg += `<g class="slot" role="button" tabindex="0" data-action="${s.action}" data-value="${esc(s.value)}" aria-label="${esc(text)}"><title>${esc(text)}</title>
        <rect x="${x0}" y="${PAD.t}" width="${slot}" height="${CH - PAD.t}" class="slot-area"/>${bars}</g>`;
    } else svg += bars;
    if (s.label) svg += `<text x="${mid}" y="${CH - 6}" class="tick" text-anchor="middle">${esc(s.label)}</text>`;
  });
  svg += `</svg>`;
  const legend = [["s-pv", "generation"], ["s-house", "consumption"], ...(hasPrev ? [["s-prev", "prev_generation"]] : [])];
  return `${svg}<div class="legend">${legend
    .map(([cls, key]) => `<span class="legend-item"><i class="swatch ${cls}"></i>${t(`history.${key}`)}</span>`)
    .join("")}</div>`;
}

// Rows of the server as objects with their totals.
function energyRows(data) {
  return data.rows.map((r) => Object.fromEntries(data.fields.map((f, i) => [f, r[i]])));
}

function energyTiles(rows) {
  const sum = (field) => rows.reduce((a, r) => a + (r[field] || 0), 0);
  const house = sum("house_wh");
  const autarky = house > 0 ? Math.max(0, 100 * (1 - sum("import_wh") / house)) : null;
  const unit = t("common.kwh");
  return `<div class="tiles">
    ${tileHtml(t("today.generation"), kwh(sum("pv_wh")), unit)}
    ${tileHtml(t("today.consumption"), kwh(house), unit)}
    ${tileHtml(t("today.import"), kwh(sum("import_wh")), unit)}
    ${tileHtml(t("today.export"), kwh(sum("export_wh")), unit)}
    ${tileHtml(t("today.autarky"), autarky == null ? "–" : F0.format(autarky), "%")}</div>`;
}

function monthChart(data) {
  const rows = energyRows(data);
  if (!rows.length) return `<p class="muted center">${t("history.no_month")}</p>`;
  const byDay = Object.fromEntries(rows.map((r) => [r.day, r]));
  const [year, month] = data.month.split("-").map(Number);
  const slots = Array.from({ length: new Date(year, month, 0).getDate() }, (_, i) => {
    const day = `${data.month}-${String(i + 1).padStart(2, "0")}`;
    const r = byDay[day];
    return { label: i === 0 || (i + 1) % 5 === 0 ? String(i + 1) : "", title: dayLabel(day), action: "open-day", value: day,
      pv: r ? r.pv_wh || 0 : null, house: r && r.house_wh };
  });
  return energyChart(slots) + energyTiles(rows);
}

function yearChart(data, year) {
  const byMonth = Object.fromEntries(energyRows(data).map((r) => [r.month, r]));
  const rows = Object.values(byMonth).filter((r) => r.month.startsWith(`${year}-`));
  if (!rows.length) return `<p class="muted center">${t("history.no_year")}</p>`;
  const slots = Array.from({ length: 12 }, (_, i) => {
    const mm = String(i + 1).padStart(2, "0");
    const r = byMonth[`${year}-${mm}`];
    const prev = byMonth[`${year - 1}-${mm}`];
    const name = (style) => new Date(year, i, 1).toLocaleDateString(t("locale"), { month: style });
    return { label: name("short").slice(0, 3), title: `${name("long")} ${year}`, action: "open-month", value: `${year}-${mm}`,
      pv: r ? r.pv_wh || 0 : null, house: r && r.house_wh, prev: prev ? prev.pv_wh || 0 : null };
  });
  return energyChart(slots) + energyTiles(rows);
}

function yearsChart(data) {
  const years = {};
  for (const r of energyRows(data)) (years[r.month.slice(0, 4)] ||= []).push(r);
  const sum = (rows, field) => rows.reduce((a, r) => a + (r[field] || 0), 0);
  const slots = Object.entries(years).sort().map(([year, rows]) => (
    { label: year, title: year, action: "open-year", value: year, pv: sum(rows, "pv_wh"), house: sum(rows, "house_wh") }));
  if (!slots.length) return `<p class="muted center">${t("history.no_year")}</p>`;
  return energyChart(slots) + energyTiles(energyRows(data));
}

async function renderHistory(focus) {
  const [year, month] = state.month.split("-").map(Number);
  const monthName = new Intl.DateTimeFormat(t("locale"), { month: "long", year: "numeric" }).format(new Date(year, month - 1, 1));
  const step = (kind, title) => `
      <div class="card-head">
        <button class="icon-btn" data-action="${kind}-step" data-step="-1" aria-label="${esc(t(`history.prev_${kind}`))}">‹</button>
        ${title}
        <button class="icon-btn" data-action="${kind}-step" data-step="1" aria-label="${esc(t(`history.next_${kind}`))}">›</button>
      </div>`;
  const card = (kind, head) => `
    <section class="card">${head}
      <div id="${kind}-chart" class="muted center">${t("common.loading")}</div>
    </section>`;
  const parts = ["day", "month", "year", "years"];
  // Stepping keeps the old charts, faded, until the new ones are there, so the page does not jump.
  const old = Object.fromEntries(parts.map((k) => [k, document.getElementById(`${k}-chart`)?.innerHTML]));
  content().innerHTML =
    card("day", step("day", `<input type="date" value="${state.day}" data-change="day" aria-label="${esc(t("history.day"))}">`)) +
    card("month", step("month", `<strong>${esc(monthName)}</strong>`)) +
    card("year", step("year", `<strong>${state.year}</strong>`)) +
    card("years", `<div class="card-head"><strong>${t("history.all_years")}</strong></div>`);
  const show = (kind, html) => {
    const el = document.getElementById(`${kind}-chart`);
    el.className = "";
    el.innerHTML = html;
    return el;
  };
  for (const kind of parts) if (old[kind] != null) show(kind, old[kind]).className = "stale";
  if (focus) document.getElementById(`${focus}-chart`).closest(".card").scrollIntoView({ behavior: "smooth", block: "start" });
  const sn = encodeURIComponent(state.sn);
  const wanted = [state.sn, state.day, state.month, state.year].join();
  const [day, monthData, months] = await Promise.all([
    api(`/api/inverters/${sn}/day?date=${state.day}`),
    api(`/api/inverters/${sn}/month?month=${state.month}`),
    api(`/api/inverters/${sn}/months`),
  ]);
  if (state.view !== "history" || wanted !== [state.sn, state.day, state.month, state.year].join()) return;
  show("day", dayChart(day));
  show("month", monthChart(monthData));
  show("year", yearChart(months, state.year));
  show("years", yearsChart(months));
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
      <p class="muted hint">${t(state.me.is_admin ? "pair.hint_admin" : "pair.hint")}</p>
    </section>
    ${state.me.pair_requests.length
      ? `<section class="card">
          <h2>${t("pair.pending_title")}</h2>
          <p class="muted hint">${t("pair.pending_text")}</p>
          <table class="list">${state.me.pair_requests
            .map((sn) => `<tr><td class="mono">${esc(sn)}</td>
              <td><button class="btn small" data-action="pair-cancel" data-sn="${esc(sn)}">${t("pair.cancel")}</button></td></tr>`)
            .join("")}</table>
        </section>`
      : ""}`;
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

// ---------------------------------------------------------------- notifications

// Why push may not work here: "ok", "ios" (iPhone/iPad, only in the installed app),
// "denied" (blocked in the browser settings) or "unsupported".
function pushSupport() {
  if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
    const ios = /iphone|ipad|ipod/i.test(navigator.userAgent);
    const installed = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone;
    return ios && !installed ? "ios" : "unsupported";
  }
  return Notification.permission === "denied" ? "denied" : "ok";
}

// The active service worker registration. navigator.serviceWorker.ready never settles when
// registration failed (private windows, blocked workers), so wait at most a few seconds.
async function workerRegistration() {
  const timeout = new Promise((_, reject) => setTimeout(() => reject(new Error(t("notify.no_worker"))), 5000));
  return Promise.race([navigator.serviceWorker.ready, timeout]);
}

async function currentSubscription() {
  const reg = await navigator.serviceWorker.getRegistration();
  return reg ? reg.pushManager.getSubscription() : null;
}

function base64UrlBytes(text) {
  const base64 = (text + "=".repeat((4 - (text.length % 4)) % 4)).replace(/-/g, "+").replace(/_/g, "/");
  return Uint8Array.from(atob(base64), (c) => c.charCodeAt(0));
}

async function renderNotify() {
  if (!state.me.notify) return setView("live");
  content().innerHTML = `<section class="card muted center">${t("common.loading")}</section>`;
  const res = await api("/api/notify");
  const support = pushSupport();
  const sub = support === "ok" ? await currentSubscription().catch(() => null) : null;
  if (state.view !== "notify") return;
  state.vapid = res.vapid_public;
  const p = res.prefs;
  const options = (values, current, label) =>
    values.map((v) => `<option value="${v}"${v === current ? " selected" : ""}>${v ? label(v) : t("notify.off")}</option>`).join("");
  content().innerHTML = `
    <section class="card">
      <h2>${t("notify.device_title")}</h2>
      <p class="muted">${t("notify.device_intro")}</p>
      ${support === "ok"
        ? `<p>${t(sub ? "notify.device_on" : "notify.device_off")}</p>
           <button class="btn${sub ? "" : " primary"}" data-action="${sub ? "push-off" : "push-on"}">${t(sub ? "notify.disable" : "notify.enable")}</button>`
        : `<p class="muted">${t(`notify.support_${support}`)}</p>`}
      <p class="muted hint">${t("notify.devices", { n: res.devices })}</p>
    </section>
    <section class="card">
      <h2>${t("notify.rules_title")}</h2>
      <form data-form="notify">
        <label>${t("notify.offline")}<select name="offline_min">${options(res.offline_choices, p.offline_min, (n) => t("notify.minutes", { n }))}</select></label>
        <label class="check"><input name="faults" type="checkbox"${p.faults ? " checked" : ""}> ${t("notify.faults")}</label>
        <label>${t("notify.soc")}<select name="soc_below">${options(res.soc_choices, p.soc_below, (n) => t("notify.percent", { n }))}</select></label>
        ${Object.entries(res.switches)
          .map(([k, allowed]) => `<label class="check${allowed ? "" : " muted"}"><input name="${k}" type="checkbox" data-switch${p[k] && allowed ? " checked" : ""}${allowed ? "" : " disabled"}> ${t(`notify.${k}`)}${allowed ? "" : ` <small>(${t("notify.not_enabled")})</small>`}</label>`)
          .join("")}
        ${res.ntfy_server
          ? `<label>${t("notify.ntfy_topic")}<input name="ntfy_topic" value="${esc(p.ntfy_topic)}" maxlength="64" pattern="[A-Za-z0-9_\-]{16,64}" autocomplete="off" placeholder="${esc(t("notify.ntfy_placeholder"))}"></label>
             <button class="btn small" type="button" data-action="ntfy-random">${t("notify.ntfy_random")}</button>
             <p class="muted hint">${t("notify.ntfy_hint", { server: esc(res.ntfy_server) })}</p>`
          : ""}
        <button class="btn primary" type="submit">${t("notify.save")}</button>
      </form>
    </section>
    <section class="card">
      <h2>${t("notify.test_card")}</h2>
      <p class="muted">${t("notify.test_intro")}</p>
      <button class="btn" data-action="notify-test">${t("notify.test")}</button>
    </section>`;
}

// ---------------------------------------------------------------- insights

// A small chart over evenly spaced points: lines, grouped columns and dashed reference lines.
function seriesChart({ labels, lines = [], bars = [], refs = [], unit = "", zero = true, fmt = F1 }) {
  const n = labels.length;
  if (!n) return "";
  const values = [...lines, ...bars].flatMap((s) => s.v).concat(refs.map((r) => r.v)).filter((v) => v != null);
  if (!values.length) return "";
  const ticks = niceTicks(zero || bars.length ? Math.min(0, ...values) : Math.min(...values), Math.max(...values, zero ? 0.1 : -Infinity));
  const yMin = ticks[0];
  const yMax = ticks[ticks.length - 1];
  const slot = (CW - PAD.l - 6) / n;
  const x = (i) => PAD.l + slot * (i + 0.5);
  const y = (v) => CH - PAD.b - ((v - yMin) / (yMax - yMin || 1)) * (CH - PAD.t - PAD.b);
  let svg = `<svg viewBox="0 0 ${CW} ${CH}" class="chart">`;
  for (const tk of ticks) {
    svg += `<line x1="${PAD.l}" x2="${CW - 6}" y1="${y(tk)}" y2="${y(tk)}" class="${tk === 0 ? "axis-zero" : "grid-line"}"/>`;
    svg += `<text x="${PAD.l - 4}" y="${y(tk) + 3}" class="tick" text-anchor="end">${fmt.format(tk)}</text>`;
  }
  if (unit) svg += `<text x="4" y="10" class="tick">${esc(unit)}</text>`;
  const every = Math.max(1, Math.ceil(n / 8));
  labels.forEach((label, i) => {
    if (i % every === 0) svg += `<text x="${x(i)}" y="${CH - 6}" class="tick" text-anchor="middle">${esc(label)}</text>`;
  });
  const w = Math.max(1, (slot - 2) / Math.max(1, bars.length));
  bars.forEach((s, k) => {
    s.v.forEach((v, i) => {
      if (v == null) return;
      const x0 = PAD.l + slot * i + 1 + k * w;
      const top = y(Math.max(v, 0));
      svg += `<rect x="${x0}" y="${top}" width="${w}" height="${Math.abs(y(v) - y(0))}" class="col ${s.cls}"/>`;
    });
  });
  for (const r of refs) svg += `<line x1="${PAD.l}" x2="${CW - 6}" y1="${y(r.v)}" y2="${y(r.v)}" class="ref-line"/>`;
  for (const s of lines) {
    let d = "";
    let gap = true;
    s.v.forEach((v, i) => {
      if (v == null) {
        gap = true;
        return;
      }
      d += `${gap ? "M" : "L"}${x(i).toFixed(1)} ${y(v).toFixed(1)} `;
      gap = false;
    });
    svg += `<path d="${d}" class="series ${s.cls}"/>`;
  }
  svg += `</svg>`;
  const legend = [...bars, ...lines, ...refs.filter((r) => r.name)]
    .filter((s) => s.name)
    .map((s) => `<span class="legend-item"><i class="swatch ${s.cls || "s-ref"}"></i>${esc(s.name)}</span>`)
    .join("");
  return `${svg}<div class="legend">${legend}</div>`;
}

const tileHtml = (label, value, unit = "") =>
  `<div class="tile"><span class="tile-label">${label}</span><span class="tile-value">${value}${unit ? ` <small>${unit}</small>` : ""}</span></div>`;
const hourLabel = (ts) => new Date(ts * 1000).toLocaleTimeString(t("locale"), { hour: "2-digit", minute: "2-digit" });
const dayLabel = (iso) => new Date(`${iso}T00:00`).toLocaleDateString(t("locale"), { day: "2-digit", month: "2-digit" });
const percent = (ratio) => (ratio == null ? "–" : F0.format(ratio * 100));

async function renderForecast() {
  if (!state.me.forecast || !state.sn) return setView("live");
  content().innerHTML = `<section class="card muted center">${t("common.loading")}</section>`;
  const sn = encodeURIComponent(state.sn);
  const [fc, target, setupRes] = await Promise.all([
    api(`/api/inverters/${sn}/forecast`),
    api(`/api/inverters/${sn}/target?year=${state.fc.year}`),
    api(`/api/inverters/${sn}/plant`),
  ]);
  if (state.view !== "forecast") return;
  const setup = setupRes.setup;
  const day = fc.days[state.fc.day];
  const hasForecast = fc.days.some((d) => d.expected_wh != null);
  const windows = day.windows.length
    ? `<ul class="plain">${day.windows
        .map((w) => `<li>${t("forecast.window", { from: hourLabel(w.start), to: hourLabel(w.end), kw: F1.format(w.mean_w / 1000) })}</li>`)
        .join("")}</ul>`
    : `<p class="muted">${t("forecast.no_window")}</p>`;
  const forecastCard = !setup
    ? `<section class="card"><h2>${t("forecast.title")}</h2><p class="muted">${t("forecast.no_setup")}</p></section>`
    : !hasForecast
      ? `<section class="card"><h2>${t("forecast.title")}</h2><p class="muted">${t("forecast.pending")}</p></section>`
      : `<section class="card">
          <h2>${t("forecast.title")}</h2>
          <div class="chips">${fc.days
            .map((d, i) => `<button class="chip${state.fc.day === i ? " active" : ""}" data-action="fc-day" data-day="${i}">${t(i ? "forecast.tomorrow" : "forecast.today")}</button>`)
            .join("")}</div>
          <div class="tiles">
            ${tileHtml(t("forecast.expected"), kwh(day.expected_wh), t("common.kwh"))}
            ${state.fc.day === 0 ? tileHtml(t("forecast.actual"), kwh(day.actual_wh), t("common.kwh")) : ""}
          </div>
          ${seriesChart({
            labels: day.hours.map((h) => hourLabel(h.ts).slice(0, 2)),
            bars: [{ name: t("forecast.expected"), cls: "s-expected", v: day.hours.map((h) => (h.expected_w == null ? null : h.expected_w / 1000)) }],
            lines: [
              { name: t("forecast.actual"), cls: "s-pv", v: day.hours.map((h) => (h.actual_w == null ? null : h.actual_w / 1000)) },
              { name: t("forecast.usual_load"), cls: "s-house", v: day.hours.map((h) => (h.load_w == null ? null : h.load_w / 1000)) },
            ],
            unit: t("common.kw"),
          })}
          <h3>${t("forecast.windows_title")}</h3>
          ${windows}
          <p class="muted hint">${fc.accuracy ? t("forecast.accuracy", { pct: percent(fc.accuracy.ratio), days: fc.accuracy.days }) : ""} ${t("forecast.source")}</p>
        </section>`;
  const months = target.months;
  const targetCard = setup
    ? `<section class="card">
        <div class="card-head">
          <button class="icon-btn" data-action="fc-year" data-step="-1" aria-label="${esc(t("economics.prev"))}">‹</button>
          <strong>${t("forecast.target_title", { year: target.year })}</strong>
          <button class="icon-btn" data-action="fc-year" data-step="1" aria-label="${esc(t("economics.next"))}">›</button>
        </div>
        ${months.length && target.expected_year_kwh != null
          ? `${seriesChart({
              labels: months.map((m) => new Date(target.year, m.month - 1, 1).toLocaleDateString(t("locale"), { month: "short" })),
              bars: [
                { name: t("forecast.target"), cls: "s-expected", v: months.map((m) => m.expected_kwh) },
                { name: t("forecast.actual"), cls: "s-pv", v: months.map((m) => m.actual_kwh) },
              ],
              unit: t("common.kwh"),
              fmt: F0,
            })}
            <div class="tiles">
              ${tileHtml(t("forecast.target_year"), F0.format(target.expected_year_kwh), t("common.kwh"))}
              ${tileHtml(t("forecast.target_ratio"), percent(target.ratio), "%")}
            </div>
            <p class="muted hint">${t("forecast.target_hint")}</p>`
          : `<p class="muted">${t("forecast.target_pending")}</p>`}
      </section>`
    : "";
  const arrays = setup ? setup.arrays : [{ kwp: "", tilt: 30, azimuth: 180 }];
  const arrayRow = (a, i) => `
    <div class="array-row" data-array="${i}">
      <label>${t("forecast.kwp")}<input name="kwp" type="number" step="0.01" min="0.1" max="1000" value="${esc(a.kwp)}" required></label>
      <label>${t("forecast.tilt")}<input name="tilt" type="number" step="1" min="0" max="90" value="${esc(a.tilt)}" required></label>
      <label>${t("forecast.azimuth")}<input name="azimuth" type="number" step="1" min="0" max="360" value="${esc(a.azimuth)}" required></label>
    </div>`;
  content().innerHTML = `
    ${forecastCard}
    ${targetCard}
    <section class="card">
      <h2>${t("forecast.setup_title")}</h2>
      <p class="muted hint">${t("forecast.setup_intro")}</p>
      <form data-form="plant">
        <div class="array-row">
          <label>${t("forecast.lat")}<input name="lat" type="number" step="0.01" min="-90" max="90" value="${setup ? setup.lat : ""}" required></label>
          <label>${t("forecast.lon")}<input name="lon" type="number" step="0.01" min="-180" max="180" value="${setup ? setup.lon : ""}" required></label>
        </div>
        <button class="btn small" type="button" data-action="plant-locate">${t("forecast.locate")}</button>
        <h3>${t("forecast.arrays")}</h3>
        <div id="arrays">${arrays.map(arrayRow).join("")}</div>
        <div class="row">
          <button class="btn small" type="button" data-action="plant-add-array"${arrays.length >= setupRes.max_arrays ? " disabled" : ""}>${t("forecast.add_array")}</button>
          <button class="btn small" type="button" data-action="plant-remove-array"${arrays.length <= 1 ? " disabled" : ""}>${t("forecast.remove_array")}</button>
        </div>
        <p class="muted hint">${t("forecast.azimuth_hint")}</p>
        <label>${t("forecast.loss")}<input name="loss" type="number" step="1" min="0" max="50" value="${setup ? setup.loss : setupRes.default_loss}" required></label>
        <p class="muted hint">${t("forecast.privacy")}</p>
        <div class="row">
          <button class="btn primary" type="submit">${t("forecast.save")}</button>
          ${setup ? `<button class="btn danger" type="button" data-action="plant-delete">${t("forecast.delete")}</button>` : ""}
        </div>
      </form>
    </section>`;
}

async function renderBattery() {
  if (!state.me.battery || !state.sn) return setView("live");
  content().innerHTML = `<section class="card muted center">${t("common.loading")}</section>`;
  const res = await api(`/api/inverters/${encodeURIComponent(state.sn)}/battery`);
  if (state.view !== "battery") return;
  const c = res.current;
  if (!Object.keys(c).length && !res.days.length) {
    content().innerHTML = `<section class="card"><h2>${t("battery.title")}</h2><p class="muted">${t("battery.none")}</p></section>`;
    return;
  }
  const days = res.days;
  const monthKeys = Object.keys(res.cycles_per_month).sort().slice(-12);
  const calib = c.calib_ts ? new Date(c.calib_ts * 1000).toLocaleDateString(t("locale")) : "–";
  content().innerHTML = `
    <section class="card">
      <h2>${t("battery.title")}</h2>
      <div class="tiles">
        ${tileHtml(t("battery.soh"), percent(c.soh), "%")}
        ${tileHtml(t("battery.cycles"), c.cycles == null ? "–" : F0.format(c.cycles))}
        ${tileHtml(t("battery.capacity"), c.capacity_ah == null ? "–" : F1.format(c.capacity_ah), "Ah")}
        ${tileHtml(t("battery.temperature"), c.temperature == null ? "–" : F1.format(c.temperature), "°C")}
        ${tileHtml(t("battery.calibration"), calib)}
        ${tileHtml(t("battery.throughput"), c.used_wh == null ? "–" : F0.format(c.used_wh / 1000), t("common.kwh"))}
      </div>
      ${res.soh_per_year != null ? `<p class="hint">${t("battery.soh_trend", { pct: F1.format(res.soh_per_year * 100) })}</p>` : ""}
      <p class="muted hint">${t("battery.hint")}</p>
    </section>
    ${days.length > 1
      ? `<section class="card">
          <h2>${t("battery.soh_title")}</h2>
          ${seriesChart({ labels: days.map((d) => dayLabel(d.day)), lines: [{ name: t("battery.soh"), cls: "s-bat", v: days.map((d) => (d.soh == null ? null : d.soh * 100)) }], unit: "%", zero: false })}
        </section>
        <section class="card">
          <h2>${t("battery.temp_title")}</h2>
          ${seriesChart({
            labels: days.map((d) => dayLabel(d.day)),
            lines: [
              { name: t("battery.temp_max"), cls: "s-grid", v: days.map((d) => d.bat_temp_max) },
              { name: t("battery.temp_min"), cls: "s-bat", v: days.map((d) => d.bat_temp_min) },
            ],
            unit: "°C",
            zero: false,
          })}
        </section>`
      : `<section class="card"><p class="muted">${t("battery.collecting")}</p></section>`}
    ${monthKeys.length
      ? `<section class="card">
          <h2>${t("battery.cycles_title")}</h2>
          ${seriesChart({ labels: monthKeys.map((m) => m.slice(5) + "/" + m.slice(2, 4)), bars: [{ name: t("battery.cycles"), cls: "s-bat", v: monthKeys.map((m) => res.cycles_per_month[m]) }] })}
        </section>`
      : ""}`;
}

async function renderMonitoring() {
  if (!state.me.monitoring || !state.sn) return setView("live");
  content().innerHTML = `<section class="card muted center">${t("common.loading")}</section>`;
  const res = await api(`/api/inverters/${encodeURIComponent(state.sn)}/monitoring`);
  if (state.view !== "monitoring") return;
  const days = res.days;
  if (!days.length) {
    content().innerHTML = `<section class="card"><h2>${t("monitoring.title")}</h2><p class="muted">${t("monitoring.collecting")}</p></section>`;
    return;
  }
  const labels = days.map((d) => dayLabel(d.day));
  const rMin = days.map((d) => d.r_min).filter(Boolean).pop();
  const sum = (key) => days.reduce((a, d) => a + (d[key] || 0), 0);
  const lostDays = days.filter((d) => d.lost_wh != null);
  const limit = days.map((d) => d.limit_w).filter(Boolean).pop();
  const strings = res.strings;
  content().innerHTML = `
    <section class="card">
      <h2>${t("monitoring.iso_title")}</h2>
      ${seriesChart({
        labels,
        lines: [{ name: t("monitoring.iso_min"), cls: "s-pv", v: days.map((d) => (d.riso_min ? d.riso_min / 1e6 : null)) }],
        refs: rMin ? [{ v: rMin / 1e6, name: t("monitoring.iso_limit") }] : [],
        unit: "MΩ",
        fmt: F1,
      })}
      <p class="muted hint">${t("monitoring.iso_hint")}</p>
    </section>
    ${strings.length
      ? `<section class="card">
          <h2>${t("monitoring.strings_title")}</h2>
          ${seriesChart({
            labels: strings.map((d) => dayLabel(d.day)),
            lines: [
              { name: t("monitoring.string", { n: 1 }), cls: "s-pv", v: strings.map((d) => d.pv1_wh / 1000) },
              { name: t("monitoring.string", { n: 2 }), cls: "s-ext", v: strings.map((d) => d.pv2_wh / 1000) },
            ],
            unit: t("common.kwh"),
          })}
          <p class="muted hint">${t("monitoring.strings_hint")}</p>
        </section>`
      : ""}
    <section class="card">
      <h2>${t("monitoring.grid_title")}</h2>
      ${seriesChart({
        labels,
        lines: [{ name: t("monitoring.u_max"), cls: "s-grid", v: days.map((d) => d.u_max) }],
        refs: [{ v: res.u_high_v, name: t("monitoring.u_limit", { v: res.u_high_v }) }],
        unit: "V",
        zero: false,
        fmt: F0,
      })}
      <div class="tiles">
        ${tileHtml(t("monitoring.u_high_time"), F1.format(sum("u_high_s") / 3600), "h")}
        ${tileHtml(t("monitoring.limit"), limit ? F1.format(limit / 1000) : "–", t("common.kw"))}
        ${tileHtml(t("monitoring.limit_time"), F1.format(sum("limit_s") / 3600), "h")}
        ${tileHtml(t("monitoring.lost"), lostDays.length ? F1.format(sum("lost_wh") / 1000) : "–", t("common.kwh"))}
      </div>
      <p class="muted hint">${t("monitoring.grid_hint")}${res.has_forecast ? "" : ` ${t("monitoring.lost_needs_forecast")}`}</p>
    </section>`;
}

function periodStep(s, step) {
  if (s.mode === "year") {
    s.period = String(Number(s.period.slice(0, 4)) + step);
  } else {
    const [y, m] = s.period.split("-").map(Number);
    s.period = localDate(new Date(y, m - 1 + step, 1)).slice(0, 7);
  }
}

function periodLabel(s) {
  if (s.mode === "year") return s.period;
  const [y, m] = s.period.split("-").map(Number);
  return new Intl.DateTimeFormat(t("locale"), { month: "long", year: "numeric" }).format(new Date(y, m - 1, 1));
}

async function renderReport() {
  if (!state.me.reports || !state.sn) return setView("live");
  content().innerHTML = `<section class="card muted center">${t("common.loading")}</section>`;
  const r = await api(`/api/inverters/${encodeURIComponent(state.sn)}/report?period=${state.rep.period}`);
  if (state.view !== "report") return;
  const tot = r.totals;
  const prev = r.previous;
  const change = (a, b) => (a != null && b ? `${a >= b ? "+" : "−"}${F0.format(Math.abs((a / b - 1) * 100))} %` : "–");
  const head = `
    <div class="card-head no-print">
      <button class="icon-btn" data-action="rep-step" data-step="-1" aria-label="${esc(t("economics.prev"))}">‹</button>
      <strong>${esc(periodLabel(state.rep))}</strong>
      <button class="icon-btn" data-action="rep-step" data-step="1" aria-label="${esc(t("economics.next"))}">›</button>
    </div>
    <div class="chips no-print">${["month", "year"]
      .map((m) => `<button class="chip${state.rep.mode === m ? " active" : ""}" data-action="rep-mode" data-mode="${m}">${t(`economics.mode_${m}`)}</button>`)
      .join("")}</div>`;
  if (!tot) {
    content().innerHTML = `<section class="card">${head}<p class="muted">${t("report.none")}</p></section>`;
    return;
  }
  const row = (label, value) => `<tr><td>${label}</td><td class="num">${value}</td></tr>`;
  content().innerHTML = `
    <section class="card report">
      ${head}
      <h2>${t("report.title", { name: esc(r.name), period: esc(periodLabel(state.rep)) })}</h2>
      <div class="tiles">
        ${tileHtml(t("today.generation"), kwh(tot.pv_wh + tot.ext_wh), t("common.kwh"))}
        ${tileHtml(t("today.consumption"), kwh(tot.house_wh), t("common.kwh"))}
        ${tileHtml(t("today.import"), kwh(tot.import_wh), t("common.kwh"))}
        ${tileHtml(t("today.export"), kwh(tot.export_wh), t("common.kwh"))}
        ${tileHtml(t("economics.autarky"), percent(tot.autarky), "%")}
        ${tileHtml(t("economics.self_consumption"), percent(tot.self_consumption), "%")}
      </div>
      <table class="list">
        ${row(t("report.days"), tot.days)}
        ${row(t("report.previous"), prev ? `${kwh(prev.pv_wh + prev.ext_wh)} ${t("common.kwh")} (${change(tot.pv_wh + tot.ext_wh, prev.pv_wh + prev.ext_wh)})` : "–")}
        ${row(t("report.expected"), r.expected_kwh ? `${F0.format(r.expected_kwh)} ${t("common.kwh")} (${percent(tot.pv_wh / 1000 / r.expected_kwh)} %)` : "–")}
        ${row(t("report.best_day"), r.best_day ? `${new Date(`${r.best_day.day}T00:00`).toLocaleDateString(t("locale"))}: ${kwh(r.best_day.pv_wh)} ${t("common.kwh")}` : "–")}
        ${row(t("report.charge"), `${kwh(tot.charge_wh)} / ${kwh(tot.discharge_wh)} ${t("common.kwh")}`)}
        ${row(t("report.cycles"), r.battery.cycles == null ? "–" : F1.format(r.battery.cycles))}
        ${row(t("battery.soh"), r.battery.soh == null ? "–" : `${percent(r.battery.soh)} %`)}
        ${row(t("monitoring.u_max"), r.grid.u_max == null ? "–" : `${F0.format(r.grid.u_max)} V`)}
        ${row(t("monitoring.u_high_time"), `${F1.format(r.grid.u_high_s / 3600)} h`)}
        ${row(t("monitoring.limit_time"), `${F1.format(r.grid.limit_s / 3600)} h`)}
        ${row(t("monitoring.lost"), r.grid.lost_wh == null ? "–" : `${kwh(r.grid.lost_wh)} ${t("common.kwh")}`)}
        ${row(t("monitoring.iso_min"), r.riso_min ? `${F1.format(r.riso_min / 1e6)} MΩ` : "–")}
      </table>
      <p class="muted hint">${t("report.generated", { date: new Date().toLocaleDateString(t("locale")) })}</p>
      <button class="btn no-print" data-action="print">${t("report.print")}</button>
    </section>`;
}

// ---------------------------------------------------------------- economics

function euro(value) {
  if (value == null) return "–";
  return new Intl.NumberFormat(t("locale"), { style: "currency", currency: "EUR" }).format(value);
}

const share = (ratio) => (ratio == null ? "–" : `${F0.format(ratio * 100)} %`);

// Moves the economics period one month or year back or forward.
function ecoStep(step) {
  periodStep(state.eco, step);
}

function ecoLabel() {
  return periodLabel(state.eco);
}

function ecoRowLabel(key) {
  const parts = key.split("-").map(Number);
  const options = parts.length === 3 ? { day: "2-digit", weekday: "short" } : { month: "short" };
  return new Intl.DateTimeFormat(t("locale"), options).format(new Date(parts[0], parts[1] - 1, parts[2] || 1));
}

function tariffText(tariff) {
  const ct = (v) => `${F2.format(v)} ct/kWh`;
  if (tariff.kind === "fixed") return ct(tariff.price);
  if (tariff.kind === "tou") {
    const windows = tariff.windows.map((w) => `${w.from}–${w.to}: ${ct(w.price)}`).join(", ");
    return `${windows}; ${t("economics.tou_else")}: ${ct(tariff.price)}`;
  }
  const extras = [tariff.surcharge ? `+ ${ct(tariff.surcharge)}` : "", tariff.vat ? `+ ${F0.format(tariff.vat)} %` : ""].filter(Boolean).join(" ");
  return `${t(`economics.source_${tariff.source.replace("-", "_")}`)} ${extras}`.trim();
}

async function renderEconomics() {
  if (!state.me.economics || !state.sn) return setView("live");
  content().innerHTML = `<section class="card muted center">${t("common.loading")}</section>`;
  const sn = encodeURIComponent(state.sn);
  const [report, prices] = await Promise.all([
    api(`/api/inverters/${sn}/economics?period=${state.eco.period}`),
    api(`/api/inverters/${sn}/tariffs`),
  ]);
  if (state.view !== "economics") return;
  const total = report.total;
  const prev = report.previous;
  const tile = (label, value) => `<div class="tile"><span class="tile-label">${label}</span><span class="tile-value">${value}</span></div>`;
  const change = total && prev && total.benefit != null && prev.benefit
    ? t("economics.previous_change", { value: euro(prev.benefit), change: `${total.benefit >= prev.benefit ? "+" : "−"}${F0.format(Math.abs((total.benefit / prev.benefit - 1) * 100))} %` })
    : prev && prev.benefit != null ? t("economics.previous", { value: euro(prev.benefit) }) : "";
  const missingTariffs = !report.tariffs.import || !report.tariffs.export;
  const today = localDate(new Date());
  const tariffRows = (direction) =>
    prices.tariffs
      .filter((tr) => tr.direction === direction)
      .map((tr) => `<tr><td>${t("economics.from_date", { date: esc(new Date(`${tr.valid_from}T00:00`).toLocaleDateString(t("locale"))) })}<br><small class="muted">${t(`economics.kind_${tr.kind}`)}</small></td>
        <td>${esc(tariffText(tr))}</td>
        <td class="num"><button class="btn small danger" data-action="tariff-delete" data-id="${tr.id}">${t("economics.delete")}</button></td></tr>`)
      .join("") || `<tr><td class="muted" colspan="3">${t("economics.no_tariff")}</td></tr>`;
  const csv = prices.csv;
  const csvRange = csv.count
    ? t("economics.csv_range", {
        count: F0.format(csv.count),
        first: new Date(csv.first * 1000).toLocaleDateString(t("locale")),
        last: new Date((csv.last - 1) * 1000).toLocaleDateString(t("locale")),
      })
    : t("economics.csv_none");
  content().innerHTML = `
    <section class="card">
      <div class="card-head">
        <button class="icon-btn" data-action="eco-step" data-step="-1" aria-label="${esc(t("economics.prev"))}">‹</button>
        <strong>${esc(ecoLabel())}</strong>
        <button class="icon-btn" data-action="eco-step" data-step="1" aria-label="${esc(t("economics.next"))}">›</button>
      </div>
      <div class="chips eco-modes">
        ${["month", "year"]
          .map((m) => `<button class="chip${state.eco.mode === m ? " active" : ""}" data-action="eco-mode" data-mode="${m}">${t(`economics.mode_${m}`)}</button>`)
          .join("")}
      </div>
      ${total
        ? `<div class="tiles">
            ${tile(t("economics.benefit"), euro(total.benefit))}
            ${tile(t("economics.savings"), euro(total.savings))}
            ${tile(t("economics.revenue"), euro(total.revenue))}
            ${tile(t("economics.cost"), euro(total.cost))}
            ${tile(t("economics.autarky"), share(total.autarky))}
            ${tile(t("economics.self_consumption"), share(total.self_consumption))}
          </div>
          ${change ? `<p class="muted hint">${change}</p>` : ""}
          ${total.estimated ? `<p class="muted hint">${t("economics.estimated")}</p>` : ""}`
        : `<p class="muted">${t("economics.no_data")}</p>`}
      ${missingTariffs ? `<p class="muted hint">${t("economics.missing_tariffs")}</p>` : ""}
      <p class="muted hint">${t("economics.explain")}</p>
    </section>
    ${report.rows.length
      ? `<section class="card">
          <table class="list">
            <tr><th></th><th>${t("economics.col_generation")}</th><th>${t("economics.col_house")}</th><th>${t("economics.col_import")}</th><th>${t("economics.col_export")}</th><th>${t("economics.col_benefit")}</th></tr>
            ${report.rows
              .map((r) => `<tr><td class="nowrap">${esc(ecoRowLabel(r.key))}${r.estimated ? " *" : ""}</td>
                <td class="num">${kwh(r.generation_wh)}</td><td class="num">${kwh(r.house_wh)}</td>
                <td class="num">${kwh(r.import_wh)}</td><td class="num">${kwh(r.export_wh)}</td>
                <td class="num">${euro(r.benefit)}</td></tr>`)
              .join("")}
          </table>
          <p class="muted hint">${t("economics.table_unit")}</p>
        </section>`
      : ""}
    <section class="card">
      <h2>${t("economics.tariffs_title")}</h2>
      <h3>${t("economics.direction_import")}</h3>
      <table class="list">${tariffRows("import")}</table>
      <h3>${t("economics.direction_export")}</h3>
      <table class="list">${tariffRows("export")}</table>
    </section>
    <section class="card">
      <h2>${t("economics.add_title")}</h2>
      <form data-form="tariff">
        <label>${t("economics.direction")}<select name="direction">
          ${["import", "export"].map((d) => `<option value="${d}">${t(`economics.direction_${d}`)}</option>`).join("")}
        </select></label>
        <label>${t("economics.valid_from")}<input name="valid_from" type="date" value="${today}" required></label>
        <label>${t("economics.kind")}<select name="kind" data-change="tariff-kind">
          ${["fixed", "tou", "dynamic"].map((k) => `<option value="${k}">${t(`economics.kind_${k}`)}</option>`).join("")}
        </select></label>
        <label data-kind="fixed tou"><span data-kind="fixed">${t("economics.price")}</span><span data-kind="tou" hidden>${t("economics.price_else")}</span>
          <input name="price" type="number" step="0.01" min="0" max="1000" inputmode="decimal"></label>
        <fieldset data-kind="tou" hidden>
          <legend>${t("economics.windows")}</legend>
          ${[0, 1, 2]
            .map((i) => `<div class="row dates">
              <label>${t("economics.window_from")}<input name="w${i}_from" type="time"></label>
              <label>${t("economics.window_to")}<input name="w${i}_to" type="time"></label>
              <label>${t("economics.window_price")}<input name="w${i}_price" type="number" step="0.01" min="0" max="1000" inputmode="decimal"></label>
            </div>`)
            .join("")}
          <p class="muted hint">${t("economics.windows_hint")}</p>
        </fieldset>
        <div data-kind="dynamic" hidden>
          <label>${t("economics.source")}<select name="source">
            ${prices.sources.map((s) => `<option value="${s}">${t(`economics.source_${s.replace("-", "_")}`)}</option>`).join("")}
          </select></label>
          <div class="row dates">
            <label>${t("economics.surcharge")}<input name="surcharge" type="number" step="0.01" value="0" inputmode="decimal"></label>
            <label>${t("economics.vat")}<input name="vat" type="number" step="0.1" min="0" max="100" value="0" inputmode="decimal"></label>
          </div>
          <p class="muted hint">${t("economics.dynamic_hint")}</p>
        </div>
        <button class="btn primary" type="submit">${t("economics.add")}</button>
      </form>
    </section>
    <section class="card">
      <h2>${t("economics.csv_title")}</h2>
      <p class="muted">${t("economics.csv_intro")}</p>
      <pre class="mono code">2026-12-01T00:00;31,25
2026-12-01T01:00;29,80</pre>
      <p class="muted hint">${csvRange}</p>
      <div class="row">
        <label class="btn">${t("economics.csv_upload")}<input type="file" accept=".csv,text/csv,text/plain" data-change="prices-file" hidden></label>
        ${csv.count ? `<button class="btn danger" data-action="prices-delete">${t("economics.csv_delete")}</button>` : ""}
      </div>
    </section>`;
}

async function refreshKeysCount() {
  state.me = await api("/api/me");
}

async function renderAdmin() {
  content().innerHTML = `<section class="card muted center">${t("common.loading")}</section>`;
  const [users, inverters, pairRequests, legal, ntfy, openMeteo, brandSettings, ...featureSettings] = await Promise.all([
    api("/api/admin/users"),
    api("/api/admin/inverters"),
    api("/api/admin/pair-requests"),
    api("/api/admin/legal"),
    api("/api/admin/ntfy"),
    api("/api/admin/open-meteo"),
    api("/api/admin/brand"),
    ...FEATURES.map((f) => api(`/api/admin/${f}`)),
  ]);
  const modes = Object.fromEntries(FEATURES.map((f, i) => [f, featureSettings[i].mode]));
  // Badge and grant button of a feature the admin enables per user ("selected").
  const badge = (u, feature) =>
    modes[feature] === "selected" && u[`${feature}_enabled`] ? ` <span class="badge ok">${t(`admin.${feature}_badge`)}</span>` : "";
  const grant = (u, feature) =>
    modes[feature] === "selected"
      ? `<button class="btn small" data-action="admin-access" data-feature="${feature}" data-user="${u.id}" data-enabled="${u[`${feature}_enabled`] ? 0 : 1}">${t(u[`${feature}_enabled`] ? `admin.${feature}_revoke` : `admin.${feature}_grant`)}</button>`
      : "";
  const accessCard = (feature, extra = "") => `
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
      ${extra}
    </section>`;
  const ntfyForm = `
    <form data-form="admin-ntfy" class="sub-form">
      <label>${t("admin.ntfy_url")}<input name="url" type="url" value="${esc(ntfy.url)}" placeholder="https://ntfy.sh"></label>
      <p class="muted hint">${t("admin.ntfy_help")}</p>
      <button class="btn" type="submit">${t("admin.ntfy_save")}</button>
    </form>`;
  const weatherForm = `
    <form data-form="admin-open-meteo" class="sub-form">
      <label>${t("admin.open_meteo_key")}<input name="key" type="password" autocomplete="off" ${openMeteo.source === "env" ? "disabled" : ""}
        placeholder="${openMeteo.key_set ? t("admin.open_meteo_key_set") : t("admin.open_meteo_key_none")}"></label>
      <p class="muted hint">${openMeteo.source === "env" ? t("admin.open_meteo_env") : t("admin.open_meteo_help")}
        <a href="https://open-meteo.com/en/pricing" target="_blank" rel="noopener noreferrer">open-meteo.com</a></p>
      ${openMeteo.source === "env" ? "" : `<button class="btn" type="submit">${t("admin.open_meteo_save")}</button>
        ${openMeteo.key_set ? `<button class="btn" type="button" data-action="open-meteo-clear">${t("admin.open_meteo_clear")}</button>` : ""}`}
    </form>`;
  if (state.view !== "admin") return;
  const label = (sn) => {
    const inv = inverters.find((i) => i.sn === sn);
    return inv && inv.name ? `${inv.name} (${sn})` : sn;
  };
  const options = inverters.map((i) => `<option value="${esc(i.sn)}">${esc(label(i.sn))}</option>`).join("");
  const now = Date.now() / 1000;
  const requestsCard = pairRequests.length
    ? `<section class="card">
        <h2>${t("admin.pair_requests")}</h2>
        <p class="muted hint">${t("admin.pair_requests_help")}</p>
        <table class="list">${pairRequests
          .map(
            (q) => `<tr>
              <td><strong>${esc(q.username)}</strong><br><small class="muted">${ago(now - q.created_at)}</small></td>
              <td>${esc(q.name || q.sn)}<br><small class="muted mono">${esc(q.sn)}</small></td>
              <td><span class="badge ${q.online ? "ok" : "warn"}">${t(q.online ? "admin.online" : "admin.offline")}</span>
                ${q.peer ? `<br><small class="muted mono">${esc(q.peer)}</small>` : ""}
                ${q.first_seen ? `<br><small class="muted">${t("admin.first_seen", { ago: ago(now - q.first_seen) })}</small>` : ""}</td>
            </tr>
            <tr><td colspan="3">
              ${q.owners.length ? `<small class="muted">${t("admin.pair_owned", { names: esc(q.owners.join(", ")) })}</small><br>` : ""}
              <button class="btn small primary" data-action="admin-pair" data-approve="1" data-user="${q.user_id}" data-sn="${esc(q.sn)}">${t("admin.pair_approve")}</button>
              <button class="btn small danger" data-action="admin-pair" data-approve="0" data-user="${q.user_id}" data-sn="${esc(q.sn)}">${t("admin.pair_reject")}</button>
            </td></tr>`
          )
          .join("")}</table>
      </section>`
    : "";
  content().innerHTML = `
    ${requestsCard}
    <section class="card">
      <h2>${t("admin.users")}</h2>
      ${users
        .map(
          (u) => `
        <div class="admin-user">
          <div class="row"><strong>${esc(u.username)}</strong>${u.is_admin ? ` <span class="badge idle">${t("admin.admin_badge")}</span>` : ""}${FEATURES.map((f) => badge(u, f)).join("")}</div>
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
            ${FEATURES.map((f) => grant(u, f)).join("")}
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
              </tr>
              <tr><td colspan="3">${!i.registered
                ? `<span class="badge warn">${t("admin.unregistered")}</span> <small class="muted">${t("admin.unregistered_help")}</small></td></tr>`
                : `<small class="muted">${historyStatus(i.history, now)}</small>
                ${i.history.running || i.history.requested ? "" : `<button class="btn small" data-action="history-import" data-sn="${esc(i.sn)}">${t("history_import.start")}</button>`}
                ${i.has_slaves ? `<label class="btn small">${t("history_import.slave_upload")}<input type="file" accept=".json,application/json" data-change="slave-history" data-sn="${esc(i.sn)}" hidden></label>` : ""}</td></tr>`}`
            )
            .join("")}</table>`
        : `<p class="muted">${t("admin.none_connected")}</p>`}
    </section>
    ${accessCard("api")}
    ${accessCard("export")}
    ${accessCard("notify", ntfyForm)}
    ${accessCard("economics")}
    ${accessCard("forecast", weatherForm)}
    ${accessCard("battery")}
    ${accessCard("monitoring")}
    ${accessCard("reports")}
    ${brandCard(brandSettings)}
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

function brandCard(s) {
  const colors = s.colors || {};
  const colorInput = (name, value, placeholder) =>
    `<input name="${name}" value="${esc(value || "")}" placeholder="${esc(placeholder)}" pattern="#[0-9a-fA-F]{6}" maxlength="7" autocomplete="off" class="mono">`;
  const modeFields = (mode) => `
    <h3>${t(`brand.mode_${mode}`)}</h3>
    <div class="row dates">
      ${["bg", "card", "text"]
        .map((key) => `<label>${t(`brand.color_${key}`)}${colorInput(`${mode}_${key}`, (colors[mode] || {})[key], s.defaults[mode][key])}</label>`)
        .join("")}
    </div>`;
  return `
    <section class="card">
      <h2>${t("brand.title")}</h2>
      <p class="muted hint">${t("brand.help")}</p>
      <form data-form="admin-brand">
        <label>${t("brand.name")}<input name="name" maxlength="40" value="${esc(s.name === s.default_name ? "" : s.name)}" placeholder="${esc(s.default_name)}"></label>
        <label>${t("brand.footer")}<input name="footer" maxlength="200" value="${esc(s.footer)}" placeholder="${esc(t("brand.footer_placeholder"))}"></label>
        <label>${t("brand.color_accent")}${colorInput("accent", colors.accent, s.defaults.accent)}</label>
        ${modeFields("light")}
        ${modeFields("dark")}
        <p class="muted hint">${t("brand.colors_hint")}</p>
        <button class="btn primary" type="submit">${t("brand.save")}</button>
      </form>
      <div class="sub-form">
        <h3>${t("brand.logo")}</h3>
        <img src="${logoUrl()}" alt="" class="brand-preview">
        <div class="row">
          <label class="btn">${t("brand.logo_upload")}<input type="file" accept="image/png,image/jpeg,image/webp" data-change="brand-logo" hidden></label>
          ${s.has_logo ? `<button class="btn danger" data-action="brand-logo-delete">${t("brand.logo_delete")}</button>` : ""}
        </div>
        <p class="muted hint">${t("brand.logo_hint")}</p>
      </div>
    </section>`;
}

const forms = {
  async plant(data, form) {
    const arrays = [...form.querySelectorAll("#arrays .array-row")].map((row) => ({
      kwp: Number(row.querySelector("[name=kwp]").value),
      tilt: Number(row.querySelector("[name=tilt]").value),
      azimuth: Number(row.querySelector("[name=azimuth]").value),
    }));
    await api(`/api/inverters/${encodeURIComponent(state.sn)}/plant`, {
      method: "POST",
      body: { lat: Number(data.lat), lon: Number(data.lon), loss: Number(data.loss), arrays },
    });
    toast(t("forecast.saved"));
    await renderForecast();
  },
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
    if (res.pending) {
      state.me = await api("/api/me");
      render();
      toast(t("pair.requested"));
      return;
    }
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
  async notify(data, form) {
    await api("/api/notify", {
      method: "POST",
      body: {
        offline_min: Number(data.offline_min),
        faults: form.elements.faults.checked,
        soc_below: Number(data.soc_below),
        ...Object.fromEntries(Array.from(form.querySelectorAll("input[data-switch]"), (el) => [el.name, el.checked])),
        ntfy_topic: data.ntfy_topic || "",
        lang: state.lang,
      },
    });
    toast(t("notify.saved"));
  },
  async tariff(data) {
    const number = (v) => (v === "" || v == null ? null : Number(String(v).replace(",", ".")));
    const body = { direction: data.direction, valid_from: data.valid_from, kind: data.kind };
    if (data.kind !== "dynamic") body.price = number(data.price);
    if (data.kind === "tou") {
      body.windows = [0, 1, 2]
        .filter((i) => data[`w${i}_from`] && data[`w${i}_to`])
        .map((i) => ({ from: data[`w${i}_from`], to: data[`w${i}_to`], price: number(data[`w${i}_price`]) }));
    }
    if (data.kind === "dynamic") {
      body.source = data.source;
      body.surcharge = number(data.surcharge) ?? 0;
      body.vat = number(data.vat) ?? 0;
    }
    await api(`/api/inverters/${encodeURIComponent(state.sn)}/tariffs`, { method: "POST", body });
    toast(t("economics.saved"));
    await renderEconomics();
  },
  async "admin-brand"(data) {
    const mode = (m) => ({ bg: data[`${m}_bg`], card: data[`${m}_card`], text: data[`${m}_text`] });
    const res = await api("/api/admin/brand", {
      method: "POST",
      body: { name: data.name, footer: data.footer, colors: { accent: data.accent, light: mode("light"), dark: mode("dark") } },
    });
    state.config.brand = res.brand;
    toast(t("brand.saved"));
    setTimeout(() => location.reload(), 800); // new title, colours and icons
  },
  async "admin-open-meteo"(data) {
    if (!data.key.trim()) return;
    await api("/api/admin/open-meteo", { method: "POST", body: { key: data.key } });
    toast(t("admin.open_meteo_saved"));
    renderAdmin();
  },
  async "admin-ntfy"(data) {
    await api("/api/admin/ntfy", { method: "POST", body: { url: data.url } });
    toast(t("admin.ntfy_saved"));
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
  "fc-day"(el) {
    state.fc.day = Number(el.dataset.day);
    renderForecast().catch((err) => toast(err.message));
  },
  "fc-year"(el) {
    state.fc.year += Number(el.dataset.step);
    renderForecast().catch((err) => toast(err.message));
  },
  "plant-locate"(el) {
    if (!navigator.geolocation) return toast(t("forecast.locate_failed"));
    el.disabled = true;
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        const form = el.closest("form");
        form.elements.lat.value = pos.coords.latitude.toFixed(2);
        form.elements.lon.value = pos.coords.longitude.toFixed(2);
        el.disabled = false;
      },
      () => {
        toast(t("forecast.locate_failed"));
        el.disabled = false;
      },
      { maximumAge: 600000, timeout: 15000 },
    );
  },
  "plant-add-array"(el) {
    const list = document.getElementById("arrays");
    const row = list.lastElementChild.cloneNode(true);
    row.querySelector("[name=kwp]").value = "";
    list.append(row);
    el.disabled = list.children.length >= 6;
    el.nextElementSibling.disabled = false;
  },
  "plant-remove-array"(el) {
    const list = document.getElementById("arrays");
    if (list.children.length > 1) list.lastElementChild.remove();
    el.disabled = list.children.length <= 1;
    el.previousElementSibling.disabled = false;
  },
  async "plant-delete"() {
    if (!confirm(t("forecast.delete_confirm"))) return;
    await api(`/api/inverters/${encodeURIComponent(state.sn)}/plant`, { method: "DELETE" });
    await renderForecast();
  },
  "rep-mode"(el) {
    const s = state.rep;
    const lastMonth = localDate(new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)).slice(0, 7);
    s.mode = el.dataset.mode;
    if (s.mode === "year") s.period = s.period.slice(0, 4);
    else if (s.period.length === 4) s.period = s.period === lastMonth.slice(0, 4) ? lastMonth : `${s.period}-12`;
    renderReport().catch((err) => toast(err.message));
  },
  "rep-step"(el) {
    periodStep(state.rep, Number(el.dataset.step));
    renderReport().catch((err) => toast(err.message));
  },
  print() {
    window.print();
  },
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
    // This device stops getting the account's notifications, and forgets the last system.
    try {
      const sub = "serviceWorker" in navigator ? await currentSubscription() : null;
      if (sub) {
        await api("/api/notify/unsubscribe", { method: "POST", body: { endpoint: sub.endpoint } });
        await sub.unsubscribe();
      }
    } catch {
      // logging out must work without push
    }
    localStorage.removeItem("rect.sn");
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
  "year-step"(el) {
    state.year += Number(el.dataset.step);
    return renderHistory();
  },
  "open-day"(el) {
    state.day = el.dataset.value;
    return renderHistory("day");
  },
  "open-month"(el) {
    state.month = el.dataset.value;
    return renderHistory("month");
  },
  "open-year"(el) {
    state.year = Number(el.dataset.value);
    return renderHistory("year");
  },
  async "history-import"(el) {
    if (!confirm(t("history_import.confirm"))) return;
    await api(`/api/admin/inverters/${encodeURIComponent(el.dataset.sn)}/history`, { method: "POST", body: {} });
    toast(t("history_import.queued"));
    await refreshAfterAdminChange();
  },
  async "admin-link"(el) {
    const select = document.querySelector(`select[data-link-select="${el.dataset.user}"]`);
    await api("/api/admin/links", { method: "POST", body: { user_id: Number(el.dataset.user), sn: select.value } });
    await refreshAfterAdminChange();
  },
  "ntfy-random"(el) {
    const chars = "abcdefghijkmnopqrstuvwxyz23456789";
    const bytes = crypto.getRandomValues(new Uint8Array(20));
    el.form.elements.ntfy_topic.value = "rect-" + Array.from(bytes, (b) => chars[b % chars.length]).join("");
  },
  async "open-meteo-clear"() {
    await api("/api/admin/open-meteo", { method: "POST", body: { key: "" } });
    toast(t("admin.open_meteo_cleared"));
    renderAdmin();
  },
  async "pair-cancel"(el) {
    await api(`/api/pair/${encodeURIComponent(el.dataset.sn)}`, { method: "DELETE" });
    state.me = await api("/api/me");
    render();
  },
  async "admin-pair"(el) {
    const path = `/api/admin/pair-requests/${el.dataset.user}/${encodeURIComponent(el.dataset.sn)}`;
    await api(path, el.dataset.approve === "1" ? { method: "POST", body: {} } : { method: "DELETE" });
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
  async "push-on"() {
    if ((await Notification.requestPermission()) !== "granted") {
      toast(t("notify.permission_denied"));
      return renderNotify();
    }
    const reg = await workerRegistration();
    const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: base64UrlBytes(state.vapid) });
    await api("/api/notify/subscribe", { method: "POST", body: sub.toJSON() });
    toast(t("notify.enabled"));
    await renderNotify();
  },
  async "push-off"() {
    const sub = await currentSubscription();
    if (sub) {
      await api("/api/notify/unsubscribe", { method: "POST", body: { endpoint: sub.endpoint } });
      await sub.unsubscribe();
    }
    toast(t("notify.disabled"));
    await renderNotify();
  },
  async "notify-test"(el) {
    el.disabled = true;
    try {
      const res = await api("/api/notify/test", { method: "POST", body: { lang: state.lang } });
      toast(t("notify.test_sent", { n: res.sent }));
    } finally {
      el.disabled = false;
    }
  },
  "eco-mode"(el) {
    const current = localDate(new Date());
    const period = state.eco.period;
    state.eco.mode = el.dataset.mode;
    if (el.dataset.mode === "year") state.eco.period = period.slice(0, 4);
    else if (period.length === 4) state.eco.period = period === current.slice(0, 4) ? current.slice(0, 7) : `${period}-12`;
    renderEconomics().catch((err) => toast(err.message));
  },
  "eco-step"(el) {
    ecoStep(Number(el.dataset.step));
    renderEconomics().catch((err) => toast(err.message));
  },
  async "tariff-delete"(el) {
    if (!confirm(t("economics.delete_confirm"))) return;
    await api(`/api/inverters/${encodeURIComponent(state.sn)}/tariffs/${el.dataset.id}`, { method: "DELETE" });
    await renderEconomics();
  },
  async "prices-delete"() {
    if (!confirm(t("economics.csv_delete_confirm"))) return;
    await api(`/api/inverters/${encodeURIComponent(state.sn)}/prices`, { method: "DELETE" });
    await renderEconomics();
  },
  async "brand-logo-delete"() {
    if (!confirm(t("brand.logo_delete_confirm"))) return;
    await api("/api/admin/brand/logo", { method: "DELETE" });
    location.reload();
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
    me.open_pair_requests !== state.me.open_pair_requests ||
    FEATURES.some((f) => me[f] !== state.me[f]);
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

// Bars of a chart are no real buttons: Enter and Space need a hand.
document.addEventListener("keydown", (event) => {
  const el = event.target.closest?.("g[data-action]");
  if (!el || (event.key !== "Enter" && event.key !== " ")) return;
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
  } else if (el.dataset.change === "tariff-kind") {
    el.form.querySelectorAll("[data-kind]").forEach((node) => (node.hidden = !node.dataset.kind.split(" ").includes(el.value)));
  } else if (el.dataset.change === "prices-file" && el.files.length) {
    const file = el.files[0];
    el.value = "";
    file
      .text()
      .then((csv) => api(`/api/inverters/${encodeURIComponent(state.sn)}/prices`, { method: "POST", body: { csv } }))
      .then((res) => {
        toast(t("economics.csv_done", { n: F0.format(res.rows) }));
        return renderEconomics();
      })
      .catch((err) => toast(err.message));
  } else if (el.dataset.change === "brand-logo" && el.files.length) {
    const file = el.files[0];
    el.value = "";
    new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(new Error(t("errors.brand_logo_invalid")));
      reader.readAsDataURL(file);
    })
      .then((image) => api("/api/admin/brand/logo", { method: "POST", body: { image } }))
      .then(() => location.reload())
      .catch((err) => toast(err.message));
  } else if (el.dataset.change === "slave-history" && el.files.length) {
    const file = el.files[0];
    el.value = "";
    file
      .text()
      .then((content) => {
        let body;
        try {
          body = JSON.parse(content);
        } catch {
          throw new Error(t("errors.invalid_file"));
        }
        return api(`/api/admin/inverters/${encodeURIComponent(el.dataset.sn)}/slave-history`, { method: "POST", body });
      })
      .then((res) => {
        toast(t("history_import.slave_done", { slave: res.slave, samples: F0.format(res.samples), days: F0.format(res.days), day_totals: F0.format(res.day_totals) }));
        return refreshAfterAdminChange();
      })
      .catch((err) => toast(err.message));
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
