METRICS_JS = r'''
  // ================= metric knowledge base tab =================
  var METRICS_META = (DATA && DATA.metrics_meta) || {};
  var METRICS_ORIGINAL = (DATA && DATA.metrics) || [];
  var METRICS_ALL_FIELDS = METRICS_META.all_fields || [];
  var METRICS_EDITABLE = METRICS_META.editable_fields || [];
  var METRICS_LABELS = METRICS_META.field_labels || {};
  var METRICS_LIST_FIELDS = ["source_dbs", "source_tables", "source_fields"];
  var METRICS_DRAFT_KEY = "rockdata-metrics-draft:" +
    String((window.location && window.location.pathname) || "report.html");
  var METRICS_RESOLUTION_MAP = {};
  var METRICS_BASELINE_MAP = {};
  var METRICS_BASELINE_ORDER = [];
  var METRICS_STATE = {
    records: [],
    deleted: [],
    selected: null,
    mode: "detail",
    newRecord: null,
    query: "",
    filterL1: "",
    filterType: "",
    filterStatus: "",
    page: 1,
    pageSize: 50,
    message: "",
    previewOpen: false
  };
  var METRICS_INITIALIZED = false;

  function mClone(value) {
    return value === undefined || value === null ? value : JSON.parse(JSON.stringify(value));
  }
  function mSplit(value) {
    var text = String(value === null || value === undefined ? "" : value);
    var parts = text.split(/[\r\n,，;；]+/);
    var seen = {};
    var out = [];
    parts.forEach(function (part) {
      var cleaned = part.replace(/\u00a0/g, " ").trim();
      if (!cleaned) { return; }
      var lower = cleaned.toLowerCase();
      if (seen[lower]) { return; }
      seen[lower] = true;
      out.push(cleaned);
    });
    return out;
  }
  function mNormList(value) {
    if (Array.isArray(value)) { return mSplit(value.join("\n")); }
    return mSplit(value);
  }
  function mEmptyRecord() {
    var rec = {};
    METRICS_ALL_FIELDS.forEach(function (f) {
      rec[f] = METRICS_LIST_FIELDS.indexOf(f) >= 0 ? [] : "";
    });
    rec.metric_code = "";
    return rec;
  }
  function mCanonical(rec) {
    var out = {};
    METRICS_ALL_FIELDS.forEach(function (f) {
      if (METRICS_LIST_FIELDS.indexOf(f) >= 0) {
        out[f] = Array.isArray(rec[f]) ? rec[f].slice() : mSplit(rec[f]);
      } else {
        out[f] = rec[f] === null || rec[f] === undefined ? "" : String(rec[f]);
      }
    });
    return out;
  }
  function mApplyPatch(target, patch) {
    Object.keys(patch || {}).forEach(function (field) {
      if (METRICS_ALL_FIELDS.indexOf(field) < 0 || field === "metric_code") { return; }
      if (METRICS_LIST_FIELDS.indexOf(field) >= 0) {
        target[field] = mNormList(patch[field]);
      } else {
        target[field] = patch[field] === null || patch[field] === undefined ? "" : String(patch[field]);
      }
    });
  }
  function mEqualList(a, b) {
    var left = mNormList(a);
    var right = mNormList(b);
    if (left.length !== right.length) { return false; }
    for (var i = 0; i < left.length; i++) {
      if (left[i] !== right[i]) { return false; }
    }
    return true;
  }
  function mSameValue(field, a, b) {
    if (METRICS_LIST_FIELDS.indexOf(field) >= 0) { return mEqualList(a, b); }
    return String(a === null || a === undefined ? "" : a) ===
      String(b === null || b === undefined ? "" : b);
  }
  function mResolutionFor(rec, table, field) {
    var key = rec.metric_code + "|" + String(table || "").toLowerCase() +
      "|" + String(field || "").toLowerCase();
    if (METRICS_RESOLUTION_MAP[key]) { return mClone(METRICS_RESOLUTION_MAP[key]); }
    return { status: "unresolved", candidates: [], field_exists: false };
  }
  function mAttachRows(rec) {
    var tables = (rec.source_tables && rec.source_tables.length) ? rec.source_tables : [""];
    var fields = (rec.source_fields && rec.source_fields.length) ? rec.source_fields : [""];
    var rows = [];
    tables.forEach(function (table) {
      fields.forEach(function (field) {
        rows.push({
          source_table: table,
          source_field: field,
          resolution: mResolutionFor(rec, table, field)
        });
      });
    });
    rec.rows = rows;
    rec.source_tables = tables.slice();
    rec.source_fields = fields.slice();
    return rec;
  }
  function mCollectStaticData() {
    METRICS_ORIGINAL.forEach(function (rec) {
      (rec.rows || []).forEach(function (row) {
        var key = rec.metric_code + "|" + String(row.source_table || "").toLowerCase() +
          "|" + String(row.source_field || "").toLowerCase();
        METRICS_RESOLUTION_MAP[key] = row.resolution;
      });
      if (rec.origin === "csv" && rec.baseline) {
        if (!METRICS_BASELINE_MAP[rec.metric_code]) {
          METRICS_BASELINE_MAP[rec.metric_code] = mClone(rec.baseline);
          METRICS_BASELINE_ORDER.push(rec.metric_code);
        }
      }
    });
  }
  function mLoadDraft() {
    try {
      var raw = window.localStorage && window.localStorage.getItem(METRICS_DRAFT_KEY);
      if (!raw) { return null; }
      var draft = JSON.parse(raw);
      if (!draft || draft.overlay_hash !== (METRICS_META.overlay_hash || "")) {
        return null;
      }
      return draft;
    } catch (err) { return null; }
  }
  function mSaveDraft() {
    try {
      if (!window.localStorage) { return; }
      var overlay = mBuildOverlay();
      overlay.overlay_hash = METRICS_META.overlay_hash || "";
      window.localStorage.setItem(METRICS_DRAFT_KEY, JSON.stringify(overlay));
    } catch (err) { /* localStorage unavailable or full */ }
  }
  function mInitState() {
    mCollectStaticData();
    var draft = mLoadDraft();
    if (!draft) {
      METRICS_STATE.records = METRICS_ORIGINAL.map(function (rec) {
        var copy = mClone(rec);
        if (!copy.origin) { copy.origin = "csv"; }
        if (!copy.baseline && copy.origin === "csv") { copy.baseline = null; }
        return mAttachRows(copy);
      });
      METRICS_STATE.deleted = (METRICS_META.deleted || []).slice();
      return;
    }
    var deletedSet = {};
    (draft.deleted || []).forEach(function (code) { deletedSet[code] = true; });
    var records = [];
    METRICS_BASELINE_ORDER.forEach(function (code) {
      if (deletedSet[code]) { return; }
      var base = mClone(METRICS_BASELINE_MAP[code]);
      base.metric_code = code;
      if (draft.overrides && draft.overrides[code]) {
        mApplyPatch(base, draft.overrides[code]);
      }
      base.origin = "csv";
      base.baseline = mClone(METRICS_BASELINE_MAP[code]);
      records.push(mAttachRows(base));
    });
    Object.keys(draft.added || {}).forEach(function (code) {
      if (deletedSet[code]) { return; }
      if (METRICS_BASELINE_MAP[code]) { return; }
      var rec = mEmptyRecord();
      mApplyPatch(rec, draft.added[code]);
      rec.metric_code = code;
      rec.origin = "overlay_added";
      rec.baseline = null;
      records.push(mAttachRows(rec));
    });
    METRICS_STATE.records = records;
    METRICS_STATE.deleted = (draft.deleted || []).slice();
  }
  function mFindRecord(code) {
    for (var i = 0; i < METRICS_STATE.records.length; i++) {
      if (METRICS_STATE.records[i].metric_code === code) { return METRICS_STATE.records[i]; }
    }
    return null;
  }
  function mFlattenRows() {
    var rows = [];
    METRICS_STATE.records.forEach(function (rec) {
      (rec.rows || []).forEach(function (row) {
        rows.push({
          record: rec,
          metric_code: rec.metric_code,
          name: rec.name || "",
          l1: rec.l1 || "",
          l2: rec.l2 || "",
          metric_type: rec.metric_type || "",
          source_table: row.source_table || "",
          source_field: row.source_field || "",
          resolution: row.resolution || { status: "unresolved", candidates: [] }
        });
      });
    });
    rows.sort(function (a, b) {
      if (a.metric_code !== b.metric_code) { return a.metric_code < b.metric_code ? -1 : 1; }
      if (a.source_table !== b.source_table) { return a.source_table < b.source_table ? -1 : 1; }
      if (a.source_field !== b.source_field) { return a.source_field < b.source_field ? -1 : 1; }
      return 0;
    });
    return rows;
  }
  function mFilteredRows() {
    var query = METRICS_STATE.query.trim().toLowerCase();
    return mFlattenRows().filter(function (row) {
      if (METRICS_STATE.filterL1 && row.l1 !== METRICS_STATE.filterL1) { return false; }
      if (METRICS_STATE.filterType && row.metric_type !== METRICS_STATE.filterType) { return false; }
      var status = row.resolution.status || "unresolved";
      if (METRICS_STATE.filterStatus && status !== METRICS_STATE.filterStatus) { return false; }
      if (!query) { return true; }
      var rec = row.record;
      var haystack = [
        row.metric_code, row.name, row.l1, row.l2, row.metric_type,
        row.source_table, row.source_field, status,
        rec.suggested_name, rec.definition, rec.calculation, rec.fetch_logic,
        rec.base_metric
      ].join("\n").toLowerCase();
      return haystack.indexOf(query) >= 0;
    });
  }
  function mBuildOverlay() {
    var added = {};
    var overrides = {};
    var present = {};
    METRICS_STATE.records.forEach(function (rec) {
      var code = rec.metric_code;
      present[code] = true;
      var canon = mCanonical(rec);
      if (rec.origin === "overlay_added" || !rec.baseline) {
        added[code] = canon;
        return;
      }
      var diff = {};
      METRICS_ALL_FIELDS.forEach(function (field) {
        if (field === "metric_code") { return; }
        if (!mSameValue(field, canon[field], rec.baseline[field])) {
          diff[field] = canon[field];
        }
      });
      if (Object.keys(diff).length) { overrides[code] = diff; }
    });
    var deleted = [];
    METRICS_STATE.deleted.forEach(function (code) {
      if (!present[code]) { deleted.push(code); }
    });
    deleted.sort();
    return { added: added, overrides: overrides, deleted: deleted };
  }
  function mOverlayYaml() {
    return JSON.stringify(mBuildOverlay(), null, 2) + "\n";
  }
  function mDownloadYaml() {
    var text = mOverlayYaml();
    var blob = new Blob([text], { type: "text/yaml" });
    var url = URL.createObjectURL(blob);
    var anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = "metrics.yaml";
    document.body.appendChild(anchor);
    anchor.click();
    document.body.removeChild(anchor);
    if (URL.revokeObjectURL) { URL.revokeObjectURL(url); }
    METRICS_STATE.message = "已下载 metrics.yaml，请放到 out_dir/mdl/overlay/metrics.yaml 后运行 rockdata metric import";
    mRenderChrome();
  }
  function mCopyYaml() {
    var text = mOverlayYaml();
    if (navigator && navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () {
        METRICS_STATE.message = "已复制 metrics.yaml 内容";
        mRenderChrome();
      }, function () {
        METRICS_STATE.message = "复制失败，请使用预览文本框手动复制";
        mRenderChrome();
      });
    } else {
      METRICS_STATE.message = "剪贴板不可用，请使用预览文本框手动复制";
      mRenderChrome();
    }
  }
  function mStatusLabel(status) {
    if (status === "resolved") { return "已解析"; }
    if (status === "ambiguous") { return "歧义"; }
    return "未解析";
  }
  function mDetailValue(rec, field) {
    if (METRICS_LIST_FIELDS.indexOf(field) >= 0) {
      return (rec[field] || []).join("\n");
    }
    return rec[field] || "";
  }
  function mFieldInput(rec, field, editable) {
    var label = METRICS_LABELS[field] || field;
    var value = mDetailValue(rec, field);
    var isList = METRICS_LIST_FIELDS.indexOf(field) >= 0;
    var attr = editable ? " data-edit-field='" + esc(field) + "'" : " readonly";
    var control;
    if (isList || field === "definition" || field === "calculation" || field === "fetch_logic") {
      control = "<textarea" + attr + ">" + esc(value) + "</textarea>";
    } else {
      control = "<input type='text' value='" + esc(value) + "'" + attr + ">";
    }
    return "<label>" + esc(label) + control + "</label>";
  }
  function mRenderRowsHtml() {
    var rows = mFilteredRows();
    var total = rows.length;
    var pages = Math.max(1, Math.ceil(total / METRICS_STATE.pageSize));
    if (METRICS_STATE.page > pages) { METRICS_STATE.page = pages; }
    if (METRICS_STATE.page < 1) { METRICS_STATE.page = 1; }
    var start = (METRICS_STATE.page - 1) * METRICS_STATE.pageSize;
    var pageRows = rows.slice(start, start + METRICS_STATE.pageSize);
    var html = "<table id='metrics-table'><thead><tr>" +
      "<th>指标编码</th><th>指标名称</th><th>来源表</th><th>来源字段</th>" +
      "<th>映射状态</th><th>L1</th><th>L2</th></tr></thead><tbody>";
    if (!METRICS_STATE.records.length) {
      html += "<tr><td colspan='7'>暂无指标数据，请运行 <code>rockdata metric import</code></td></tr>";
    } else if (!pageRows.length) {
      html += "<tr><td colspan='7'>无匹配指标</td></tr>";
    } else {
      pageRows.forEach(function (row) {
        var status = row.resolution.status || "unresolved";
        var selected = row.metric_code === METRICS_STATE.selected ? " selected" : "";
        html += "<tr class='metric-row" + selected + "' data-code='" + esc(row.metric_code) + "'>" +
          "<td>" + esc(row.metric_code) + "</td>" +
          "<td>" + esc(row.name) + "</td>" +
          "<td>" + esc(row.source_table) + "</td>" +
          "<td>" + esc(row.source_field) + "</td>" +
          "<td class='metrics-status-" + esc(status) + "'>" + esc(mStatusLabel(status)) + "</td>" +
          "<td>" + esc(row.l1) + "</td>" +
          "<td>" + esc(row.l2) + "</td></tr>";
      });
    }
    html += "</tbody></table>";
    var tableWrap = document.getElementById("metrics-table-wrap");
    if (tableWrap) { tableWrap.innerHTML = html; }
    var pager = document.getElementById("metrics-pager");
    if (pager) {
      pager.innerHTML = "<button type='button' data-action='prev-page'" +
        (METRICS_STATE.page <= 1 ? " disabled" : "") + ">上一页</button>" +
        "<span>第 " + METRICS_STATE.page + " / " + pages + " 页，共 " + total + " 行</span>" +
        "<button type='button' data-action='next-page'" +
        (METRICS_STATE.page >= pages ? " disabled" : "") + ">下一页</button>";
    }
    return rows;
  }
  function mRenderDetailHtml() {
    if (METRICS_STATE.mode === "new") {
      var rec = METRICS_STATE.newRecord || mEmptyRecord();
      var html = "<h3>新增指标</h3><p class='kind'>编码与名称必填；其余字段可留空</p><div class='metric-form'>";
      METRICS_ALL_FIELDS.forEach(function (field) {
        html += mNewFieldInput(rec, field);
      });
      html += "</div><div class='sem-form-actions'>" +
        "<button class='sem-btn sem-btn-primary' type='button' data-detail-action='save-new'>保存指标</button>" +
        "<button class='sem-btn' type='button' data-detail-action='cancel-new'>取消</button></div>";
      return html;
    }
    var selected = mFindRecord(METRICS_STATE.selected);
    if (!selected) {
      return "<h3>指标详情</h3><p class='kind'>点击左侧表格中的指标行查看详情与编辑。</p>";
    }
    var out = "<h3>" + esc(selected.metric_code) + " " + esc(selected.name) + "</h3>" +
      "<p class='kind'>" + esc(selected.l1) + " / " + esc(selected.l2) +
      " · " + esc(selected.metric_type) + " · " +
      (selected.origin === "overlay_added" ? "overlay 新增" : "CSV") + "</p>";
    out += "<div class='metric-form'>";
    METRICS_EDITABLE.forEach(function (field) {
      out += mFieldInput(selected, field, true);
    });
    out += "</div>";
    out += "<div class='sem-section'><h4>只读信息</h4>";
    ["metric_code", "l1", "l2", "level", "suggested_name", "base_metric",
     "update_frequency", "five_dim", "source_dbs"].forEach(function (field) {
      out += "<div class='metric-readonly'><b>" + esc(METRICS_LABELS[field] || field) +
        "：</b>" + esc(mDetailValue(selected, field)) + "</div>";
    });
    out += "</div>";
    out += "<div class='sem-section'><h4>来源表/字段映射 (" + (selected.rows || []).length + ")</h4>";
    (selected.rows || []).forEach(function (row) {
      var res = row.resolution || {};
      var status = res.status || "unresolved";
      var cands = (res.candidates || []).map(function (cand) {
        return esc(cand.table_id) + " / " + esc(cand.model_name) +
          (cand.model_exists ? "" : " (无模型)") +
          (cand.field_exists ? "" : " (字段不存在)");
      }).join("；");
      out += "<div class='metric-row-detail'><b>" + esc(row.source_table) + "." +
        esc(row.source_field) + "</b> · <span class='metrics-status-" + esc(status) + "'>" +
        esc(mStatusLabel(status)) + "</span>" +
        (cands ? "<br>候选：" + cands : "") + "</div>";
    });
    out += "</div>";
    out += "<div class='sem-form-actions'>" +
      "<button class='sem-btn sem-btn-primary' type='button' data-detail-action='export'>导出 metrics.yaml</button>" +
      "<button class='sem-btn' type='button' data-detail-action='copy'>复制 YAML</button>" +
      "<button class='sem-btn metric-delete-btn' type='button' data-detail-action='delete'>删除指标</button>" +
      "</div>";
    return out;
  }
  function mNewFieldInput(rec, field) {
    var label = METRICS_LABELS[field] || field;
    var isList = METRICS_LIST_FIELDS.indexOf(field) >= 0;
    var value = mDetailValue(rec, field);
    var control;
    if (isList || field === "definition" || field === "calculation" || field === "fetch_logic") {
      control = "<textarea data-new-field='" + esc(field) + "'>" + esc(value) + "</textarea>";
    } else {
      control = "<input type='text' value='" + esc(value) + "' data-new-field='" + esc(field) + "'>";
    }
    return "<label>" + esc(label) + control + "</label>";
  }
  function mRenderDetail() {
    var detailBody = document.getElementById("detail-body");
    if (detailBody) { detailBody.innerHTML = mRenderDetailHtml(); }
  }
  function mRenderChrome() {
    var status = document.getElementById("metrics-status");
    if (status) { status.textContent = METRICS_STATE.message || ""; }
    var preview = document.getElementById("metrics-yaml-preview");
    if (preview) {
      preview.classList.toggle("open", !!METRICS_STATE.previewOpen);
      if (METRICS_STATE.previewOpen) { preview.value = mOverlayYaml(); }
    }
    var l1Select = document.getElementById("metrics-filter-l1");
    var typeSelect = document.getElementById("metrics-filter-type");
    if (l1Select && l1Select.options && l1Select.options.length <= 1) {
      var l1Values = {};
      var typeValues = {};
      METRICS_STATE.records.forEach(function (rec) {
        if (rec.l1) { l1Values[rec.l1] = true; }
        if (rec.metric_type) { typeValues[rec.metric_type] = true; }
      });
      Object.keys(l1Values).sort().forEach(function (value) {
        var opt = document.createElement("option");
        opt.value = value; opt.textContent = value;
        l1Select.appendChild(opt);
      });
      Object.keys(typeValues).sort().forEach(function (value) {
        var opt = document.createElement("option");
        opt.value = value; opt.textContent = value;
        typeSelect.appendChild(opt);
      });
    }
  }
  function mRenderAll() {
    mRenderChrome();
    mRenderRowsHtml();
    mRenderDetail();
  }
  function mRefreshRow() {
    mRenderRowsHtml();
    mRenderChrome();
  }
  function mUpdateRecordFromInput(rec, field, rawValue) {
    if (METRICS_LIST_FIELDS.indexOf(field) >= 0) {
      rec[field] = mSplit(rawValue);
    } else {
      rec[field] = rawValue;
    }
    mAttachRows(rec);
    mSaveDraft();
    mRefreshRow();
  }
  function mSelectMetric(code) {
    METRICS_STATE.selected = code;
    METRICS_STATE.mode = "detail";
    mRenderAll();
  }
  function mDeleteSelected() {
    var rec = mFindRecord(METRICS_STATE.selected);
    if (!rec) { return; }
    var code = rec.metric_code;
    METRICS_STATE.records = METRICS_STATE.records.filter(function (item) {
      return item.metric_code !== code;
    });
    if (METRICS_BASELINE_MAP[code]) {
      if (METRICS_STATE.deleted.indexOf(code) < 0) { METRICS_STATE.deleted.push(code); }
    } else {
      METRICS_STATE.deleted = METRICS_STATE.deleted.filter(function (item) { return item !== code; });
    }
    METRICS_STATE.selected = null;
    METRICS_STATE.mode = "detail";
    METRICS_STATE.message = "已删除指标 " + code + "（草稿，导出后运行 metric import 生效）";
    mSaveDraft();
    mRenderAll();
  }
  function mStartNew() {
    METRICS_STATE.mode = "new";
    METRICS_STATE.newRecord = mEmptyRecord();
    mRenderDetail();
  }
  function mSaveNew() {
    var rec = METRICS_STATE.newRecord;
    if (!rec) { return; }
    rec.metric_code = String(rec.metric_code || "").trim();
    rec.name = String(rec.name || "").trim();
    if (!rec.metric_code || !rec.name) {
      METRICS_STATE.message = "新增指标失败：指标编码和指标名称必填";
      mRenderChrome();
      return;
    }
    if (mFindRecord(rec.metric_code) || METRICS_BASELINE_MAP[rec.metric_code]) {
      METRICS_STATE.message = "新增指标失败：指标编码已存在 " + rec.metric_code;
      mRenderChrome();
      return;
    }
    var canon = mCanonical(rec);
    var record = mEmptyRecord();
    mApplyPatch(record, canon);
    record.metric_code = rec.metric_code;
    record.origin = "overlay_added";
    record.baseline = null;
    mAttachRows(record);
    METRICS_STATE.records.push(record);
    METRICS_STATE.deleted = METRICS_STATE.deleted.filter(function (c) { return c !== record.metric_code; });
    METRICS_STATE.selected = record.metric_code;
    METRICS_STATE.mode = "detail";
    METRICS_STATE.newRecord = null;
    METRICS_STATE.message = "已新增指标 " + record.metric_code + "（草稿）";
    mSaveDraft();
    mRenderAll();
  }
  function mResetDraft() {
    try {
      if (window.localStorage) { window.localStorage.removeItem(METRICS_DRAFT_KEY); }
    } catch (err) { /* ignore */ }
    METRICS_STATE.selected = null;
    METRICS_STATE.mode = "detail";
    METRICS_STATE.message = "已放弃草稿，恢复为当前 overlay 生效状态";
    mInitState();
    mRenderAll();
  }
  function mHandleViewClick(evt) {
    var target = evt && evt.target;
    if (!target || !target.closest) { return; }
    var actionBtn = target.closest("[data-action]");
    if (actionBtn) {
      var action = actionBtn.getAttribute("data-action");
      if (action === "prev-page") { METRICS_STATE.page = Math.max(1, METRICS_STATE.page - 1); mRefreshRow(); return; }
      if (action === "next-page") { METRICS_STATE.page += 1; mRefreshRow(); return; }
      if (action === "new") { mStartNew(); return; }
      if (action === "export") { mDownloadYaml(); return; }
      if (action === "copy") { mCopyYaml(); return; }
      if (action === "preview") {
        METRICS_STATE.previewOpen = !METRICS_STATE.previewOpen;
        mRenderChrome();
        return;
      }
      if (action === "reset") { mResetDraft(); return; }
    }
    var rowEl = target.closest("tr.metric-row");
    if (rowEl && rowEl.getAttribute("data-code")) {
      mSelectMetric(rowEl.getAttribute("data-code"));
    }
  }
  function mHandleDetailClick(evt) {
    var target = evt && evt.target;
    if (!target || !target.closest) { return; }
    var btn = target.closest("[data-detail-action]");
    if (!btn) { return; }
    var action = btn.getAttribute("data-detail-action");
    if (action === "delete") { mDeleteSelected(); }
    else if (action === "export") { mDownloadYaml(); }
    else if (action === "copy") { mCopyYaml(); }
    else if (action === "save-new") { mSaveNew(); }
    else if (action === "cancel-new") {
      METRICS_STATE.mode = "detail";
      METRICS_STATE.newRecord = null;
      mRenderDetail();
    }
  }
  function mHandleDetailChange(evt) {
    var target = evt && evt.target;
    if (!target || !target.getAttribute) { return; }
    var editField = target.getAttribute("data-edit-field");
    if (editField) {
      var rec = mFindRecord(METRICS_STATE.selected);
      if (!rec) { return; }
      mUpdateRecordFromInput(rec, editField, target.value);
      return;
    }
    var newField = target.getAttribute("data-new-field");
    if (newField && METRICS_STATE.newRecord) {
      var value = target.value;
      if (METRICS_LIST_FIELDS.indexOf(newField) >= 0) {
        METRICS_STATE.newRecord[newField] = mSplit(value);
      } else {
        METRICS_STATE.newRecord[newField] = value;
      }
    }
  }
  function mOnTab(tab) {
    if (tab !== "metrics") { return; }
    if (!METRICS_INITIALIZED) {
      mInitState();
      METRICS_INITIALIZED = true;
    }
    mRenderAll();
  }
  function metricsOnTab(tab) { mOnTab(tab); }
  function mInitDom() {
    var view = document.getElementById("metrics-view");
    if (!view) { return; }
    view.innerHTML =
      "<div class='metrics-controls'>" +
      "<input id='metrics-search' type='text' placeholder='搜索指标编码/名称/表/字段...' autocomplete='off'>" +
      "<select id='metrics-filter-l1'><option value=''>全部 L1</option></select>" +
      "<select id='metrics-filter-type'><option value=''>全部类型</option></select>" +
      "<select id='metrics-filter-status'><option value=''>全部状态</option>" +
      "<option value='resolved'>已解析</option><option value='ambiguous'>歧义</option>" +
      "<option value='unresolved'>未解析</option></select>" +
      "<button type='button' data-action='new'>新增指标</button>" +
      "<button type='button' data-action='preview'>预览 YAML</button>" +
      "<button type='button' data-action='export'>导出 metrics.yaml</button>" +
      "<button type='button' data-action='copy'>复制 YAML</button>" +
      "<button type='button' data-action='reset'>放弃草稿</button>" +
      "<span id='metrics-status'></span></div>" +
      "<div id='metrics-table-wrap' class='metrics-table-wrap'></div>" +
      "<div id='metrics-pager' class='metrics-pager'></div>" +
      "<textarea id='metrics-yaml-preview' readonly></textarea>";
    view.addEventListener("click", mHandleViewClick);
    view.addEventListener("input", function (evt) {
      var target = evt && evt.target;
      if (!target || !target.id) { return; }
      if (target.id === "metrics-search") {
        METRICS_STATE.query = target.value || "";
        METRICS_STATE.page = 1;
        mRenderRowsHtml();
      }
    });
    view.addEventListener("change", function (evt) {
      var target = evt && evt.target;
      if (!target || !target.id) { return; }
      if (target.id === "metrics-filter-l1") {
        METRICS_STATE.filterL1 = target.value || "";
      } else if (target.id === "metrics-filter-type") {
        METRICS_STATE.filterType = target.value || "";
      } else if (target.id === "metrics-filter-status") {
        METRICS_STATE.filterStatus = target.value || "";
      } else { return; }
      METRICS_STATE.page = 1;
      mRenderRowsHtml();
    });
    var detail = document.getElementById("detail");
    if (detail) {
      detail.addEventListener("click", mHandleDetailClick);
      detail.addEventListener("input", mHandleDetailChange);
      detail.addEventListener("change", mHandleDetailChange);
    }
    mCollectStaticData();
  }
  mInitDom();
  window.__rockdataMetrics = {
    onTab: metricsOnTab,
    initState: function () {
      if (!METRICS_INITIALIZED) { mInitState(); METRICS_INITIALIZED = true; }
      return METRICS_STATE;
    },
    getState: function () { return METRICS_STATE; },
    flattenRows: mFlattenRows,
    filteredRows: mFilteredRows,
    buildOverlay: mBuildOverlay,
    overlayYaml: mOverlayYaml,
    select: mSelectMetric,
    setField: function (code, field, value) {
      var rec = mFindRecord(code);
      if (!rec) { throw new Error("metric not found: " + code); }
      mUpdateRecordFromInput(rec, field, value);
      return mFindRecord(code);
    },
    addMetric: function (record) {
      METRICS_STATE.mode = "new";
      METRICS_STATE.newRecord = mEmptyRecord();
      mApplyPatch(METRICS_STATE.newRecord, record || {});
      if (record && record.metric_code) {
        METRICS_STATE.newRecord.metric_code = record.metric_code;
      }
      mSaveNew();
      return METRICS_STATE.selected;
    },
    deleteMetric: function (code) {
      METRICS_STATE.selected = code;
      mDeleteSelected();
    },
    p2: function () {
      window.__rockdataMetrics.getState().mode = "new";
      mSaveNew();
    },
    saveNew: mSaveNew,
    setNewField: function (field, value) {
      if (!METRICS_STATE.newRecord) { METRICS_STATE.mode = "new"; METRICS_STATE.newRecord = mEmptyRecord(); }
      if (METRICS_LIST_FIELDS.indexOf(field) >= 0) {
        METRICS_STATE.newRecord[field] = mSplit(value);
      } else {
        METRICS_STATE.newRecord[field] = value;
      }
    },
    saveDraft: mSaveDraft,
    resetDraft: mResetDraft,
    exportYaml: mDownloadYaml,
    copyYaml: mCopyYaml,
    render: mRenderAll,
    split: mSplit,
    filter: function (opts) {
      opts = opts || {};
      METRICS_STATE.query = opts.query || "";
      METRICS_STATE.filterL1 = opts.l1 || "";
      METRICS_STATE.filterType = opts.type || "";
      METRICS_STATE.filterStatus = opts.status || "";
      METRICS_STATE.page = opts.page || 1;
      return mFilteredRows();
    }
  };
'''
