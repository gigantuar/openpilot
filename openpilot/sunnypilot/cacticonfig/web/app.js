"use strict";

// The page: plain JavaScript, no libraries, nothing fetched from anywhere but the device.
// Everything the device sends is put on the page as text, never as markup.

const main = document.getElementById("main");
const badge = document.getElementById("state");
const lost = document.getElementById("lost");
const dialog = document.getElementById("detail");
const askDialog = document.getElementById("ask");
const notice = document.getElementById("notice");
const scheme = document.getElementById("scheme");
const REFRESH = 3000;  // ms between looks at the device
const NOTICE = 6000;  // ms a message stays up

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

async function api(path, change) {
  // with `change`, this sends a change to make there. Without it, this is a look
  const options = change === undefined ? {} : {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(change)};
  const answer = await fetch(path, {credentials: "same-origin", ...options});
  if (answer.status === 401) {  // the server was restarted, so its token and this sign-in are gone
    location.assign("/login");
    throw new SignedOut();
  }
  const data = await answer.json();
  if (!answer.ok) throw new Error(data.error || answer.statusText);
  return data;
}

let noticeTimer = 0;

function say(text, tone) {
  notice.textContent = text;
  notice.className = `notice ${tone || ""}`;
  notice.hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { notice.hidden = true; }, NOTICE);
}

function failed(e, what) {
  if (!(e instanceof SignedOut)) say(e instanceof TypeError ? `${what}: no answer from the device.` : `${what}: ${e.message}`, "bad");
}

function ask(title, text, yes, typed, danger) {
  // a question to agree to before a change is made. With `typed`, the user has to type a word as well, and the answer is what was typed
  return new Promise(resolve => {
    const done = answer => { askDialog.onclose = null; askDialog.close(); resolve(answer); };
    const agree = h("button", {class: danger ? "danger" : "primary", disabled: Boolean(typed), onclick: () => done(typed ? word.value : true)}, yes);
    const word = typed ? h("input", {type: "text", "aria-label": `Type ${typed}`, autocapitalize: "none", autocomplete: "off", autocorrect: "off", spellcheck: "false",
      oninput: () => { agree.disabled = word.value.trim() !== typed; }}) : null;
    askDialog.replaceChildren(...[
      h("h2", null, title),
      h("p", null, text),
      typed ? h("p", null, `Type “${typed}” to go on:`) : null,
      word,
      h("div", {class: "buttons"}, h("button", {onclick: () => done(false)}, "Cancel"), agree)].filter(Boolean));
    askDialog.onclose = () => resolve(false);  // Escape
    askDialog.showModal();
  });
}

function showLink(title, text, link) {
  askDialog.onclose = null;
  askDialog.replaceChildren(
    h("h2", null, title),
    h("p", null, text),
    h("p", null, h("a", {href: link, target: "_blank", rel: "noopener noreferrer"}, "Open the link")),
    h("textarea", {class: "mono", readonly: true, rows: "4", "aria-label": "The link", onfocus: e => e.target.select()}, link),
    h("div", {class: "buttons"}, h("button", {class: "primary", onclick: () => askDialog.close()}, "Close")));
  askDialog.showModal();
}

function size(bytes) {
  return bytes < 1000 ? `${bytes} B` : bytes < 1e6 ? `${(bytes / 1000).toFixed(1)} kB` : `${(bytes / 1e6).toFixed(1)} MB`;
}

// ---- status ----

let overview = null;
let statusShape = "";  // which rows the status page has. While that stays the same, only their text is updated
let statusCells = new Map();
let processesOpen = false;

function showState(state) {
  const [text, tone] = !state.known ? ["openpilot isn't running", "dim"]
    : state.always_offroad ? ["Always Offroad", "warn"]
    : state.offroad ? ["Offroad", "ok"] : state.engaged ? ["Onroad, engaged", "bad"] : ["Onroad", "warn"];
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
    if (view === "settings") loadPages(false);
  } catch (e) {
    if (e instanceof SignedOut) return;
    lost.textContent = e instanceof TypeError ? "No answer from the device. Trying again…" : `The device answered with an error: ${e.message}`;
    lost.hidden = false;
  }
}

// ---- settings pages ----
// The device sends each page ready: every setting with its value, whether it can be changed now and why not.
// A change goes to the device, which checks it again. Then the pages are read again.

let pagesModel = null;
let pagesSeen = "";  // the pages as last drawn, to draw again only when something changed
let pageId = "";
const fileBlocks = new Map();  // each settings file's editor, kept while the pages around it are redrawn

function typing() {
  // a redraw would take the list or the text from under the user's hands
  const el = document.activeElement;
  if (askDialog.open || dialog.open) return true;
  return main.contains(el) && (el.tagName === "SELECT" || el.tagName === "TEXTAREA" || (el.tagName === "INPUT" && el.type !== "checkbox"));
}

async function loadPages(now) {
  // `now` is set after a change made here, and draws whatever the user is doing
  let model;
  try {
    model = await api("/api/pages");
  } catch (e) {
    if (pagesModel === null && !(e instanceof SignedOut) && view === "settings") {
      main.replaceChildren(h("p", {class: "alert bad"}, `The settings couldn't be read: ${e.message}`));
    }
    return;
  }
  const seen = JSON.stringify(model);
  if (view !== "settings" || (!now && (seen === pagesSeen || typing()))) return;
  pagesModel = model;
  pagesSeen = seen;
  showState(model.state);
  renderPages();
}

