# report.html 聚焦模式实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 `report.html` 的两张力导向图支持搜索定位、节点居中、上下游聚焦（ego 子图）、返回与全图/聚焦切换，并让血缘图默认表级展示。

**Architecture:** 仅改 `src/rockdata/report.py` 内联模板的 HTML/CSS/JS，嵌入数据不变。视图组件统一维护 overview/focus 两种模式、camera 平移缩放、focus 历史栈；聚焦模式用有向边 BFS 生成子图并做确定性分层布局（上游左、下游右、中心居中），不跑物理模拟。

**Tech Stack:** Python 3.13 + pytest（测试）；原生 Canvas 2D + 原生 JS（无外部依赖）。

**Spec:** `docs/superpowers/specs/2026-12-29-report-focus-graph-design.md`

## Global Constraints

- 保持单文件离线 HTML：无 `src="http` / `href="http`，无外部库。
- 不改 `rockdata.db` 结构与 `window.ROCKDATA` JSON 负载（`</` 转义保持不变）。
- 两个图共用同一视图代码，不引入框架。
- 现有测试（`tests/test_report.py`、`tests/test_build_diagnostics.py`、`tests/test_e2e.py`、`tests/test_identifier_normalization.py`）必须继续通过。
- 搜索覆盖全部节点，不受全图 1200 截断影响；聚焦子图上限 300 个非中心节点，超出时在 note 中提示截断。
- 血缘图全图/表聚焦默认只渲染表与去重后的 `table_lineage`；"显示字段"开启后才加入字段节点、member 边与 `column_lineage`。

## Review Focus

- 搜索一个度数很低、未进入全图 1200 截断的节点：仍应能聚焦并居中显示上下游。
- 血缘图一次处理 5 万节点（4579 表 + 45729 字段）：打开页面不因构建字段图而卡死；字段图按需懒加载。
- 任务依赖图/血缘图存在环（如 a→b→a）：聚焦 BFS 不得死循环，中心节点不得被重复加入上下游。
- 聚焦图中某节点同时是上游和下游（环或菱形）：只出现一次，布局和计数不重复。
- 聚焦后拖动/缩放画布、点击邻居切换中心、再返回：camera 与历史栈状态正确，不把拖拽误判成点击。

---

## 文件结构

- Modify: `src/rockdata/report.py`（`_TEMPLATE` 的 CSS、toolbar HTML、`<script>`）。
- Test: `tests/test_report.py`（新增聚焦/控件断言与 `node --check` 语法校验）。

---

### Task 1: 工具栏控件、搜索候选与详情"设为中心"入口

**Files:**
- Modify: `src/rockdata/report.py`（`_TEMPLATE` 中 `<div id="toolbar">` 与 CSS、JS 入口）
- Test: `tests/test_report.py`

**Interfaces:**
- 新增 DOM id：`search-results`（候选下拉）、`btn-overview`（全图按钮）、`btn-back`（返回按钮）、`focus-depth`（select 1/2/3）、`show-fields`（checkbox）、`mode-label`（当前模式文本）。
- 新增 JS 函数：`buildSearchIndex(kind)` 返回 `[{id,label,kind,text}]`；`renderSearchResults(kind, query)` 渲染 `#search-results` 候选项（最多 30 条）。
- 详情面板新增按钮 `<button class="focus-btn">设为中心</button>`，点击后调用当前 view 的 `focusOn(state.selected.id)`（Task 3 提供，先在 Task 1 中通过 `views[active].focusOn` 调用，Task 1 可先定义占位方法或直接实现 no-op 后再在 Task 3 替换；测试只校验 DOM 存在与 JS 语法）。

- [ ] **Step 1: Write failing test**

在 `tests/test_report.py` 追加：

```python
import shutil
import subprocess

import pytest


def _inline_script(html: str) -> str:
    start = html.index("<script>")
    return html[start + len("<script>"):html.index("</script>", start)]


def test_report_focus_controls_and_js_syntax(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    for needle in [
        'id="search-results"',
        'id="btn-overview"',
        'id="btn-back"',
        'id="focus-depth"',
        'id="show-fields"',
        'id="mode-label"',
        "设为中心",
    ]:
        assert needle in html
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available for JS syntax check")
    script = tmp_path / "report-inline.js"
    script.write_text(_inline_script(html), encoding="utf-8")
    proc = subprocess.run([node, "--check", str(script)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_report.py::test_report_focus_controls_and_js_syntax -v`
