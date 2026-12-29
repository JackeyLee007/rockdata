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
const windowObj = {
  devicePixelRatio: 1,
  addEventListener: noop,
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

// overview: nodes live in screen-centered coordinates (w/2, h/2) and physics
// centers there, so the camera must also be centered on (w/2, h/2).
const ovT = lastDrawTranslate();
assert(near(ovT[0], -500) && near(ovT[1], -310),
  "overview camera must center on (w/2, h/2), got translate " + JSON.stringify(ovT));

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

el("focus-depth").value = "2";
el("focus-depth").listeners.change.forEach(function (fn) { fn(); });
assert(el("note-task").textContent.indexOf("深度 2 跳") >= 0, "depth 2 applied");

el("btn-back").listeners.click.forEach(function (fn) { fn(); });
assert(el("note-task").textContent.indexOf("节点 ") === 0,
  "back returns to overview, got: " + el("note-task").textContent);

// stale detail must be cleared when switching tabs
focusViaSearch("t1");
assert(el("detail-body").innerHTML.indexOf("设为中心") >= 0, "detail filled");
clickTab("lineage");
assert(el("detail-body").innerHTML.indexOf("点击图中的节点查看详情") >= 0,
  "tab switch clears stale detail, got: " + el("detail-body").innerHTML.slice(0, 80));

focusViaSearch("dwd.a#id");
assert(el("note-lineage").textContent.indexOf("聚焦：") === 0,
  "field focus should work, got: " + el("note-lineage").textContent);
assert(el("detail-body").innerHTML.indexOf("字段节点") >= 0, "field detail shown");
console.log("DOM SMOKE OK");