async function change(item, value) {
  const question = item.widget === "toggle" ? item.confirm[value ? "on" : "off"] : "";
  if (question && !(await ask(`Turn ${value ? "on" : "off"} “${item.title}”?`, question, value ? "Turn on" : "Turn off"))) {
    renderPages();
    return;
  }
  try {
    await api(item.path, {value});
  } catch (e) {
    failed(e, item.title);
  }
  await loadPages(true);
  const control = main.querySelector(`[data-path="${CSS.escape(item.path)}"]`);
  if (control) control.focus();
}

async function runAction(item, value) {
  // one of the device's functions. If it has a question, the user is asked first. Then it is sent and the pages are read again
  if (item.text && !value) return;
  let typed;
  if (item.ask) {
    typed = await ask(`${item.title}?`, item.ask.replace("{value}", () => value || ""), item.label, item.typed, item.danger);
    if (typed === false) return;
  }
  try {
    const answer = await api(item.path, {value, typed: typeof typed === "string" ? typed : undefined});
    if (answer.link) showLink(item.title, answer.text, answer.link);
    else say(`${item.title}: asked.`, "ok");
  } catch (e) {
    failed(e, item.title);
  }
  await loadPages(true);
}

function actionControl(item) {
  const off = !item.enabled;
  let input = null;
  if (item.choices) {
    input = h("select", {"aria-label": item.title, disabled: off},
      item.choices.options.includes(item.choices.value) ? null : h("option", {value: "", selected: true, disabled: true}, item.choices.value || "not set"),
      item.choices.options.map(option => h("option", {value: option, selected: option === item.choices.value}, option)));
  } else if (item.text) {
    input = h("input", {type: "text", "aria-label": item.title, placeholder: item.text.placeholder, value: item.text.value, disabled: off,
      autocapitalize: "none", autocomplete: "off", autocorrect: "off", spellcheck: "false"});
  }
  return h("span", {class: "action"},
    item.value ? h("span", {class: "dim"}, item.value) : null,
    input,
    h("button", {"data-path": item.path, class: item.danger ? "danger" : "", disabled: off,
      onclick: () => runAction(item, input ? input.value.trim() : undefined)}, item.label));
}

function control(item) {
  if (item.widget === "action") return actionControl(item);
  const common = {"data-path": item.path, "aria-label": item.title, disabled: !item.enabled};
  if (item.widget === "toggle") {
    return h("input", {...common, type: "checkbox", class: "switch", checked: item.value, onchange: e => change(item, e.target.checked)});
  }
  if (item.widget === "choice") {
    const options = item.options.map((option, i) => h("option", {value: String(i), selected: i === item.selected, disabled: option.reasons.length > 0},
      option.reasons.length ? `${option.label} (${option.reasons.join("; ")})` : option.label));
    if (item.selected === null) {
      options.unshift(h("option", {value: "", selected: true, disabled: true}, item.value === null ? "not set" : `${item.value} (not one of the choices)`));
    }
    return h("select", {...common, onchange: e => change(item, item.options[Number(e.target.value)].value)}, options);
  }
  if (item.widget === "number") {
    const input = h("input", {...common, type: "number", min: item.min, max: item.max, step: item.step, value: item.value,
      onchange: e => { if (Number.isNaN(e.target.valueAsNumber)) renderPages(); else change(item, e.target.valueAsNumber); }});
    return h("span", {class: "number"}, input, item.unit ? h("span", {class: "dim"}, item.unit) : null);
  }
  return h("span", {class: "mono"}, item.value || "—");
}

function settingRow(item, sub) {
  const why = item.reasons.length ? (item.available ? "Can't be changed now: " : "Doesn't apply: ") + item.reasons.join("; ") + "." : "";
  const range = item.widget === "number" ? `${item.min} to ${item.max}${item.default === null ? "" : `, default ${item.default}`}.` : "";
  const isValue = item.path.startsWith("/api/settings/");
  return [
    h("div", {class: `setting${sub ? " sub" : ""}${item.available ? "" : " off"}`},
      h("div", {class: "about"},
        h("div", {class: "name"}, item.title, isValue ? h("button", {class: "key mono", title: "Show the stored value", onclick: () => openDetail(item.key)}, item.key) : null),
        item.description ? h("p", {class: "dim"}, item.description) : null,
        item.details ? h("p", {class: "dim"}, item.details) : null,
        range ? h("p", {class: "dim"}, range) : null,
        item.notes.map(note => h("p", {class: "dim"}, note)),
        why ? h("p", {class: item.available ? "warn" : "dim"}, why) : null),
      h("div", {class: "control"}, control(item))),
    item.items.map(child => settingRow(child, true)),
  ];
}

// -- a settings file --

async function loadFile(block, reveal) {
  let file;
  try {
    file = await api(`/api/files/${block.id}${reveal ? "?reveal" : ""}`);
  } catch (e) {
    if (!(e instanceof SignedOut)) block.el.replaceChildren(h("p", {class: "alert bad"}, `The file couldn't be read: ${e.message}`));
    return;
  }
  block.file = file;
  block.dirty = false;
  drawFile(block);
}

async function saveFile(block, text) {
  try {
    await api(`/api/files/${block.id}`, {text});
  } catch (e) {
    failed(e, block.file.title);
    return;
  }
  say("Saved.", "ok");
  await loadFile(block, !block.file.masked && block.file.secret);
  loadPages(true);
}

