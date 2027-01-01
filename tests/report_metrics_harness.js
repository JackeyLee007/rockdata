// Headless DOM stub for report metrics tab editing tests.
// Usage: node report_metrics_harness.js <inline-report.js>
"use strict";
const fs = require("fs");
const vm = require("vm");
const script = fs.readFileSync(process.argv[2], "utf8");

function assert(cond, msg) {
  if (!cond) { throw new Error("ASSERT FAILED: " + msg); }
}
const noop = function () {};
const ctx = new Proxy({}, {
  get(t, p) { return p in t ? t[p] : noop; },
  set(t, p, v) { t[p] = v; return true; }
});
function makeClassList() {
  const set = new Set();
  return {
    toggle(c, on) { if (on) { set.add(c); } else { set.delete(c); } },
    add(c) { set.add(c); },
    remove(c) { set.delete(c); },
    contains(c) { return set.has(c); }
  };
}
function makeStorage() {
  const data = {};
  return {
    _data: data,
    getItem(k) { return Object.prototype.hasOwnProperty.call(data, k) ? data[k] : null; },
    setItem(k, v) { data[k] = String(v); },
    removeItem(k) { delete data[k]; }
  };
}
let downloaded = null;
let copied = null;
const BlobStub = function (parts, opts) {
  this.text = parts.join("");
  this.type = opts && opts.type;
};
const URLStub = {
  createObjectURL(blob) { downloaded = { blob }; return "blob:test"; },
  revokeObjectURL() {}
};
function El(id, attrs) {
  this.id = id;
  this.attrs = attrs || {};
  this.style = {};
  this.listeners = {};
  this.classList = makeClassList();
  this.value = "";
  this.innerHTML = "";
  this.textContent = "";
  this.disabled = false;
  this.checked = false;
  this.parentElement = null;
}
El.prototype.addEventListener = function (t, fn) {
  (this.listeners[t] = this.listeners[t] || []).push(fn);
};
El.prototype.getBoundingClientRect = function () {
  return { width: 1000, height: 620, left: 0, top: 0 };
};
El.prototype.getContext = function () { return ctx; };
El.prototype.getAttribute = function (k) { return this.attrs[k] || null; };
El.prototype.contains = function () { return false; };
El.prototype.closest = function () { return null; };
El.prototype.querySelector = function () { return null; };
El.prototype.dispatch = function (type, evt) {
  (this.listeners[type] || []).forEach(function (fn) { fn(evt); });
};

const els = {};
function el(id) { return els[id] || (els[id] = new El(id)); }
[
  "canvas-task", "canvas-lineage", "note-task", "note-lineage", "detail-body",
  "detail", "search", "search-results", "view-task", "view-lineage",
  "view-report", "view-metrics", "btn-overview", "btn-back", "focus-depth",
  "show-fields", "mode-label", "tabs", "semantic-status", "semantic-banner",
  "semantic-dialog", "btn-export-semantic", "btn-write-semantic",
  "panel-resizer", "metrics-view", "metrics-table-wrap", "metrics-pager",
  "metrics-status", "metrics-yaml-preview"
].forEach(el);
["canvas-task", "canvas-lineage"].forEach(function (id) {
  const p = new El(id + "-parent");
  p.getBoundingClientRect = function () {
    return { width: 1000, height: 620, left: 0, top: 0 };
  };
  el(id).parentElement = p;
});
el("show-fields").parentElement = new El("sf-label");
el("focus-depth").value = "1";
const tabButtons = ["task", "lineage", "metrics", "report"].map(function (tab) {
  const b = new El("tab-" + tab, { "data-tab": tab });
  if (tab === "task") { b.classList.add("active"); }
  return b;
});
const document = {
  getElementById(id) { return el(id); },
  querySelectorAll(sel) { return sel === "#tabs button" ? tabButtons : []; },
  addEventListener: noop,
  createElement() {
    const a = { href: "", download: "", click() { if (downloaded) { downloaded.name = a.download; } } };
    return a;
  },
  body: { appendChild: noop, removeChild: noop }
};
const storage = makeStorage();
const windowObj = {
  devicePixelRatio: 1,
  location: { pathname: "/tmp/report.html" },
  localStorage: storage,
  addEventListener: noop,
  requestAnimationFrame: noop,
  alert: noop
};
const sandbox = {
  window: windowObj, document,
  requestAnimationFrame: noop,
  console, Math, Date, JSON, Object, Array, String, Number, parseInt,
  parseFloat, isNaN, Infinity, Promise, Error, Blob: BlobStub, URL: URLStub,
  setTimeout: noop,
  navigator: { clipboard: { writeText(text) { copied = text; return Promise.resolve(); } } }
};
windowObj.window = windowObj;
vm.createContext(sandbox);
vm.runInContext(script, sandbox, { timeout: 30000 });

