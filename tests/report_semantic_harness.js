// Headless DOM/canvas stub for report semantic editing tests.
// Usage: node report_semantic_harness.js <inline-report.js> [export-dir]
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const script = fs.readFileSync(process.argv[2], "utf8");
const exportDir = process.argv[3] || null;

function assert(cond, msg) {
  if (!cond) { throw new Error("ASSERT FAILED: " + msg); }
}
const noop = function () {};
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
function makeStorage(initial) {
  const data = initial || {};
  return {
    _data: data,
    getItem(k) { return Object.prototype.hasOwnProperty.call(data, k) ? data[k] : null; },
    setItem(k, v) { data[k] = String(v); },
    removeItem(k) { delete data[k]; }
  };
}
function makeContext(sharedStorage) {
  const ctx = new Proxy({}, {
    get(t, p) { return p in t ? t[p] : noop; },
    set(t, p, v) { t[p] = v; return true; }
  });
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
    "semantic-dialog", "btn-export-semantic", "btn-write-semantic"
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
    addEventListener: noop
  };
  let rafCallback = null;
  const storage = sharedStorage || makeStorage();
  const windowListeners = {};
  const windowObj = {
    devicePixelRatio: 1,
    location: { pathname: "/tmp/report.html" },
    localStorage: storage,
    addEventListener(t, fn) { (windowListeners[t] = windowListeners[t] || []).push(fn); },
    requestAnimationFrame: noop,
    alert: noop
  };
  const sandbox = {
    window: windowObj, document,
    requestAnimationFrame: function (fn) { rafCallback = fn; },
    console, Math, Date, JSON, Object, Array, String, Number, parseInt,
    parseFloat, isNaN, Infinity, Promise, Error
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
  return {
    el, document, windowObj, storage, sandbox, windowListeners,
    api: windowObj.__rockdataSemantic,
    clickTab, focusViaSearch
  };
}

const first = makeContext();
const api = first.api;
assert(api, "semantic API exposed");
const T_DWS = "spark_catalog.spark_catalog.dws.c";
const T_DWD = "spark_catalog.spark_catalog.dwd.a";
const T_ODS = "spark_catalog.spark_catalog.ods.b";
const F_AMT = "spark_catalog.spark_catalog.dwd.a.amt";
const F_TOTAL = "spark_catalog.spark_catalog.dws.c.total";

// baseline embedded from fixture overlay
let state = api.getState();
assert(state.semantic.tables[T_DWS].description === "汇总表",
  "baseline table description embedded");
assert(state.semantic.tables[T_DWS].columns.total.description === "总金额",
  "baseline column description embedded");
assert(state.semantic.tables[T_DWS].columns.total.source === "llm",
  "baseline column source embedded");
assert(state.semantic.transforms.length === 1, "baseline transform embedded");
assert(state.semantic.synonyms.length === 1, "baseline synonym embedded");
assert(state.canonical.canonical_fields.length === 1, "baseline canonical embedded");
assert(state.relationships.relationships.length === 1, "baseline relationship embedded");
assert(api.countChanges() === 0, "baseline starts clean");

// UI integration: detail panels contain semantic editing controls
first.clickTab("lineage");
first.focusViaSearch("dws.c");
let detailHtml = first.el("detail-body").innerHTML;
assert(detailHtml.indexOf("sem-edit-table-desc") >= 0, "table desc edit button rendered");
assert(detailHtml.indexOf("sem-edit-col-desc") >= 0, "column desc edit button rendered");
assert(detailHtml.indexOf("sem-new-rel") >= 0, "relationship section rendered");
first.focusViaSearch("dwd.a#amt");
detailHtml = first.el("detail-body").innerHTML;
assert(detailHtml.indexOf("sem-edit-field-desc") >= 0, "field desc edit button rendered");
assert(detailHtml.indexOf("sem-edit-canonical") >= 0, "canonical section rendered");
assert(detailHtml.indexOf("sem-new-transform") >= 0, "transform section rendered");
assert(detailHtml.indexOf("sem-new-synonym") >= 0, "synonym section rendered");