function drawFile(block) {
  const file = block.file;
  if (!file) return;
  const locked = block.reasons.length > 0;
  const top = [
    h("p", {class: "mono dim"}, file.path),
    h("p", {class: file.tone}, file.verdict),
    locked ? h("p", {class: "warn"}, `Can't be changed now: ${block.reasons.join("; ")}.`) : null,
  ];
  if (file.text === null) {  // masking wouldn't hide its password: shown only when asked for
    block.el.replaceChildren(...top.filter(Boolean),
      h("p", {class: "dim"}, "The file is shown only when asked for, because it holds a password."),
      h("button", {onclick: () => loadFile(block, true)}, "Show the file"));
    return;
  }
  const area = h("textarea", {spellcheck: "false", autocapitalize: "off", autocomplete: "off", rows: String(Math.min(32, file.text.split("\n").length + 1)),
    readonly: locked, "aria-label": `${file.title}'s settings file`, oninput: () => { block.dirty = true; save.disabled = false; undo.disabled = false; }});
  area.value = file.text;
  const save = h("button", {class: "primary", disabled: true, onclick: () => saveFile(block, area.value)}, file.exists ? "Save" : "Create the file");
  if (!file.exists && !locked) save.disabled = false;
  const undo = h("button", {disabled: true, onclick: () => loadFile(block, !file.masked && file.secret)}, "Undo changes");
  const reveal = file.masked ? h("button", {onclick: async () => {
    if (!block.dirty || await ask("Show the password?", "The file is read again from the device, and the changes typed here are lost.", "Show it")) loadFile(block, true);
  }}, "Show the password") : null;
  block.el.replaceChildren(...[
    ...top,
    area,
    file.masked ? h("p", {class: "dim"}, "The password is masked. If it is saved as it is, the stored password is kept. If it is typed over, the new one is saved.") : null,
    locked ? null : h("div", {class: "buttons"}, save, undo, reveal),
  ].filter(Boolean));
}

function fileBlock(ref) {
  let block = fileBlocks.get(ref.id);
  if (!block) {
    block = {id: ref.id, el: h("div", {class: "file"}, h("p", {class: "dim"}, "Loading…")), file: null, dirty: false, reasons: ref.reasons};
    fileBlocks.set(ref.id, block);
    loadFile(block, false);
  } else if (block.reasons.join() !== ref.reasons.join()) {
    block.reasons = ref.reasons;
    if (!block.dirty) drawFile(block);
  }
  return block.el;
}

// -- models and maps: parts of a page that are read on their own, and more often while something downloads --

const BUSY_REFRESH = 1000;  // ms between looks while a download runs
const LOOKS_AFTER = 8;  // looks after something was asked for, because what openpilot makes of it shows a little later
const blocks = new Map();
const openFolders = new Set(["Favorites"]);
let modelFilter = "";

function megabytes(bytes) {
  return bytes < 1e9 ? `${(bytes / 1e6).toFixed(1)} MB` : `${(bytes / 1e9).toFixed(2)} GB`;
}

async function act(block, path, data, question) {
  // one of a block's buttons. If it has a question, the user is asked first. Then it is sent and the block is read again.
  // Resolves to whether the device took it
  if (question && !(await ask(...question))) return false;
  let taken = true;
  try {
    await api(path, data || {});
    block.looks = LOOKS_AFTER;
  } catch (e) {
    failed(e, block.id === "models" ? "Models" : "Maps");
    taken = false;
  }
  loadBlock(block, true);
  return taken;
}

async function loadBlock(block, now) {
  clearTimeout(block.timer);
  let again = true;  // a look that failed is tried again
  try {
    block.data = await api(`/api/${block.id}`);
    (block.id === "models" ? drawModels : drawMaps)(block, now);
    again = Boolean(block.id === "models" ? block.data.download || block.data.requested || block.data.clearing
      : block.data.downloading || block.data.asked || block.data.deleting);
  } catch (e) {
    if (e instanceof SignedOut) return;
    if (block.data === null) block.top.replaceChildren(h("p", {class: "alert bad"}, `Couldn't be read: ${e.message}`));
  }
  if (block.looks > 0) {
    block.looks -= 1;
    again = true;
  }
  clearTimeout(block.timer);
  // while the page is out of sight nothing is read. Coming back to it reads the blocks again
  if (again) block.timer = setTimeout(() => { if (block.el.isConnected && !document.hidden) loadBlock(block, false); }, BUSY_REFRESH);
}

function blockFor(id) {
  let block = blocks.get(id);
  if (!block) {
    block = {id, data: null, timer: 0, looks: 0, listSeen: "", regions: null, choosing: false,
             top: h("div", null, h("p", {class: "dim"}, "Loading…")), list: h("div", null)};
    block.el = h("section", {class: "card block"}, block.top, block.list);
    blocks.set(id, block);
  }
  loadBlock(block, false);
  return block.el;
}

function locked(data) {
  return data.reasons.length ? h("p", {class: "warn"}, `Can't be changed now: ${data.reasons.join("; ")}.`) : null;
}

// models