Expected: FAIL（缺少 `id="search-results"` 等控件）。

- [ ] **Step 3: Implement toolbar DOM/CSS + search index + dropdown + detail button**

在 `_TEMPLATE` 中：
- `#toolbar` 内加入：`#search-results` 容器（绝对定位下拉，默认隐藏）、`#btn-overview`、`#btn-back`、`#mode-label`、`<select id="focus-depth"><option value="1">1 跳</option><option value="2">2 跳</option><option value="3">3 跳</option></select>`、`<label><input type="checkbox" id="show-fields"> 显示字段</label>`。
- JS 中 `buildSearchIndex(kind)` 按当前 tab 构建：task 取 `DATA.tasks`（text = task_id + name + project + path）；lineage 取 `DATA.tables` 与 `DATA.columns`（字段 id 为 `table_id#column_name`，text = 表 id + 字段名 + 描述），全部小写。
- 搜索输入时按子串匹配过滤并渲染候选（label + kind + id），点击候选项调用 `views[active].focusOn(id)` 并清空下拉；按 Enter 聚焦第一条。
- `select(node)` 生成的详情 HTML 顶部加按钮 `<button class="focus-btn">设为中心</button>`；在 `#detail` 上事件委托点击 `.focus-btn` 时调用 `views[active].focusOn(state.selected.id)`。

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_report.py -v`
Expected: PASS（含新测试与原有测试）。

---

### Task 2: camera 平移缩放、全图模式、血缘表级默认与"显示字段"切换

**Files:**
- Modify: `src/rockdata/report.py`（`_TEMPLATE` 的 `buildLineageGraph`、`makeView`、绘制与事件）
- Test: `tests/test_report.py`

**Interfaces:**
- `buildLineageGraph(showFields: boolean)`：`showFields=false` 只含表节点与按 `(from_table_id, to_table_id)` 去重的 `table_lineage` 边；`true` 时与原逻辑一致（表 + 字段 + member/table_lineage/column_lineage）。
- view 新增字段/方法：
  - `camera = {x, y, k}`，世界→屏幕：`sx = (wx - camera.x) * k + view.w / 2`，`sy = (wy - camera.y) * k + view.h / 2`。
  - `showOverview()`：构建当前全图（task 用 `buildTaskGraph()`；lineage 用 `buildLineageGraph(showFields)`），`capGraph` 后恢复物理模拟（`alpha = 1`），camera 复位 `{x:0, y:0, k:1}`。
  - `setShowFields(flag)`：lineage 切换字段显示后刷新全图或聚焦（Task 3）。
  - `focusOn(id)` 占位（Task 3 实现）。
- 事件：滚轮缩放（0.2–4，以光标处世界坐标不动），拖空白平移；拖节点用世界坐标换算。

- [ ] **Step 1: Write failing test**

在 `tests/test_report.py` 追加断言到新测试或独立测试：

```python
def test_report_js_uses_camera_and_table_level_lineage(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    assert "camera" in html
    assert "buildLineageGraph" in html
    assert "wheel" in html
    assert "showFields" in html
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_report.py::test_report_js_uses_camera_and_table_level_lineage -v`
Expected: FAIL（缺少 camera/"wheel"）。

- [ ] **Step 3: Implement camera/pan/zoom, table-level lineage, showFields toggle**

- `makeView` 中所有绘制经 camera 变换（`ctx.save/translate/scale/restore`），hit test 用屏幕→世界反变换。
- 滚轮 `wheel` 监听（`preventDefault`）以光标为中心缩放；`mousedown` 未命中节点时进入平移拖拽，`mousemove` 修改 `camera.x/y`；节点点击判定阈值按屏幕距离（`dragMoved` 逻辑保留）。
- `buildLineageGraph(showFields)` 默认表级并用 `Set` 去重 `(from,to)` 的 `table_lineage` 边；`showFields=true` 走原完整逻辑。
- `#show-fields` 仅 lineage tab 显示；change 时调用当前 view 的 `setShowFields`。
- `#btn-overview` 点击调用当前 view 的 `showOverview()`，并更新 `#mode-label` 为 `全图`。

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_report.py -v`
Expected: PASS。

---

### Task 3: 聚焦（ego）模式、确定性分层布局、深度/返回/邻居切换

**Files:**
- Modify: `src/rockdata/report.py`（`_TEMPLATE` 的 JS 视图与工具栏逻辑）
- Test: `tests/test_report.py`

**Interfaces:**
- 常量：`FOCUS_MAX = 300`、`HOP_X = 180`、`Y_GAP = 44`。
- view 新增：
  - `focusOn(nodeId, opts)`：`opts.skipHistory` 为真时不压栈；从全量图（不受 cap 影响；字段节点用完整字段图懒加载）按有向边 BFS 取 depth 跳内上游/下游（`focusDepth` 取值 1/2/3），`FOCUS_MAX` 截断；中心布局在 `(0,0)`，上游第 d 跳在 `x=-d*HOP_X`，下游在 `x=+d*HOP_X`，列内按 y 均匀分布；camera 设为 `{x:0, y:0, k:fit}` 使中心在窗口中心且尽量容纳子图；记录 `focus = {centerId, center, nodes, edges, upCount, downCount, truncated}`；不跑物理模拟。
  - `goBack()`：弹出历史栈恢复上一个 `{mode, focusId, depth}`（栈空则禁用按钮）。
  - `setDepth(depth)`：在聚焦模式下重建当前中心的子图。
  - 点击聚焦图中非中心节点：`select(node)` 后 `focusOn(node.id)`；点击中心节点只显示详情。
- 历史栈记录 `{mode, focusId, depth}`；`focusOn`/`showOverview` 变更前压栈。
- `#btn-back` 调用 `goBack()`；`#focus-depth` change 调用 `setDepth`；`#mode-label` 显示 `聚焦：<label>`，聚焦 note 文本包含上游/下游数量、深度、截断提示与操作提示。
- 绘制：聚焦边画箭头（非 member 边，指向 target 端并预留节点半径），中心节点加粗描边；聚焦下所有节点显示标签（超过 24 字符截断加 `…`）。

- [ ] **Step 1: Write failing test**

追加：

```python
def test_report_focus_mode_js_present(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    for needle in ["focusOn", "goBack", "FOCUS_MAX", "HOP_X", "skipHistory", "focusDepth"]:
        assert needle in html
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_report.py::test_report_focus_mode_js_present -v`
Expected: FAIL（缺少 `focusOn` 等）。

- [ ] **Step 3: Implement focus mode**

按上面 Interfaces 实现 `focusOn`/`goBack`/`setDepth`/BFS/布局/箭头/标签/工具栏绑定；字段节点聚焦时使用完整字段图（懒构建缓存）；`setShowFields` 在聚焦时对表级/字段级按规则刷新；切换 tab 时同步控件可见性与 `#mode-label`。

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_report.py -v`
Expected: PASS；`node --check` 通过。

---

### Task 4: 全量测试与真实数据产物验证

**Files:**
- Verify: `tests/` 全量、`/Users/li.pc/workload/dataworks-dataagent/rockdata-out`

- [ ] **Step 1: Run full test suite**

Run: `uv run pytest -q`
Expected: 全部通过。

- [ ] **Step 2: Regenerate real report**

Run: `uv run python -c "from pathlib import Path; from rockdata.report import write_reports; print(write_reports(Path('/Users/li.pc/workload/dataworks-dataagent/rockdata-out')))"`
Expected: 打印 `report.html`、`report.md` 路径；再用 Task 1 的 `_inline_script` 思路 `node --check` 校验内联脚本无语法错误。

- [ ] **Step 3: Manual checklist（交付时说明）**

确认：搜索低度数节点可聚焦居中并显示上下游；切 1/2/3 跳；点击邻居切换中心与返回；血缘默认表级、打开"显示字段"可见字段；滚轮缩放/拖背景平移。
