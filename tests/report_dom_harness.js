// Minimal DOM/canvas stub that runs the inline report script in Node and
// asserts focus-mode behaviour. Usage: node report_dom_harness.js <inline.js>
"use strict";
const fs = require("fs");
const vm = require("vm");
const script = fs.readFileSync(process.argv[2], "utf8");

function assert(cond, msg) {
  if (!cond) { throw new Error("ASSERT FAILED: " + msg); }
}
const noop = function () {};
const calls = { translate: [] };
const ctx = new Proxy({
  translate(x, y) { calls.translate.push([x, y]); }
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
El.prototype.dispatch = function (type, evt) {
  (this.listeners[type] || []).forEach(function (fn) { fn(evt); });
};

const els = {};
function el(id) { return els[id] || (els[id] = new El(id)); }
[
  "canvas-task", "canvas-lineage", "note-task", "note-lineage", "detail-body",
  "detail", "search", "search-results", "view-task", "view-lineage",
  "view-report", "btn-overview", "btn-back", "focus-depth", "show-fields",
  "mode-label", "tabs"
].forEach(el);
["canvas-task", "canvas-lineage"].forEach(function (id) {
  const p = new El(id + "-parent");
  p.getBoundingClientRect = function () {
    return { width: 1000, height: 620, left: 0, top: 0 };
  };
  el(id).parentElement = p;
});
const sfLabel = new El("show-fields-label");
el("show-fields").parentElement = sfLabel;
el("focus-depth").value = "1";

const tabButtons = ["task", "lineage", "report"].map(function (tab) {
  const b = new El("tab-" + tab, { "data-tab": tab });
  if (tab === "task") { b.classList.add("active"); }
  return b;
});
const document = {
  getElementById(id) { return el(id); },
  querySelectorAll(sel) { return sel === "#tabs button" ? tabButtons : []; },
  addEventListener: noop
};
let rafCallback = null;
const windowListeners = {};
const windowObj = {
  devicePixelRatio: 1,
  addEventListener: function (t, fn) {
    (windowListeners[t] = windowListeners[t] || []).push(fn);
  },
  requestAnimationFrame: noop
};
const sandbox = {
  window: windowObj, document,
  requestAnimationFrame: function (fn) { rafCallback = fn; },
  console, Math, Date, JSON, Object, Array, String, Number, parseInt,
  parseFloat, isNaN, Infinity
};
windowObj.window = windowObj;
vm.createContext(sandbox);
vm.runInContext(script, sandbox, { timeout: 30000 });

function clickTab(tab) {
  const b = tabButtons.find(function (x) { return x.attrs["data-tab"] === tab; });
  b.listeners.click.forEach(function (fn) { fn(); });
}
function focusViaSearch(query) {
  const search = el("search");
  search.value = query;
  search.listeners.input.forEach(function (fn) { fn(); });
  search.listeners.keydown.forEach(function (fn) {
    fn({ key: "Enter", preventDefault: noop });
  });
}
function lastDrawTranslate() {
  calls.translate = [];
  rafCallback();
  assert(calls.translate.length >= 2, "draw must emit translates");
  return calls.translate[calls.translate.length - 1];
}
function near(a, b) { return Math.abs(a - b) < 1e-6; }
function clickCanvas(canvasId, x, y) {
  const canvas = el(canvasId);
  const evt = { clientX: x, clientY: y, preventDefault: noop };
  canvas.dispatch("mousedown", evt);
  (windowListeners.mouseup || []).forEach(function (fn) { fn(evt); });
}
function dblclickCanvas(canvasId, x, y) {
  // Manual double-click detection fires on two rapid click mouseups, so
  // simulate the real browser sequence of two full clicks.
  clickCanvas(canvasId, x, y);
  clickCanvas(canvasId, x, y);
}
function sleepSync(ms) {
  Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
}
function setDepth(depth) {
  el("focus-depth").value = String(depth);
  el("focus-depth").dispatch("change", {});
}

// overview: nodes use the precomputed layout, so the camera centers on the
// layout bounding box (width/2, height/2) rather than the view center.
const taskLayout = windowObj.ROCKDATA.layouts.task;
const ovT = lastDrawTranslate();
assert(near(ovT[0], -taskLayout.width / 2) && near(ovT[1], -taskLayout.height / 2),
  "overview camera must center on layout center, got translate " + JSON.stringify(ovT) +
  " expected " + JSON.stringify([-taskLayout.width / 2, -taskLayout.height / 2]));

// focus t1: t1 -> t2 -> t3 in task graph
focusViaSearch("t1");
assert(el("note-task").textContent.indexOf("聚焦：a") === 0,
  "focusing task t1 should update note, got: " + el("note-task").textContent);
assert(el("note-task").textContent.indexOf("上游 0 / 下游 1") >= 0,
  "t1 should have 0 upstream / 1 downstream, got: " + el("note-task").textContent);
assert(el("mode-label").textContent.indexOf("聚焦：a") === 0, "mode label focus");
assert(el("btn-back").disabled === false, "back enabled after focus");
const foT = lastDrawTranslate();
assert(near(foT[0], 0) && near(foT[1], 0),
  "focus center node must be at window center, got translate " + JSON.stringify(foT));

setDepth(2);
assert(el("note-task").textContent.indexOf("深度 2 跳") >= 0, "depth 2 applied");
el("btn-back").listeners.click.forEach(function (fn) { fn(); });
assert(el("note-task").textContent.indexOf("节点 ") === 0,
  "back returns to overview, got: " + el("note-task").textContent);
assert(el("focus-depth").value === "1", "back restores previous depth");

// single click on downstream t2 expands one more hop (t3), keeps center t1
focusViaSearch("t1");
clickCanvas("canvas-task", 680, 310);
assert(el("note-task").textContent.indexOf("聚焦：a") === 0,
  "single click must not change center, got: " + el("note-task").textContent);
assert(el("note-task").textContent.indexOf("上游 0 / 下游 2") >= 0,
  "clicking t2 should reveal its downstream t3, got: " + el("note-task").textContent);
assert(el("detail-body").innerHTML.indexOf("t2") >= 0,
  "detail panel should show the clicked node");
assert(el("btn-back").disabled === false, "back enabled");

// double click t2 makes it the new center (wait past the double-click window
// so the two clicks pair with each other, not the earlier single click)
sleepSync(500);
dblclickCanvas("canvas-task", 680, 310);
assert(el("note-task").textContent.indexOf("聚焦：c") === 0,
  "double click should set center, got: " + el("note-task").textContent);
assert(el("note-task").textContent.indexOf("上游 1 / 下游 1") >= 0,
  "t2 should have 1 upstream / 1 downstream, got: " + el("note-task").textContent);

// single click on upstream t2 (of center t3) expands t1
focusViaSearch("t3");
assert(el("note-task").textContent.indexOf("上游 1 / 下游 0") >= 0,
  "t3 starts with 1 upstream, got: " + el("note-task").textContent);
clickCanvas("canvas-task", 320, 310);
assert(el("note-task").textContent.indexOf("上游 2 / 下游 0") >= 0,
  "clicking upstream t2 should reveal t1, got: " + el("note-task").textContent);

// stale detail must be cleared when switching tabs
clickTab("lineage");
assert(el("detail-body").innerHTML.indexOf("点击图中的节点查看详情") >= 0,
  "tab switch clears stale detail, got: " + el("detail-body").innerHTML.slice(0, 80));

// field focus: lineage upstream/downstream, member edge must not count
focusViaSearch("dwd.a#id");
assert(el("note-lineage").textContent.indexOf("聚焦：") === 0,
  "field focus should work, got: " + el("note-lineage").textContent);
assert(el("note-lineage").textContent.indexOf("上游 1 / 下游 1") >= 0,
  "field dwd.a#id should have 1 up / 1 down (parent table excluded), got: " +
  el("note-lineage").textContent);
assert(el("detail-body").innerHTML.indexOf("上游字段") >= 0 &&
  el("detail-body").innerHTML.indexOf("下游字段") >= 0,
  "field detail shows upstream/downstream fields");
assert(el("detail-body").innerHTML.indexOf("ods.b") >= 0 &&
  el("detail-body").innerHTML.indexOf("dws.c") >= 0,
  "field detail lists upstream and downstream field tables");

// table detail shows table lineage
focusViaSearch("dwd.a");
assert(el("detail-body").innerHTML.indexOf("上游表") >= 0 &&
  el("detail-body").innerHTML.indexOf("下游表") >= 0,
  "table detail shows upstream/downstream tables");
assert(el("detail-body").innerHTML.indexOf("ods.b") >= 0 &&
  el("detail-body").innerHTML.indexOf("dws.c") >= 0,
  "table detail lists upstream and downstream tables");

console.log("DOM SMOKE OK");