function modelRow(block, model, off) {
  const star = h("button", {class: `star${model.favorite ? " on" : ""}`, title: model.favorite ? "Remove from the favorites" : "Add to the favorites",
    "aria-label": `Favorite: ${model.name}`, "aria-pressed": String(model.favorite),
    onclick: () => act(block, "/api/models/favorite", {ref: model.ref, on: !model.favorite})}, model.favorite ? "★" : "☆");
  const use = model.chosen ? h("span", {class: "ok"}, "chosen")
    : h("button", {disabled: off, onclick: () => act(block, "/api/models/choose", {ref: model.ref},
        [`Use “${model.name}”?`, "It is downloaded if it isn't on the device yet, then used from the next drive.", "Use it"])}, "Use");
  return h("div", {class: "model", "data-name": model.name.toLowerCase()},
    star, h("span", {class: "name"}, model.name), h("span", {class: "dim extra"}, `${model.runner}, generation ${model.generation}`), use);
}

function filterModels(block) {
  const words = modelFilter.toLowerCase().split(/\s+/).filter(Boolean);
  for (const row of block.list.querySelectorAll(".model[data-name]")) {
    row.hidden = !words.every(word => row.dataset.name.includes(word));
  }
  for (const folder of block.list.querySelectorAll("details")) {
    folder.hidden = ![...folder.querySelectorAll(".model")].some(row => !row.hidden);
    if (words.length) folder.open = true; else folder.open = openFolders.has(folder.dataset.folder);
  }
}

function drawModels(block, now) {
  const data = block.data;
  const off = data.reasons.length > 0;
  const download = data.download;
  const working = Boolean(download && download.state !== "failed") || data.requested;
  let progress = null;
  if (download && download.state === "failed") {
    progress = h("p", {class: "bad"}, `The download of “${download.name}” failed. Choose it again to retry.`);
  } else if (download) {
    const speed = download.state === "downloading" ? (download.speed > 0 ? `, ${(download.speed / 1048576).toFixed(1)} MB/s` : "") : "";
    progress = h("div", {class: "progress"},
      h("p", null, `${download.state[0].toUpperCase()}${download.state.slice(1)} “${download.name}”: ${download.percent.toFixed(1)} %${speed}`),
      h("progress", {max: "100", value: String(download.percent)}));
  } else if (data.requested) {
    progress = h("p", {class: "dim"}, "Asked for. The download starts within a few seconds.");
  }
  block.top.replaceChildren(...[
    h("h2", null, "Driving model"),
    h("dl", null, data.sources.map(source => [h("dt", null, data.sources.length > 1 ? source.label : "In use"), h("dd", null, source.chosen)])),
    locked(data),
    progress,
    h("div", {class: "buttons"},
      working ? h("button", {disabled: off, onclick: () => act(block, "/api/models/cancel")}, "Cancel the download") : null,
      h("button", {disabled: off || working, onclick: () => act(block, "/api/models/refresh").then(taken => { if (taken) say("Asked. The lists are read again within a few seconds.", "ok"); })},
        "Read the lists again"),
      h("button", {disabled: off || working || data.clearing, onclick: () => act(block, "/api/models/clear", {},
        ["Clear the model cache?", "Every downloaded model but the ones chosen is deleted from the device.", "Clear it"])},
        data.clearing ? "Clearing…" : `Clear the cache (${megabytes(data.cache)})`)),
  ].filter(Boolean));

  const seen = JSON.stringify([data.sources, off, working]);
  if (seen === block.listSeen || (!now && block.list.contains(document.activeElement) && document.activeElement.tagName === "INPUT")) return;
  block.listSeen = seen;
  const parts = [];
  if (data.sources.some(source => source.folders.length)) {
    parts.push(h("input", {type: "search", placeholder: "Search the models", "aria-label": "Search the models", value: modelFilter,
      oninput: e => { modelFilter = e.target.value; filterModels(block); }}));
  } else {
    parts.push(h("p", {class: "dim"}, "No list of models yet. The device reads it from the internet while offroad."));
  }
  for (const source of data.sources) {
    if (data.sources.length > 1) parts.push(h("h3", null, source.label));
    parts.push(h("div", {class: "model"}, h("span", {class: "star"}), h("span", {class: "name"}, source.default.name),
      source.default.chosen ? h("span", {class: "ok"}, "chosen")
        : h("button", {disabled: off || working, onclick: () => act(block, "/api/models/default", {source: source.id},
            [`Go back to “${source.default.name}”?`, "The model that comes with this build is used from the next drive.", "Use it"])}, "Use")));
    const favorites = source.folders.flatMap(folder => folder.models).filter(model => model.favorite);
    const folders = favorites.length ? [{name: "Favorites", models: favorites}, ...source.folders] : source.folders;
    for (const folder of folders) {
      const key = folder.name === "Favorites" ? "Favorites" : `${source.id}/${folder.name}`;
      parts.push(h("details", {"data-folder": key, open: openFolders.has(key),
        ontoggle: e => { if (!modelFilter) { if (e.target.open) openFolders.add(key); else openFolders.delete(key); } }},
        h("summary", null, h("h3", null, folder.name), h("span", {class: "dim"}, `${folder.models.length}`)),
        folder.models.map(model => modelRow(block, model, off || working))));
    }
  }
  block.list.replaceChildren(...parts);
  filterModels(block);
}

// maps

async function chooseRegion(block) {
  if (!block.regions) {
    try {
      block.regions = await api("/api/maps/regions");
    } catch (e) {
      failed(e, "Maps");
      return;
    }
  }
  block.choosing = true;
  drawMaps(block, true);
}

