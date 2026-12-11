"use strict";

// The page: plain JavaScript, no libraries, nothing fetched from anywhere but the device.
// Everything the device sends is put on the page as text, never as markup.

const main = document.getElementById("main");
const badge = document.getElementById("state");
const lost = document.getElementById("lost");
const dialog = document.getElementById("detail");
const REFRESH = 3000;  // ms between looks at the device's status

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs || {})) {
    if (name === "class") el.className = value;
    else if (name.startsWith("on")) el.addEventListener(name.slice(2), value);
    else if (value === true) el.setAttribute(name, "");
    else if (value !== false && value != null) el.setAttribute(name, value);
  }
  for (const child of children.flat(Infinity)) {
    if (child != null && child !== false) el.append(child);
  }
  return el;
}

class SignedOut extends Error {}

async function api(path) {
  const answer = await fetch(path, {credentials: "same-origin"});
  if (answer.status === 401) {  // the server was restarted: its token and this sign-in are gone
    location.assign("/login");
    throw new SignedOut();
  }
  const data = await answer.json();
  if (!answer.ok) throw new Error(data.error || answer.statusText);
  return data;
}

function size(bytes) {
  return bytes < 1000 ? `${bytes} B` : bytes < 1e6 ? `${(bytes / 1000).toFixed(1)} kB` : `${(bytes / 1e6).toFixed(1)} MB`;
}

// ---- status ----

let overview = null;
let statusShape = "";  // which rows the status page has; while it stays the same only their text is updated
let statusCells = new Map();
let processesOpen = false;

function showState(state) {
  const [text, tone] = !state.known ? ["openpilot isn't running", "dim"]
    : state.always_offroad ? ["Always Offroad", "warn"]
    : state.offroad ? ["Offroad", "ok"] : ["Onroad", "warn"];
  badge.textContent = text;
  badge.className = `badge ${tone}`;
  badge.hidden = false;
}

function processText(p) {
  if (p.running) return ["running", p.wanted ? "" : "warn"];
  if (p.wanted) return [p.exit ? `not running (exit ${p.exit})` : "not running", "bad"];
  return ["off", "dim"];
}

function processSummary(list) {
  const running = list.filter(p => p.running).length;
  const missing = list.filter(p => p.wanted && !p.running).length;
  return `${running} running` + (missing ? `, ${missing} not running that should be` : "");
}

function statusRows(data) {
  // every line of the status page as [id, text, tone]
  const rows = [];
  for (const alert of data.alerts) rows.push([`alert ${alert.key}`, alert.text, alert.severity ? "bad" : "warn"]);
  for (const section of data.sections) {
    for (const row of section.rows) rows.push([`row ${section.title} ${row.label}`, row.value || "—", row.value ? row.tone : "dim"]);
  }
  if (data.processes) {
    rows.push(["processes", processSummary(data.processes), data.processes.some(p => p.wanted && !p.running) ? "bad" : ""]);
    for (const p of data.processes) rows.push([`process ${p.name}`, ...processText(p)], [`pid ${p.name}`, p.running ? `pid ${p.pid}` : "", ""]);
  }
  return rows;
}

function buildStatus(data) {
  statusCells = new Map();
  const cell = (id, tag, cls) => {
    const el = h(tag, {class: cls});
    statusCells.set(id, [el, cls]);
    return el;
  };
  const alerts = data.alerts.map(alert => cell(`alert ${alert.key}`, "p", "alert"));
  const cards = data.sections.map(section => h("section", {class: "card"},
    h("h2", null, section.title),
    h("dl", null, section.rows.map(row => [h("dt", null, row.label), cell(`row ${section.title} ${row.label}`, "dd", "")]))));
  let processes;
  if (data.processes) {
    processes = h("details", {class: "card wide", open: processesOpen, ontoggle: e => { processesOpen = e.target.open; }},
      h("summary", null, h("h2", null, "Processes"), cell("processes", "span", "summary")),
      h("table", {class: "processes"}, h("tbody", null, data.processes.map(p =>
        h("tr", null, h("td", {class: "mono"}, p.name), cell(`process ${p.name}`, "td", ""), cell(`pid ${p.name}`, "td", "dim"))))));
  } else {
    processes = h("section", {class: "card wide"}, h("h2", null, "Processes"),
      h("p", {class: "dim"}, "openpilot's manager isn't reporting. It may not be running."));
  }
  main.replaceChildren(h("div", {class: "alerts"}, alerts), h("div", {class: "cards"}, cards), processes);
}

function renderStatus() {
  if (!overview) {
    main.replaceChildren(h("p", {class: "dim"}, "Loading…"));
    statusShape = "";
    return;
  }
  const rows = statusRows(overview);
  const shape = rows.map(row => row[0]).join("\n") + (overview.processes ? "" : "\nno processes");
  if (shape !== statusShape) {
    buildStatus(overview);
    statusShape = shape;
  }
  for (const [id, text, tone] of rows) {
    const [el, cls] = statusCells.get(id);
    if (el.textContent !== text) el.textContent = text;
    const wanted = `${cls} ${tone || ""}`.trim();
    if (el.className !== wanted) el.className = wanted;
  }
}

async function refresh() {
  try {
    overview = await api("/api/overview");
    lost.hidden = true;
    showState(overview.state);
    if (view === "status") renderStatus();
  } catch (e) {
    if (e instanceof SignedOut) return;
    lost.textContent = e instanceof TypeError ? "No answer from the device. Trying again…" : `The device answered with an error: ${e.message}`;
    lost.hidden = false;
  }
}

// ---- all settings ----

let settings = null;
let settingRows = [];
const filter = {text: "", show: "all", type: "all"};