// resizable split pane: drag resizer clamps width and adapts graph canvas
const resizer = first.el("panel-resizer");
const detailAside = first.el("detail");
resizer.dispatch("mousedown", { clientX: 600, preventDefault: noop });
(first.windowListeners.mousemove || []).forEach(function (fn) {
  fn({ clientX: 400, preventDefault: noop });
});
assert(detailAside.style.width === "577px",
  "dragging resizer updates detail width, got " + detailAside.style.width);
(first.windowListeners.mousemove || []).forEach(function (fn) {
  fn({ clientX: 50, preventDefault: noop });
});
assert(detailAside.style.width === "656px",
  "detail width clamped to leave min graph width, got " + detailAside.style.width);
(first.windowListeners.mousemove || []).forEach(function (fn) {
  fn({ clientX: 990, preventDefault: noop });
});
assert(detailAside.style.width === "220px",
  "detail width clamped to minimum, got " + detailAside.style.width);
(first.windowListeners.mouseup || []).forEach(function (fn) { fn({}); });
const storedWidths = Object.keys(first.storage._data).map(function (k) {
  return first.storage._data[k];
});
assert(storedWidths.indexOf("220") >= 0, "detail width persisted to localStorage");

// mutations
api.setTableDescription(T_DWS, "手写汇总表");
state = api.getState();
assert(state.semantic.tables[T_DWS].description === "手写汇总表" &&
  state.semantic.tables[T_DWS].source === "human", "table description updated human");
assert(api.countChanges() >= 1, "change count tracks edits");

api.setColumnDescription(T_DWD, "id", "手写主键");
api.setColumnDescription(T_ODS, "id", "临时ID");
assert(api.getState().semantic.tables[T_ODS].columns.id.description === "临时ID",
  "column desc added on new table");
api.setColumnDescription(T_ODS, "id", "");
assert(!api.getState().semantic.tables[T_ODS], "clear column desc removes empty entry");

// clearing table desc keeps existing column entries
api.setTableDescription(T_DWS, "");
state = api.getState();
assert(state.semantic.tables[T_DWS] &&
  state.semantic.tables[T_DWS].description === undefined &&
  state.semantic.tables[T_DWS].columns.total.description === "总金额",
  "clear table desc keeps columns");
api.setTableDescription(T_DWS, "手写汇总表");

api.saveCanonical("dwd.a.amt", "dws.c.total", "手写标准", F_AMT);
state = api.getState();
assert(state.canonical.canonical_fields.length === 1 &&
  state.canonical.canonical_fields[0].field === F_AMT &&
  state.canonical.canonical_fields[0].aliases[0] === F_TOTAL &&
  state.canonical.canonical_fields[0].reason === "手写标准",
  "canonical saved and normalized");

api.saveTransform("dwd.a.amt", "dws.c.total", "手写加工", F_AMT, F_TOTAL);
api.saveTransform("dwd.a.id", "dws.c.id", "临时加工");
assert(api.getState().semantic.transforms.length === 2, "transform added");
api.deleteTransform("spark_catalog.spark_catalog.dwd.a.id",
  "spark_catalog.spark_catalog.dws.c.id");
state = api.getState();
assert(state.semantic.transforms.length === 1 &&
  state.semantic.transforms[0].description === "手写加工" &&
  state.semantic.transforms[0].source === "human", "transform updated/deleted");

const SY_KEY = F_AMT + "|" + F_TOTAL;
api.saveSynonym("dwd.a.amt\ndws.c.total", "手写同义", SY_KEY);
api.saveSynonym("dwd.a.id,dws.c.id", "临时同义");
assert(api.getState().semantic.synonyms.length === 2, "synonym added");
api.deleteSynonym(
  "spark_catalog.spark_catalog.dwd.a.id|spark_catalog.spark_catalog.dws.c.id"
);
state = api.getState();
assert(state.semantic.synonyms.length === 1 &&
  state.semantic.synonyms[0].reason === "手写同义", "synonym updated/deleted");

api.saveRelationship("a_c", "dwd__a\ndws__c", "MANY_TO_ONE",
  "dwd__a.id = dws__c.order_id", "a_c");