function drawMaps(block, now) {
  const data = block.data;
  const off = data.reasons.length > 0 || data.downloading || data.asked || data.deleting;
  const region = data.country ? [data.country_name || data.country, data.state ? data.state_name || data.state : null].filter(Boolean).join(", ") : "none chosen";
  let progress = null;
  if (data.deleting) progress = h("p", {class: "dim"}, "Deleting the maps…");
  else if (data.downloading) {
    progress = h("div", {class: "progress"},
      h("p", null, data.total ? `Downloading: ${data.done} of ${data.total} files` : "Downloading…"),
      h("progress", data.total ? {max: String(data.total), value: String(data.done)} : {}));
  } else if (data.asked) progress = h("p", {class: "dim"}, "Asked for. The download starts within a few seconds.");
  else if (data.unfinished) progress = h("p", {class: "warn"}, `The last download stopped short: ${data.done} of ${data.total} files. Download again to finish it.`);
  block.top.replaceChildren(...[
    h("dl", null,
      h("dt", null, "Region"), h("dd", {class: data.country ? "" : "dim"}, region),
      h("dt", null, "Last download"), h("dd", {class: data.downloaded ? "" : "dim"}, data.downloaded ? `started ${data.downloaded}` : "never"),
      h("dt", null, "On the device"), h("dd", null, megabytes(data.size)),
      data.version ? [h("dt", null, "Map service"), h("dd", null, data.version)] : null),
    locked(data),
    progress,
    h("div", {class: "buttons"},
      h("button", {disabled: off, onclick: () => chooseRegion(block)}, data.country ? "Choose another region" : "Choose a region"),
      data.country ? h("button", {disabled: off, onclick: () => act(block, "/api/maps/download", {},
        ["Download the maps again?", `The maps of ${region} are downloaded again. This can take a while.`, "Download"])}, "Download again") : null,
      h("button", {disabled: off || (data.size === 0 && !data.country), onclick: () => act(block, "/api/maps/delete", {},
        ["Delete all maps?", "Every downloaded map is deleted from the device, and no region is chosen any more.", "Delete them"])}, "Delete the maps")),
  ].filter(Boolean));

  if (!block.choosing || !block.regions || off) {
    if (off) block.choosing = false;
    if (!block.list.contains(document.activeElement) || now) block.list.replaceChildren();
    return;
  }
  if (block.list.childElementCount && !now) return;  // the lists stay as they are while a region is being chosen
  const option = (entry, chosen) => h("option", {value: entry.ref, selected: entry.ref === chosen}, entry.name);
  const country = h("select", {"aria-label": "Country", onchange: () => { states.hidden = country.value !== data.with_states; }},
    h("option", {value: "", selected: !data.country, disabled: true}, "Choose a country"), block.regions.countries.map(entry => option(entry, data.country)));
  const states = h("select", {"aria-label": "State", hidden: data.country !== data.with_states},
    block.regions.states.map(entry => option(entry, data.state || "All")));
  const name = select => select.selectedOptions[0].textContent;
  block.list.replaceChildren(h("div", {class: "buttons region"}, country, states,
    h("button", {class: "primary", onclick: async () => {
      if (!country.value) return;
      const withState = country.value === data.with_states;
      const agreed = await ask(`Download the maps of ${name(country)}${withState ? `, ${name(states)}` : ""}?`,
        "The region is chosen and its maps are downloaded. This can take a while, and a large region takes several GB.", "Download");
      if (!agreed) return;
      block.choosing = false;
      act(block, "/api/maps/region", {country: country.value, state: withState ? states.value : null});
    }}, "Download its maps"),
    h("button", {onclick: () => { block.choosing = false; drawMaps(block, true); }}, "Cancel")));
}

function renderPages() {
  if (!pagesModel) {
    main.replaceChildren(h("p", {class: "dim"}, "Loading…"));
    return;
  }
  const page = pagesModel.pages.find(p => p.id === pageId) || pagesModel.pages[0];
  const sections = page.sections.map(section => h("section", {class: `card${section.available ? "" : " off"}`},
    section.title ? h("h2", null, section.title) : null,
    section.description ? h("p", {class: "dim"}, section.description) : null,
    section.rows ? h("dl", null, section.rows.map(row => [h("dt", null, row.label), h("dd", {class: row.tone}, row.value || "—")])) : null,
    section.items.map(item => settingRow(item, false)),
    section.groups.map(group => h("div", {class: "group"}, h("h3", null, group.title), group.items.map(item => settingRow(item, false)))),
    section.file ? fileBlock(section.file) : null));
  main.replaceChildren(h("div", {class: "pages"},
    h("nav", {class: "side", "aria-label": "Settings pages"}, pagesModel.pages.map(p =>
      h("a", {href: `#settings/${p.id}`, "aria-current": p.id === page.id ? "page" : null}, p.label))),
    h("div", {class: "page"}, h("h1", null, page.label), page.description ? h("p", {class: "dim"}, page.description) : null,
      page.block ? blockFor(page.block) : null, sections)));
}

// ---- all values ----
// Every saved value the build knows, as stored. One can be changed by hand here: only its type is checked.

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
  if (view === "all") renderSettings();
}

