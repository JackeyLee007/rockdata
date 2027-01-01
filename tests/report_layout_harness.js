// Headless DOM/canvas stub for precomputed report layout tests.
// Usage: node report_layout_harness.js <inline-report.js>
"use strict";
const fs = require("fs");
const vm = require("vm");
const script = fs.readFileSync(process.argv[2], "utf8");

function assert(cond, msg) {
  if (!cond) { throw new Error("ASSERT FAILED: " + msg); }
}
const noop = function () {};
const canvasCalls = { fillText: [], fillRect: [], strokeStyles: [] };
const ctx = new Proxy({
  fillText(text) { canvasCalls.fillText.push(String(text)); },
  fillRect() { canvasCalls.fillRect.push(true); },
  set strokeStyle(v) { canvasCalls.strokeStyles.push(String(v)); },
  get strokeStyle() { return ""; }
}, {
  get(t, p) { return p in t ? t[p] : noop; },
  set(t, p, v) { t[p] = v; return true; }
});
function makeClassList(initial) {
  const set = new Set(initial || []);
  return {
    toggle(c, on) {
      if (on === undefined) { set.has(c) ? set.delete(c) : set.add(c); }
      else if (on) { set.add(c); } else { set.delete(c); }
    },
    add(c) { set.add(c); },
    remove(c) { set.delete(c); },
    contains(c) { return set.has(c); }
  };
}
function makeStorage() {
  const data = {};
  return {
    getItem(k) { return Object.prototype.hasOwnProperty.call(data, k) ? data[k] : null; },
    setItem(k, v) { data[k] = String(v); },
    removeItem(k) { delete data[k]; }
  };
}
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
  "btn-reset-layout", "btn-reshuffle-layout", "metrics-view",
  "metrics-table-wrap", "metrics-pager", "metrics-status",
  "metrics-yaml-preview", "panel-resizer"
].forEach(el);
["canvas-task", "canvas-lineage"].forEach(function (id) {
  const p = new El(id + "-parent");
  p.getBoundingClientRect = function () {
    return { width: 1000, height: 620, left: 0, top: 0 };
  };
  el(id).parentElement = p;
});
el("show-fields").parentElement = new El("show-fields-label");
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
  createElement() { return { href: "", download: "", click: noop }; },
  body: { appendChild: noop, removeChild: noop }
};
const windowObj = {
  devicePixelRatio: 1,
  location: { pathname: "/tmp/report.html" },
  localStorage: makeStorage(),
  addEventListener: noop,
  requestAnimationFrame: noop,
  alert: noop
};
const sandbox = {
  window: windowObj, document,
  requestAnimationFrame: noop,
  console, Math, Date, JSON, Object, Array, String, Number, parseInt,
  parseFloat, isNaN, Infinity, Promise, Error,
  Blob: function (parts) { this.text = parts.join(""); },
  URL: { createObjectURL() { return "blob:x"; }, revokeObjectURL: noop },
  navigator: { clipboard: { writeText() { return Promise.resolve(); } } },
  setTimeout: noop
};
windowObj.window = windowObj;
vm.createContext(sandbox);
vm.runInContext(script, sandbox, { timeout: 30000 });

const graph = windowObj.__rockdataGraph;
assert(graph, "window.__rockdataGraph missing");
const DATA = windowObj.ROCKDATA;
const taskLayout = DATA.layouts.task;
const taskView = graph.view("task");
assert(taskView.getLayoutKey() === "task", "task view uses task layout");

function near(a, b) { return Math.abs(a - b) < 0.01; }
function clusterCenter(layout, nodeId) {
  const group = layout.groups[nodeId];
  const cl = layout.clusters.find(function (c) { return c.group === group; });
  return [cl.x + cl.w / 2, cl.y + cl.h / 2];
}
function assertPositionsMatch(pos, layout, msg) {
  Object.keys(layout.nodes).forEach(function (id) {
    const actual = pos[id];
    const expected = layout.nodes[id];
    assert(actual && near(actual[0], expected[0]) && near(actual[1], expected[1]),
      msg + " node " + id + " got " + JSON.stringify(actual) +
      " expected " + JSON.stringify(expected));
  });
}