api.saveRelationship("new_rel", "dwd__a,dws__c", "ONE_TO_ONE",
  "dwd__a.id = dws__c.id");
assert(api.getState().relationships.relationships.length === 2, "relationship added");
api.deleteRelationship("new_rel");
state = api.getState();
assert(state.relationships.relationships.length === 1 &&
  state.relationships.relationships[0].condition === "dwd__a.id = dws__c.order_id",
  "relationship updated/deleted");

// join model/field selectors and condition builder
assert(api.validModels().indexOf("dwd__a") >= 0 &&
  api.validModels().indexOf("dws__c") >= 0, "valid models include typed tables");
assert(JSON.stringify(api.fieldsForModel("dwd__a")) === JSON.stringify(["id", "amt"]),
  "fieldsForModel returns typed columns in ordinal order");
assert(api.joinConditionLine("dwd__a", "id", "dws__c", "total") ===
  "dwd__a.id=dws__c.total", "join condition line puts current model field first");
assert(JSON.stringify(api.orderModelsForCurrent("dws__c\ndwd__a", "dwd__a")) ===
  JSON.stringify(["dwd__a", "dws__c"]), "models order puts current model first");

let appendResult = api.appendJoinCondition("", "dwd__a.id=dws__c.total");
assert(appendResult.duplicate === false && appendResult.text === "dwd__a.id=dws__c.total",
  "first condition has no AND");
appendResult = api.appendJoinCondition(appendResult.text, "dwd__a.amt=dws__c.id");
assert(appendResult.text === "dwd__a.id=dws__c.total\nAND dwd__a.amt=dws__c.id",
  "subsequent condition gets newline AND");
appendResult = api.appendJoinCondition("dwd__a.id=dws__c.total\n  ", "dwd__a.amt=dws__c.id");
assert(appendResult.text === "dwd__a.id=dws__c.total\nAND dwd__a.amt=dws__c.id",
  "trailing whitespace trimmed before AND");
appendResult = api.appendJoinCondition(
  "dwd__a.id=dws__c.total\nAND   DWD__A.ID=DWS__C.TOTAL", "dwd__a.id=dws__c.total");
assert(appendResult.duplicate === true, "duplicate condition detected case-insensitively");

const newFormHtml = api.relationshipFormHtml(
  { name: "", models: ["dwd__a", ""], join_type: "MANY_TO_ONE", condition: "" }, "dwd__a");
assert(newFormHtml.indexOf("sem-join-current-field") >= 0 &&
  newFormHtml.indexOf("sem-join-target-model") >= 0 &&
  newFormHtml.indexOf("sem-join-target-model-list") >= 0 &&
  newFormHtml.indexOf("sem-join-target-field") >= 0 &&
  newFormHtml.indexOf("sem-add-join-condition") >= 0,
  "relationship form renders join selector controls");
assert(newFormHtml.indexOf("id (BIGINT)") >= 0 && newFormHtml.indexOf("amt (DECIMAL") >= 0,
  "field options show name (type)");
const searchedModels = api.searchModels("dws", "dwd__a");
assert(searchedModels.total === 1 && searchedModels.matches[0] === "dws__c",
  "searchModels filters by substring");
const allModels = api.searchModels("", "dwd__a", 20);
assert(allModels.matches.indexOf("dwd__a") < 0 &&
  allModels.matches.indexOf("dws__c") >= 0,
  "searchModels excludes current model");
const comboForm = {
  getAttribute: function (name) {
    return name === "data-current-model" ? "dwd__a" : null;
  }
};
const comboInput = first.el("sem-join-target-model");
comboInput.value = "dws";
comboInput.closest = function (sel) {
  return sel === ".sem-edit-form" ? comboForm : null;
};
(first.el("detail").listeners.input || []).forEach(function (fn) {
  fn({ target: comboInput });
});
const comboList = first.el("sem-join-target-model-list");
assert(comboList.innerHTML.indexOf("dws__c") >= 0 && comboList.classList.contains("open"),
  "typing target model shows filtered dropdown");
assert(comboList.innerHTML.indexOf("dwd__a") < 0,
  "filtered dropdown excludes current model");