function valueCell(s) {
  if (!s.set) return h("td", {class: "dim"}, s.default === null ? "not set" : `not set (default ${s.default})`);
  if (s.sensitive) return h("td", {class: "dim"}, "hidden");
  if (s.binary) return h("td", {class: "dim"}, `${size(s.size)}, not text`);
  if (s.size === 0) return h("td", {class: "dim"}, "empty");
  return h("td", {class: "mono value"}, s.preview);
}

function applyFilter() {
  const words = filter.text.toLowerCase().split(/\s+/).filter(Boolean);
  let shown = 0;
  for (const [s, row] of settingRows) {
    const text = `${s.key} ${s.title} ${s.page}`.toLowerCase();
    const wanted = {all: true, set: s.set, unset: !s.set, listed: s.page !== "", unlisted: s.page === ""}[filter.show];
    const visible = wanted && words.every(word => text.includes(word)) && (filter.type === "all" || s.type === filter.type);
    row.hidden = !visible;
    shown += visible;
  }
  document.getElementById("count").textContent = `${shown} of ${settingRows.length}`;
}

function select(name, options) {
  return h("select", {"aria-label": name, onchange: e => { filter[name] = e.target.value; applyFilter(); }},
    options.map(([value, label]) => h("option", {value, selected: filter[name] === value}, label)));
}

function renderSettings() {
  if (!settings) {
    main.replaceChildren(h("p", {class: "dim"}, "Loading…"));
    return;
  }
  settingRows = settings.map(s => [s, h("tr", {tabindex: "0", onclick: () => openDetail(s.key), onkeydown: e => { if (e.key === "Enter") openDetail(s.key); }},
    h("td", null, h("span", {class: "mono"}, s.key), s.title ? h("span", {class: "title"}, `${s.page}: ${s.title}`) : null),
    valueCell(s),
    h("td", {class: "extra"}, s.type),
    h("td", {class: "extra"}, s.flags.map(flag => h("span", {class: "chip"}, flag))))]);
  const types = [...new Set(settings.map(s => s.type))].sort();
  main.replaceChildren(
    h("div", {class: "controls"},
      h("input", {type: "search", placeholder: "Search by name or title", "aria-label": "Search", value: filter.text,
                  oninput: e => { filter.text = e.target.value; applyFilter(); }}),
      select("show", [["all", "All"], ["set", "Set"], ["unset", "Not set"], ["listed", "On a settings page"], ["unlisted", "Not on a settings page"]]),
      select("type", [["all", "Any type"], ...types.map(type => [type, type])]),
      h("button", {onclick: loadSettings}, "Reload"),
      h("span", {id: "count", class: "dim"})),
    h("table", {class: "settings"},
      h("thead", null, h("tr", null, h("th", null, "Name"), h("th", null, "Value"), h("th", {class: "extra"}, "Type"), h("th", {class: "extra"}, "Flags"))),
      h("tbody", null, settingRows.map(([, row]) => row))));
  applyFilter();
}

async function loadSettings() {
  try {
    settings = (await api("/api/settings")).settings;
  } catch (e) {
    if (e instanceof SignedOut) return;
    main.replaceChildren(h("p", {class: "alert bad"}, `The settings couldn't be read: ${e.message}`));
    return;
  }
  if (view === "settings") renderSettings();
}

async function openDetail(key) {
  let s;
  try {
    s = await api(`/api/settings/${encodeURIComponent(key)}`);
  } catch (e) {
    if (e instanceof SignedOut) return;
    s = {key, error: e.message};
  }
  const close = h("button", {onclick: () => dialog.close()}, "Close");
  if (s.error) {
    dialog.replaceChildren(h("h2", {class: "mono"}, key), h("p", {class: "alert bad"}, s.error), close);
    dialog.showModal();
    return;
  }
  const notes = {
    json: "Shown indented; it is stored as one line.",
    message: "A stored message, shown as text.",
    hex: s.cut ? `Not text: the first of its ${size(s.size)}, as hex.` : "Not text: shown as hex.",
  };
  let value;
  if (!s.set) {
    value = h("p", {class: "dim"}, "Not set.");
  } else if (s.size === 0) {
    value = h("p", {class: "dim"}, "Set, and empty.");
  } else {
    const shown = [h("pre", {class: "value"}, s.value), notes[s.form] ? h("p", {class: "dim"}, notes[s.form]) : null];
    value = h("div", null, s.sensitive ? h("button", {onclick: e => e.target.replaceWith(...shown.filter(Boolean))}, "Show the value") : shown);
  }
  dialog.replaceChildren(
    h("h2", {class: "mono"}, s.key),
    s.title ? h("p", null, h("strong", null, s.title), h("span", {class: "dim"}, ` (${s.page})`)) : null,
    s.description ? h("p", {class: "dim"}, s.description) : null,
    h("dl", null,
      h("dt", null, "Type"), h("dd", null, s.type),
      h("dt", null, "Flags"), h("dd", null, s.flags.join(", ") || "none"),
      h("dt", null, "Default"), h("dd", {class: "mono"}, s.default === null ? "none" : s.default),
      h("dt", null, "Stored"), h("dd", null, s.set ? size(s.size) : "not set")),
    value,
    close);
  dialog.showModal();
}

dialog.addEventListener("click", e => { if (e.target === dialog) dialog.close(); });  // a click outside it

// ---- which page ----

let view = "";

function route() {
  view = location.hash === "#settings" ? "settings" : "status";
  for (const link of document.querySelectorAll("nav a")) {
    link.toggleAttribute("aria-current", link.getAttribute("href") === `#${view}`);
  }
  if (view === "settings") {
    renderSettings();
    loadSettings();
  } else {
    statusShape = "";
    renderStatus();
  }
}

window.addEventListener("hashchange", route);
setInterval(() => { if (!document.hidden) refresh(); }, REFRESH);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
route();
refresh();