const api = windowObj.__rockdataMetrics;
assert(api, "window.__rockdataMetrics missing");

// Click metrics tab and render.
const metricsTab = tabButtons.find(function (b) { return b.attrs["data-tab"] === "metrics"; });
metricsTab.listeners.click.forEach(function (fn) { fn(); });
assert(el("view-metrics").classList.contains("active"), "metrics view section becomes active");
assert(!el("view-task").classList.contains("active"), "task view section deactivated");
api.initState();
assert(el("metrics-table-wrap").innerHTML.indexOf("metrics-table") >= 0 ||
  el("metrics-view").innerHTML.indexOf("metrics-table-wrap") >= 0, "metrics table markup");

let rows = api.flattenRows();
assert(rows.length === 5, "expected 5 expanded rows, got " + rows.length);
rows = api.filteredRows();
assert(rows.length === 5, "filtered rows all");
rows = api.filter({ query: "销售额" });
assert(rows.some(function (r) { return r.metric_code === "MM_1"; }), "search 销售额 finds MM_1");
rows = api.filter({ l1: "电商", type: "原子指标", status: "unresolved" });
assert(rows.length === 3, "status/l1/type filter unresolved, got " + rows.length);
rows = api.filter({ status: "resolved" });
assert(rows.length === 2, "status resolved filter, got " + rows.length);
rows = api.filter({ query: "no-such-keyword" });
assert(rows.length === 0, "no match filter");

// Edit a common field -> overlay override diff.
api.setField("MM_1", "definition", "人工改写的定义");
let overlay = api.buildOverlay();
assert(overlay.overrides.MM_1 && overlay.overrides.MM_1.definition === "人工改写的定义", "override diff");
assert(!overlay.overrides.MM_1.name, "unchanged fields omitted");
assert(Object.keys(overlay.overrides).length === 1, "only changed metric in overrides");
assert(storage.getItem("rockdata-metrics-draft:/tmp/report.html"), "draft saved to localStorage");
const draft = JSON.parse(storage.getItem("rockdata-metrics-draft:/tmp/report.html"));
assert(draft.overlay_hash === "d3b0c44298fc1c14" || typeof draft.overlay_hash === "string", "draft hash present");

// Editing source tables re-expands rows client-side.
api.setField("MM_1", "source_tables", "fact\nextra_table");
assert(api.flattenRows().some(function (r) {
  return r.metric_code === "MM_1" && r.source_table === "extra_table";
}), "source list edit re-expands rows");

// Reset draft restores effective overlay state.
api.resetDraft();
assert(!storage.getItem("rockdata-metrics-draft:/tmp/report.html"), "draft cleared");
assert(api.flattenRows().length === 5, "rows restored after reset");
assert(api.buildOverlay().overrides.MM_1 === undefined, "no override after reset");

// Add a metric (all fields allowed; code+name required).
api.addMetric({
  metric_code: "NEW_9",
  name: "新指标",
  definition: "人工新增",
  source_dbs: "dws",
  source_tables: "fact",
  source_fields: "region_name",
  l1: "电商",
  metric_type: "原子指标"
});
overlay = api.buildOverlay();
assert(overlay.added.NEW_9 && overlay.added.NEW_9.name === "新指标", "added metric in overlay");
assert(api.flattenRows().some(function (r) { return r.metric_code === "NEW_9"; }), "added metric rows");

// Missing name is rejected.
api.setNewField("metric_code", "BAD_1");
api.setNewField("name", "");
api.saveNew();
overlay = api.buildOverlay();
assert(!overlay.added.BAD_1, "new metric requires name");

// Delete baseline metric -> deleted list; delete added metric -> omitted entirely.
api.deleteMetric("MM_2");
api.deleteMetric("NEW_9");
overlay = api.buildOverlay();
assert(overlay.deleted.indexOf("MM_2") >= 0, "deleted baseline code listed");
assert(!overlay.added.NEW_9, "deleted added metric not emitted");
assert(overlay.deleted.indexOf("NEW_9") < 0, "added code not in deleted list");

// YAML export is valid JSON/YAML and matches overlay; export downloads metrics.yaml.
const yamlText = api.overlayYaml();
const parsed = JSON.parse(yamlText);
assert(parsed.deleted.indexOf("MM_2") >= 0, "yaml content has deleted");
api.exportYaml();
assert(downloaded && downloaded.name === "metrics.yaml", "download triggered");
assert(JSON.parse(downloaded.blob.text).deleted.indexOf("MM_2") >= 0, "downloaded content");
api.copyYaml();
assert(copied && JSON.parse(copied).deleted.indexOf("MM_2") >= 0, "copied content");

console.log("METRICS HARNESS OK");