const comboItem = {
  closest: function (sel) {
    if (sel === ".sem-combo-item") { return comboItem; }
    if (sel === ".sem-edit-form") { return comboForm; }
    return null;
  },
  getAttribute: function (name) {
    return name === "data-model-option" ? "dws__c" : null;
  }
};
(first.el("detail").listeners.click || []).forEach(function (fn) {
  fn({ target: comboItem });
});
assert(comboInput.value === "dws__c", "clicking model option fills input");
assert(first.el("sem-join-target-field").innerHTML.indexOf("total") >= 0,
  "clicking model option populates target fields");
assert(first.el("sem-rel-models").value === "dwd__a\ndws__c",
  "clicking model option updates models");
assert(!comboList.classList.contains("open"), "model dropdown closes after selection");
const editFormHtml = api.relationshipFormHtml(
  { name: "a_c", models: ["dws__c", "dwd__a"], join_type: "MANY_TO_ONE",
    condition: "dwd__a.id = dws__c.id" }, "dwd__a");
assert(editFormHtml.indexOf("value='dws__c'") >= 0 &&
  editFormHtml.indexOf("请选择目标字段") >= 0,
  "existing relationship prefills target model but leaves fields empty");
assert(editFormHtml.indexOf("<textarea id='sem-rel-models' rows='2'>dwd__a\ndws__c</textarea>") >= 0,
  "existing relationship models reordered with current first");
const invalidFormHtml = api.relationshipFormHtml(
  { name: "", models: ["missing", ""], join_type: "MANY_TO_ONE", condition: "" }, "missing");
assert(invalidFormHtml.indexOf("无法使用字段选择器") >= 0 &&
  invalidFormHtml.indexOf("sem-join-current-field") < 0,
  "non-model table shows manual fallback hint");

const fakeForm = {
  getAttribute: function (name) { return name === "data-current-model" ? "dwd__a" : null; }
};
first.el("sem-join-current-field").value = "id";
first.el("sem-join-target-model").value = "dws__c";
first.el("sem-join-target-field").value = "total";
first.el("sem-rel-condition").value = "";
first.el("sem-rel-models").value = "";
api.addJoinCondition(fakeForm);
assert(first.el("sem-rel-condition").value === "dwd__a.id=dws__c.total",
  "addJoinCondition appends first condition");
assert(first.el("sem-rel-models").value === "dwd__a\ndws__c",
  "addJoinCondition writes current+target models");
first.el("sem-join-current-field").value = "amt";
first.el("sem-join-target-field").value = "id";
api.addJoinCondition(fakeForm);
assert(first.el("sem-rel-condition").value ===
  "dwd__a.id=dws__c.total\nAND dwd__a.amt=dws__c.id",
  "addJoinCondition appends AND line");
first.el("sem-join-current-field").value = "id";
first.el("sem-join-target-field").value = "total";
api.addJoinCondition(fakeForm);
assert(first.el("sem-rel-condition").value ===
  "dwd__a.id=dws__c.total\nAND dwd__a.amt=dws__c.id",
  "duplicate addJoinCondition leaves condition unchanged");
first.el("sem-join-target-model").value = "dwd__a";
let addThrew = false;
try { api.addJoinCondition(fakeForm); } catch (err) { addThrew = true; }
assert(addThrew, "addJoinCondition rejects current model as target");

// YAML serialize + parse roundtrip
const semYaml = api.serializeSemanticYaml();
assert(semYaml.indexOf('"spark_catalog.spark_catalog.dws.c"') >= 0,
  "YAML uses full 4-part table id");
assert(semYaml.indexOf('"手写汇总表"') >= 0, "YAML contains edited description");
const parsedYaml = api.parseYaml(semYaml);
assert(parsedYaml.tables[T_DWS].description === "手写汇总表", "serialized YAML parses back");
assert(parsedYaml.tables[T_DWD].columns.id.description === "手写主键",
  "serialized column description parses back");