// Before the first frame, nodes sit at their cluster centers (transition start).
let pos = taskView.getNodePositions();
assert(Object.keys(pos).length === 5, "5 task nodes");
Object.keys(pos).forEach(function (id) {
  const center = clusterCenter(taskLayout, id);
  assert(near(pos[id][0], center[0]) && near(pos[id][1], center[1]),
    "initial position at cluster center for " + id);
});

// 300ms deterministic transition: t=0 -> mid -> final.
taskView.advance(1000);
taskView.advance(1150);
pos = taskView.getNodePositions();
let sawMid = false;
Object.keys(pos).forEach(function (id) {
  const target = taskLayout.nodes[id];
  const center = clusterCenter(taskLayout, id);
  if (!near(pos[id][0], center[0]) && !near(pos[id][0], target[0])) { sawMid = true; }
});
assert(sawMid, "mid-transition positions move away from cluster center");
taskView.advance(1300);
pos = taskView.getNodePositions();
assertPositionsMatch(pos, taskLayout, "after 300ms transition");
// No physics simulation afterwards: positions stay put.
taskView.advance(9999);
assertPositionsMatch(taskView.getNodePositions(), taskLayout, "after extra frames");

// Cluster boxes, labels and cross-cluster edge fading were drawn.
const groupLabel = taskLayout.clusters[0].group + " (" + taskLayout.clusters[0].count + ")";
assert(canvasCalls.fillText.indexOf(groupLabel) >= 0, "cluster label drawn");
assert(canvasCalls.fillRect.length > 0, "cluster background drawn");
assert(canvasCalls.strokeStyles.indexOf("rgba(100,116,139,0.22)") >= 0,
  "cross-cluster edge fade style used");

// Reshuffle preserves cluster membership/position set and is session-only.
const clusterIds = Object.keys(taskLayout.groups).filter(function (id) {
  return taskLayout.groups[id] === "业务流程/ODS_OA";
});
const defaultPositions = clusterIds.map(function (id) { return taskLayout.nodes[id]; });
taskView.reshuffleLayout();
const shuffled = taskView.getNodePositions();
clusterIds.forEach(function (id) {
  const matched = defaultPositions.some(function (p) {
    return near(shuffled[id][0], p[0]) && near(shuffled[id][1], p[1]);
  });
  assert(matched, "reshuffle keeps cluster positions for " + id);
});
const changed = clusterIds.some(function (id) {
  return !near(shuffled[id][0], taskLayout.nodes[id][0]) ||
    !near(shuffled[id][1], taskLayout.nodes[id][1]);
});
assert(changed, "reshuffle changes order within the 4-node cluster");

// Tab switch away and back keeps reshuffled positions (session retention).
function clickTab(tab) {
  const b = tabButtons.find(function (x) { return x.attrs["data-tab"] === tab; });
  b.listeners.click.forEach(function (fn) { fn(); });
}
clickTab("metrics");
assert(el("btn-reset-layout").disabled === true, "layout buttons disabled off graph tabs");
clickTab("task");
assert(el("btn-reset-layout").disabled === false, "layout buttons enabled on graph tabs");
assert(el("btn-reshuffle-layout").disabled === false, "reshuffle button enabled");
const afterTab = taskView.getNodePositions();
clusterIds.forEach(function (id) {
  assert(near(afterTab[id][0], shuffled[id][0]) && near(afterTab[id][1], shuffled[id][1]),
    "tab switch keeps reshuffled position for " + id);
});

// Reset button restores the precomputed default layout.
el("btn-reset-layout").listeners.click.forEach(function (fn) { fn(); });
assertPositionsMatch(taskView.getNodePositions(), taskLayout, "reset layout");

// Lineage fields mode also uses its precomputed layout.
const lineageView = graph.view("lineage");
lineageView.setShowFields(true);
assert(lineageView.getLayoutKey() === "lineageFields", "fields mode layout key");
lineageView.advance(2000);
lineageView.advance(2300);
assertPositionsMatch(
  lineageView.getNodePositions(), DATA.layouts.lineageFields, "lineage fields layout"
);

console.log("LAYOUT HARNESS OK");