function byHand(s, shown) {
  // changing a stored value as text: the device checks only that it fits the value's type
  if (!s.editable) return h("p", {class: "dim"}, `Can't be changed by hand now: ${s.reasons.join("; ")}.`);
  const hints = {bool: "1 or 0", int: "a whole number", float: "a number", time: "a date and time, like 2026-01-31T12:00:00", json: "JSON: a list or an object",
                 string: "text", bytes: "text"};
  const area = h("textarea", {spellcheck: "false", autocapitalize: "off", autocomplete: "off", rows: "4", "aria-label": "New value",
                              placeholder: `The new value: ${hints[s.type] || "text"}`});
  area.value = shown && s.set && (s.form === "text" || s.form === "json") ? s.value : "";
  const warning = "It is saved as given. Nothing checks that openpilot can use it." + (s.caution ? ` ${s.caution}` : "");
  const send = async (what, title, yes) => {
    if (!(await ask(title, warning, yes))) return;
    try {
      await api(`/api/settings/${encodeURIComponent(s.key)}`, what);
    } catch (e) {
      failed(e, s.key);
      return;
    }
    say(`${s.key} ${what.remove ? "removed" : "saved"}.`, "ok");
    if (view === "all") loadSettings();
    if (view === "settings") loadPages(true);
    openDetail(s.key);
  };
  const form = h("div", {class: "by-hand", hidden: true},
    s.caution ? h("p", {class: "warn"}, s.caution) : null,
    area,
    h("div", {class: "buttons"},
      h("button", {class: "primary", onclick: () => send({text: area.value}, `Save ${s.key}?`, "Save")}, "Save"),
      s.set ? h("button", {onclick: () => send({remove: true}, `Remove ${s.key}?`, "Remove")}, s.default === null ? "Remove" : `Remove (back to the default, ${s.default})`) : null));
  return [h("button", {onclick: e => { e.target.hidden = true; form.hidden = false; area.focus(); }}, "Change by hand"), form];
}

async function openDetail(key, reveal) {
  let s;
  try {
    s = await api(`/api/settings/${encodeURIComponent(key)}${reveal ? "?reveal" : ""}`);
  } catch (e) {
    if (e instanceof SignedOut) return;
    s = {key, error: e.message};
  }
  const close = h("button", {onclick: () => dialog.close()}, "Close");
  if (s.error) {
    dialog.replaceChildren(h("h2", {class: "mono"}, key), h("p", {class: "alert bad"}, s.error), close);
    if (!dialog.open) dialog.showModal();
    return;
  }
  const notes = {
    json: "Shown indented. It is stored as one line.",
    message: "A stored message, shown as text.",
    hex: s.cut ? `Not text. The first of its ${size(s.size)} is shown as hex.` : "Not text, so it is shown as hex.",
  };
  const edit = h("div", null, byHand(s, !s.hidden));
  let value;
  if (!s.set) {
    value = h("p", {class: "dim"}, "Not set.");
  } else if (s.size === 0) {
    value = h("p", {class: "dim"}, "Set, and empty.");
  } else {
    // a value that looks like a password or a token comes only when asked for, and the device's terminal notes it
    value = h("div", null, s.hidden ? h("button", {onclick: () => openDetail(key, true)}, "Show the value")
      : [h("pre", {class: "value"}, s.value), notes[s.form] ? h("p", {class: "dim"}, notes[s.form]) : null]);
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
    edit,
    close);
  if (!dialog.open) dialog.showModal();
}

dialog.addEventListener("click", e => { if (e.target === dialog) dialog.close(); });  // a click outside it

// ---- which page ----

// ---- logs ----
// The device's logs, a part at a time. The newest come first, older ones when asked for, and with "Follow" what is written meanwhile.

const LOG_FOLLOW = 2000;  // ms between looks while following
const LOG_KEEP = 5000;  // lines kept on the page while following
const LOG_KINDS = [["device", "openpilot"], ["journal", "System journal"], ["console", "Console"], ["files", "Files"], ["updater", "Updater"]];
const LOG_LEVELS = [[50, "critical"], [40, "error"], [30, "warning"], [20, "info"], [10, "debug"]];
const logs = {kind: "device", level: "0", source: "", q: "", until: "", follow: false, lines: "1000", count: 0, sources: new Set(), newer: "", older: null,
              searchedTo: null, run: 0, busy: false, next: "", timer: 0, typing: 0, file: "", body: null, status: null, error: ""};

function pad(number, width) {
  return String(number).padStart(width || 2, "0");
}

function logTime(seconds, withDate) {
  if (!seconds) return "—";
  const at = new Date(seconds * 1000);
  const time = `${pad(at.getHours())}:${pad(at.getMinutes())}:${pad(at.getSeconds())}`;
  return withDate ? `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())} ${time}` : `${pad(at.getMonth() + 1)}-${pad(at.getDate())} ${time}.${pad(at.getMilliseconds(), 3)}`;
}

function logRow(entry) {
  const level = (LOG_LEVELS.find(([least]) => entry.level >= least) || [0, ""])[1];
  const text = h("td", {class: "mono text"}, entry.text);
  const row = h("tr", {class: `level-${level || "none"}`},
    h("td", {class: "mono when"}, logTime(entry.time)), h("td", {class: "level"}, level), h("td", {class: "source"}, entry.source), text);
  if (entry.where || entry.trace) {
    // a click shows where the line was reported from, and an error's traceback; selecting text doesn't
    const toggle = () => {
      if (String(getSelection())) return;
      const more = text.querySelector(".more");
      if (more) more.remove();
      else text.append(h("div", {class: "more"}, entry.where ? h("div", {class: "dim"}, entry.where) : null, entry.trace ? h("pre", null, entry.trace) : null));
    };
    row.tabIndex = 0;
    row.classList.add("opens");
    row.addEventListener("click", toggle);
    row.addEventListener("keydown", e => { if (e.key === "Enter") toggle(); });
  }
  return row;
}