assert(parsedYaml.transforms[0].description === "手写加工", "serialized transform parses");
assert(api.parseYaml("description: |\n  多行\n  说明\n").description === "多行\n说明\n" ||
  api.parseYaml("description: |\n  多行\n  说明\n").description === "多行\n说明",
  "block scalar parses");
const sample = [
  "# comment",
  "tables:",
  "  dwd.a:",
  "    description: \"表: 描述\" # trailing",
  "    source: human",
  "    columns:",
  "      total: {description: 总金额, source: llm}",
  "transforms:",
  "  - from: dwd.a.total",
  "    to: dws.c.total",
  "    description: 汇总",
  "    source: llm",
  "synonyms:",
  "  - fields: [dwd.a.amt, dws.c.total]",
  "    reason: 同义"
].join("\n");
const sampleParsed = api.parseYaml(sample);
assert(sampleParsed.tables["dwd.a"].description === "表: 描述", "comment/quoted scalar");
assert(sampleParsed.tables["dwd.a"].columns.total.source === "llm", "inline mapping");
assert(sampleParsed.transforms[0].from === "dwd.a.total", "sequence mapping");
assert(sampleParsed.synonyms[0].fields.length === 2, "inline list");

// three-way merge with disk content
const diskText = [
  "tables:",
  "  dws.c:",
  "    description: 磁盘汇总",
  "    source: human",
  "    columns:",
  "      total: {description: 磁盘金额, source: llm}",
  "  dwd.newtab:",
  "    description: 磁盘独有表",
  "    source: human",
  "transforms: []",
  "synonyms: []",
  ""
].join("\n");
const merged = api.mergeFileWithDisk("semantic.yaml", diskText);
const mergedParsed = api.parseYaml(merged.content);
assert(mergedParsed.tables[T_DWS].description === "手写汇总表",
  "merge applies working edit");
assert(mergedParsed.tables[T_DWS].columns.total.description === "磁盘金额",
  "merge keeps disk-only change to unchanged entry");
assert(mergedParsed.tables["spark_catalog.spark_catalog.dwd.newtab"].description === "磁盘独有表",
  "merge keeps disk-only extra table");
assert(mergedParsed.synonyms[0].reason === "手写同义", "merge applies working synonym");
assert(mergedParsed.transforms.length === 1 && mergedParsed.transforms[0].description === "手写加工",
  "merge applies working transform");

let mergeThrew = false;
try {
  api.mergeFileWithDisk("semantic.yaml", "tables:\n  - broken\n");
} catch (err) {
  mergeThrew = true;
}
assert(mergeThrew, "invalid disk YAML aborts merge");

// draft persistence via localStorage
api.saveDraft();
const draftKey = Object.keys(first.storage._data).filter(function (k) {
  return k.indexOf("rockdata-semantic-draft:") === 0;
})[0];
assert(draftKey && first.storage._data[draftKey] !== undefined,
  "draft stored in localStorage");
const restored = makeContext(first.storage);
assert(restored.api.getState().semantic.tables[T_DWS].description === "手写汇总表",
  "draft restored across page reload");
assert(restored.el("semantic-banner").innerHTML.indexOf("已恢复本地语义草稿") >= 0,
  "restored draft message shown");

// baseline hash mismatch => prompt keep/discard
const staleStorage = makeStorage(JSON.parse(JSON.stringify(first.storage._data)));
const draftObj = JSON.parse(staleStorage._data[draftKey]);
draftObj.overlayHash = "stale-hash";
staleStorage._data[draftKey] = JSON.stringify(draftObj);
const staleCtx = makeContext(staleStorage);
assert(staleCtx.api.getState().semantic.tables[T_DWS].description === "汇总表",
  "stale draft not auto-applied");
assert(staleCtx.el("semantic-banner").innerHTML.indexOf("保留草稿") >= 0 &&
  staleCtx.el("semantic-banner").innerHTML.indexOf("丢弃草稿") >= 0,
  "stale draft prompts keep/discard");

if (exportDir) {
  fs.mkdirSync(exportDir, { recursive: true });
  api.exportFiles().forEach(function (file) {
    fs.writeFileSync(path.join(exportDir, file.name), file.content, "utf8");
  });
}
console.log("SEMANTIC SMOKE OK");
