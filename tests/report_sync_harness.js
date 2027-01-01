// Minimal DOM stub for testing the sync-metadata button/dialog in the report.
// Usage: node report_sync_harness.js <inline.js> <expect|absent> <search-query> <table-id> <config-path>
"use strict";
const fs = require("fs");
const vm = require("vm");
const script = fs.readFileSync(process.argv[2], "utf8");
const mode = process.argv[3] || "expect";
const query = process.argv[4] || "dwd.a";
const tableId = process.argv[5] || "dlf.spark_catalog.dwd.a";
const configPath = process.argv[6] || "";

function assert(cond, msg) {
  if (!cond) { throw new Error("ASSERT FAILED: " + msg); }
}
const noop = function () {};
const ctx = new Proxy({}, {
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
function makeContext() {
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
    "mode-label", "tabs", "semantic-status", "semantic-banner",
    "semantic-dialog", "btn-export-semantic", "btn-write-semantic",
    "panel-resizer"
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
  const tabButtons = ["task", "lineage", "report"].map(function (tab) {
    const b = new El("tab-" + tab, { "data-tab": tab });
    if (tab === "task") { b.classList.add("active"); }
    return b;
  });
  const document = {
    getElementById(id) { return el(id); },
    querySelectorAll(sel) { return sel === "#tabs button" ? tabButtons : []; },
    addEventListener: noop,
    createElement() {
      const a = { href: "", download: "", click() { downloaded.name = a.download; } };
      return a;
    },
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
    parseFloat, isNaN, Infinity, Promise, Error, Blob: BlobStub, URL: URLStub,
    setTimeout: noop,
    navigator: {
      clipboard: {
        writeText(text) { copied = text; return Promise.resolve(); }
      }
    }
  };
  windowObj.window = windowObj;
  vm.createContext(sandbox);
  vm.runInContext(script, sandbox, { timeout: 30000 });

  function clickTab(tab) {
    const b = tabButtons.find(function (x) { return x.attrs["data-tab"] === tab; });
    b.listeners.click.forEach(function (fn) { fn(); });
  }
  function focusViaSearch(q) {
    const search = el("search");
    search.value = q;
    search.listeners.input.forEach(function (fn) { fn(); });
    search.listeners.keydown.forEach(function (fn) {
      fn({ key: "Enter", preventDefault: noop });
    });
  }
  return { el, document, clickTab, focusViaSearch };
}

(async function main() {
  const ctx = makeContext();
  if (mode === "task") {
    ctx.clickTab("task");
    ctx.focusViaSearch(query);
    const taskDetail = ctx.el("detail-body").innerHTML;
    assert(taskDetail.indexOf("sync-task-btn") >= 0, "task detail renders sync task button");
    assert(taskDetail.indexOf("同步任务") >= 0, "task detail shows sync task label");
    assert(taskDetail.indexOf("api desc") >= 0 || taskDetail.indexOf("local desc") >= 0,
      "task detail shows description field");
    const taskButtonTarget = {
      getAttribute(k) { return k === "data-sync-task" ? tableId : null; },
      closest(sel) { return sel === ".sync-task-btn" ? this : null; }
    };
    (ctx.el("detail").listeners.click || []).forEach(function (fn) {
      fn({ target: taskButtonTarget });
    });
    const taskDialog = ctx.el("semantic-dialog");
    assert(taskDialog.classList.contains("open"), "task sync dialog opens");
    assert(taskDialog.innerHTML.indexOf("同步任务") >= 0, "task dialog title rendered");
    assert(taskDialog.innerHTML.indexOf("rockdata task sync") >= 0,
      "task dialog shows sync command");
    assert(taskDialog.innerHTML.indexOf(tableId) >= 0, "task dialog contains task id");
    const taskCopyTarget = {
      closest(sel) { return sel === "[data-dialog-action]" ? this : null; },
      getAttribute(k) { return k === "data-dialog-action" ? "task-sync-copy" : null; }
    };
    (taskDialog.listeners.click || []).forEach(function (fn) {
      fn({ target: taskCopyTarget });
    });
    await Promise.resolve();
    const expectedTaskCmd = "rockdata task sync '" + tableId + "'";
    assert(copied === expectedTaskCmd,
      "task copy writes exact command, got: " + JSON.stringify(copied));
    const taskDownloadTarget = {
      closest(sel) { return sel === "[data-dialog-action]" ? this : null; },
      getAttribute(k) { return k === "data-dialog-action" ? "task-sync-download" : null; }
    };
    (taskDialog.listeners.click || []).forEach(function (fn) {
      fn({ target: taskDownloadTarget });
    });
    assert(downloaded && downloaded.name === "sync-task-" + tableId + ".sh",
      "task download filename, got: " + JSON.stringify(downloaded && downloaded.name));
    const taskScript = downloaded.blob.text;
    assert(taskScript.indexOf(expectedTaskCmd) >= 0, "task script runs sync command");
    if (configPath) {
      assert(taskScript.indexOf("--config '" + configPath + "'") >= 0,
        "task script embeds config path, got: " + taskScript);
    }
    console.log("TASK SYNC REPORT OK");
    return;
  }
  ctx.clickTab("lineage");
  ctx.focusViaSearch(query);
  const detailHtml = ctx.el("detail-body").innerHTML;
  if (mode === "absent") {
    assert(detailHtml.indexOf("sync-meta-btn") < 0,
      "non-DLF table detail must not render sync button, got: " + detailHtml.slice(0, 200));
    console.log("SYNC REPORT ABSENT OK");
    return;
  }
  assert(detailHtml.indexOf("同步元数据") >= 0, "table detail renders sync button");
  assert(detailHtml.indexOf("sync-meta-btn") >= 0, "table detail has sync button class");
  assert(detailHtml.indexOf(tableId) >= 0, "sync button carries table id");

  const syncButtonTarget = {
    getAttribute(k) {
      return k === "data-sync-table" ? tableId : null;
    },
    closest(sel) {
      return sel === ".sync-meta-btn" ? this : null;
    }
  };
  (ctx.el("detail").listeners.click || []).forEach(function (fn) {
    fn({ target: syncButtonTarget });
  });
  const dialog = ctx.el("semantic-dialog");
  assert(dialog.classList.contains("open"), "sync dialog opens");
  assert(dialog.innerHTML.indexOf("同步元数据") >= 0, "dialog title rendered");
  assert(dialog.innerHTML.indexOf("rockdata table sync-metadata") >= 0,
    "dialog shows sync command");
  assert(dialog.innerHTML.indexOf(tableId) >= 0, "dialog command contains table id");
  assert(dialog.innerHTML.indexOf("复制命令") >= 0, "copy button rendered");
  assert(dialog.innerHTML.indexOf("下载 .sh") >= 0, "download button rendered");

  // Trigger copy action.
  const copyTarget = {
    closest(sel) {
      return sel === "[data-dialog-action]" ? this : null;
    },
    getAttribute(k) {
      return k === "data-dialog-action" ? "sync-copy" : null;
    }
  };
  (dialog.listeners.click || []).forEach(function (fn) {
    fn({ target: copyTarget });
  });
  await Promise.resolve();
  const expectedCmd = "rockdata table sync-metadata '" + tableId + "'";
  assert(copied === expectedCmd,
    "copy writes exact command, got: " + JSON.stringify(copied));

  // Trigger download action.
  const downloadTarget = {
    closest(sel) {
      return sel === "[data-dialog-action]" ? this : null;
    },
    getAttribute(k) {
      return k === "data-dialog-action" ? "sync-download" : null;
    }
  };
  (dialog.listeners.click || []).forEach(function (fn) {
    fn({ target: downloadTarget });
  });
  assert(downloaded && downloaded.name,
    "download triggered with a filename");
  assert(downloaded.name === "sync-metadata-" + tableId + ".sh",
    "script filename uses table id, got: " + downloaded.name);
  const scriptText = downloaded.blob.text;
  assert(scriptText.indexOf("#!/usr/bin/env bash") === 0, "script has bash shebang");
  assert(scriptText.indexOf("set -euo pipefail") >= 0, "script sets strict mode");
  assert(scriptText.indexOf(expectedCmd) >= 0, "script runs sync command");
  if (configPath) {
    assert(scriptText.indexOf("--config '" + configPath + "'") >= 0,
      "script embeds absolute config path, got: " + scriptText);
  }
  console.log("SYNC REPORT SMOKE OK");
})();