function logQuery(extra) {
  const query = new URLSearchParams(extra || {});
  if (logs.kind === "console") query.set("lines", logs.lines);
  if (logs.kind !== "device" && logs.kind !== "journal") return query;
  if (logs.level !== "0") query.set("level", logs.level);
  if (logs.source) query.set("source", logs.source);
  if (logs.q.trim()) query.set("q", logs.q.trim());
  const until = logs.until ? new Date(logs.until).getTime() / 1000 : NaN;
  if (!Number.isNaN(until)) query.set("until", String(until));
  return query;
}

function drawLogStatus() {
  if (!logs.status) return;
  const parts = [];
  if (logs.error) parts.push(h("span", {class: "bad"}, logs.error));
  else if (logs.kind === "device" || logs.kind === "journal") {
    parts.push(h("span", {class: "dim"}, `${logs.count} ${logs.count === 1 ? "line" : "lines"}` +
      (logs.searchedTo ? `, looked back to ${logTime(logs.searchedTo, true)}` : "") + (logs.older === null ? ": that is all there is" : "")));
    if (logs.older !== null) parts.push(h("button", {onclick: e => { e.target.disabled = true; loadLogs("older"); }}, "Look further back"));
  }
  logs.status.replaceChildren(...parts);
  const sources = main.querySelector("select[aria-label='Process']");
  if (sources && sources.options.length !== logs.sources.size + 1) {
    sources.replaceChildren(h("option", {value: ""}, "Every process"),
      ...[...logs.sources].sort().map(source => h("option", {value: source, selected: source === logs.source}, source)));
  }
}

function logFollows() {
  return logs.follow && (logs.kind === "console" || (!logs.until && (logs.kind === "device" || logs.kind === "journal")));
}

function followLogs() {
  clearTimeout(logs.timer);
  if (view !== "logs" || document.hidden || logs.busy || !logFollows()) return;
  loadLogs(logs.kind === "console" || logs.newer ? "follow" : "new");  // with no mark to go on from, from the newest again
}

async function loadLogs(how) {
  // how: "new" from the newest, "older" the next part back, "follow" what was written since
  if (how !== "new" && logs.busy) {
    if (how === "older") logs.next = how;  // once the look that is under way is back
    return;
  }
  const run = how === "new" ? ++logs.run : logs.run;
  const kind = logs.kind;
  clearTimeout(logs.timer);
  logs.busy = true;
  if (how === "new") Object.assign(logs, {next: "", newer: "", older: null, searchedTo: null});
  let answer = null;
  try {
    const extra = how === "older" ? {before: logs.older} : how === "follow" && kind !== "console" ? {after: logs.newer} : {};
    answer = await api(`/api/logs/${kind}?${logQuery(extra)}`);
    if (kind === "files" && logs.file) answer.shown = await api(`/api/logs/file?${new URLSearchParams({id: logs.file})}`).catch(e => ({error: e.message}));
  } catch (e) {
    if (e instanceof SignedOut) return;
    if (run === logs.run) logs.error = e instanceof TypeError ? "No answer from the device." : e.message;
  }
  if (run !== logs.run || view !== "logs" || kind !== logs.kind) return;  // something else was asked for meanwhile
  logs.busy = false;
  if (answer && answer.gap) return loadLogs("new");  // more was written than a look gives, so start from the newest again
  if (answer) {
    logs.error = "";
    if (kind === "device" || kind === "journal") {
      const rows = answer.entries.map(logRow);
      if (how === "new") logs.body.replaceChildren(...rows);
      else if (how === "older") logs.body.append(...rows);
      else logs.body.prepend(...rows);
      while (logs.body.rows.length > LOG_KEEP && how === "follow") logs.body.lastChild.remove();
      logs.count = logs.body.rows.length;
      if (how !== "follow") {
        logs.older = answer.older;
        logs.searchedTo = answer.searched_to;
      }
      if (answer.newer !== undefined) logs.newer = answer.newer;
      for (const source of answer.sources || []) logs.sources.add(source);
    } else if (kind === "console") {
      const atEnd = logs.body.scrollTop + logs.body.clientHeight >= logs.body.scrollHeight - 30;
      logs.body.textContent = answer.text || "Nothing on the console.";
      if (atEnd || how === "new") logs.body.scrollTop = logs.body.scrollHeight;
    } else if (kind === "files") {
      drawLogFiles(answer);
    } else {
      logs.body.replaceChildren(
        h("dl", null, answer.rows.map(row => [h("dt", null, row.label), h("dd", {class: row.tone}, row.value || "—")])),
        h("h2", null, "The last failure"),
        answer.text ? h("pre", {class: "console"}, answer.text) : h("p", {class: "dim"}, "None recorded."));
    }
  }
  drawLogStatus();
  if (logs.next && logs.older !== null) {
    logs.next = "";
    return loadLogs("older");
  }
  logs.next = "";
  if (logFollows()) logs.timer = setTimeout(followLogs, LOG_FOLLOW);
}

function drawLogFiles(answer) {
  const shown = answer.shown;
  logs.body.replaceChildren(
    ...answer.folders.map(folder => h("section", {class: "card"},
      h("h2", null, folder.title),
      h("p", {class: "dim mono"}, folder.folder),
      folder.files.length ? h("ul", {class: "files"}, folder.files.map(file => h("li", null,
        h("button", {class: file.id === logs.file ? "primary" : "", onclick: () => { logs.file = file.id; loadLogs("new"); }}, file.name),
        h("span", {class: "dim"}, `${size(file.size)}, ${logTime(file.modified, true)}`)))) : h("p", {class: "dim"}, "No files."))),
    shown ? h("section", {class: "card"},
      h("h2", null, shown.error ? logs.file : shown.name),
      shown.error ? h("p", {class: "bad"}, `Couldn't be read: ${shown.error}`) : [
        shown.cut ? h("p", {class: "dim"}, `Only its end is shown: the last ${size(shown.text.length)} of ${size(shown.size)}.`) : null,
        h("pre", {class: "console"}, shown.text || "The file is empty.")]) : "");
  const text = logs.body.querySelector("pre.console");
  if (text) text.scrollTop = text.scrollHeight;
}

function renderLogs() {
  clearTimeout(logs.timer);
  logs.busy = false;
  logs.error = "";
  const again = () => loadLogs("new");
  const pick = (name, label, options) => h("select", {"aria-label": label, onchange: e => { logs[name] = e.target.value; again(); }},
    options.map(([value, text]) => h("option", {value, selected: logs[name] === value}, text)));
  const follow = h("label", {class: "follow"}, h("input", {type: "checkbox", checked: logs.follow, onchange: e => { logs.follow = e.target.checked; again(); }}), "Follow");
  const reload = h("button", {onclick: again}, "Reload");
  let controls = null;
  if (logs.kind === "device" || logs.kind === "journal") {
    logs.sources = new Set(logs.source ? [logs.source] : []);
    controls = h("div", {class: "controls"},
      h("input", {type: "search", placeholder: "Search the lines", "aria-label": "Search", value: logs.q,
        oninput: e => { logs.q = e.target.value; clearTimeout(logs.typing); logs.typing = setTimeout(again, 350); }}),
      pick("level", "Level", [["0", "Every level"], ["20", "Info and worse"], ["30", "Warnings and worse"], ["40", "Errors"]]),
      h("select", {"aria-label": "Process", onchange: e => { logs.source = e.target.value; again(); }}, h("option", {value: ""}, "Every process")),
      h("label", {class: "follow"}, "Up to", h("input", {type: "datetime-local", step: "1", "aria-label": "Up to this time", value: logs.until,
        onchange: e => { logs.until = e.target.value; again(); }})),
      follow, reload);
    logs.body = h("tbody", null);
  } else if (logs.kind === "console") {
    controls = h("div", {class: "controls"}, pick("lines", "Lines", [["500", "500 lines"], ["1000", "1000 lines"], ["3000", "3000 lines"], ["5000", "5000 lines"]]),
      follow, reload);
    logs.body = h("pre", {class: "console tall"});
  } else {
    controls = h("div", {class: "controls"}, reload);
    logs.body = h("div", null);
  }
  logs.status = h("p", {class: "log-status"});
  const about = {
    device: "What openpilot's processes report, at “info” and worse. The device keeps the most recent of it.",
    journal: "The operating system's own log.",
    console: "What openpilot's manager and its processes print, as in the tmux session they run in.",
    files: "Crash reports, and the troubleshooting logs of features.",
    updater: "What the updater last did.",
  }[logs.kind];
  main.replaceChildren(h("div", {class: "logs"},
    h("nav", {class: "tabs", "aria-label": "Logs"}, LOG_KINDS.map(([kind, label]) =>
      h("a", {href: `#logs/${kind}`, "aria-current": kind === logs.kind ? "page" : null}, label))),
    h("p", {class: "dim"}, about),
    controls,
    logs.status,
    logs.kind === "device" || logs.kind === "journal" ? h("table", {class: "lines"}, logs.body) : logs.body));
  again();
}

let view = "";

function route() {
  const [name, id] = location.hash.slice(1).split("/");
  view = name === "settings" || name === "all" || name === "logs" ? name : "status";
  if (view !== "logs") clearTimeout(logs.timer);
  for (const link of document.querySelectorAll("header nav a")) {
    link.toggleAttribute("aria-current", link.getAttribute("href") === `#${view}`);
  }
  if (view === "settings") {
    pageId = id || pageId;
    renderPages();
    loadPages(true);
  } else if (view === "all") {
    renderSettings();
    loadSettings();
  } else if (view === "logs") {
    if (LOG_KINDS.some(([kind]) => kind === id)) logs.kind = id;
    renderLogs();
  } else {
    statusShape = "";
    renderStatus();
  }
}

function showScheme() {
  for (const button of scheme.children) button.setAttribute("aria-pressed", String(button.dataset.scheme === schemeChoice()));
}

scheme.addEventListener("click", e => {
  const button = e.target.closest("button");
  if (!button) return;
  // where only the button of the current choice is shown, a tap goes on to the next
  const order = ["auto", "light", "dark"];
  const alone = [...scheme.children].every(b => b === button || getComputedStyle(b).display === "none");
  keepScheme(alone ? order[(order.indexOf(button.dataset.scheme) + 1) % order.length] : button.dataset.scheme);
  showScheme();
});

showScheme();
window.addEventListener("hashchange", route);
setInterval(() => { if (!document.hidden) refresh(); }, REFRESH);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  refresh();
  followLogs();
  for (const block of blocks.values()) if (block.el.isConnected) loadBlock(block, false);
});
route();
refresh();
