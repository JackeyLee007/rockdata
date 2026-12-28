# rockdata-v2 MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 构建本地离线 CLI + 单 Claude Skill 的 rockdata-v2：从 DataWorks 任务导出与文本表元数据解析出任务依赖图、表/字段血缘图与 Wren MDL 语义层，支持标准字段/冲突查询、血缘来源查询与任务↔表反查。

**Architecture:** 纯本地 Python 工具。Adapter 读取数据源 → sqlglot 解析任务 SQL → SQLite 单库承载任务图与血缘图（逻辑分表 + 视图 + FTS5）→ 生成 Wren MDL（generated/overlay/effective 三层）→ 报告/HTML/导出。构建命令不调 LLM；Agent 通过 Skill 把语义补全写入 overlay 后重建。

**Tech Stack:** Python 3.11+、uv、sqlglot（Spark/Hive）、sqlite3（FTS5 trigram）、PyYAML、click、pytest；Wren MDL schema_version 5 YAML 目录；自包含 vanilla JS + canvas 力导向 HTML。

**Spec:** `DESIGN.md`

## Global Constraints

- Python `>=3.11`，uv 管理；运行依赖 `sqlglot`、`PyYAML`、`click`；dev 依赖 `pytest`。
- 完全本地离线：`rockdata build` 不调用 LLM、不访问网络。
- 表标识统一小写四段式 `datasource.catalog.schema.table`；两段按 `schema.table`、三段按 `catalog.schema.table` 补齐默认值；1 段或 >4 段抛 `InvalidTableId`。
- 三存储逻辑分离：任务图（`tasks`/`task_slots`/`task_deps`）、血缘图（`tables`/`columns`/`table_lineage`/`column_lineage`/`conflicts`/`unparsed_sql`）、MDL 目录；不互相混边。
- 血缘边默认 `source='parsed'`、`verification='unverified'`；MVP 不实现实际血缘印证。
- 默认产物：`rockdata-out/rockdata.db`、`rockdata-out/mdl/{generated,overlay,effective}`、`rockdata-out/report.html`、`rockdata-out/report.md`；配置文件默认 `rockdata.config.yaml`；DataWorks 导出的 `作废流程` 默认跳过。
- MDL 遵循 Wren v5 目录布局（`wren_project.yml`、`models/<name>/metadata.yml`、`relationships.yml`、`cubes/<name>/metadata.yml`）；无元数据列的表不生成 model。
- HTML 自包含离线（无外链 script/css）。
- 语义来源标记只能是 `parsed` / `metadata` / `llm` / `human`。
- 所有 CLI 命令支持 `--json`，并接受 `--config PATH`（默认 `rockdata.config.yaml`）以配置的 `output_dir` / 默认值定位产物与补全表标识；`rockdata sql` 仅允许单条 `SELECT`/`WITH` 且只读连接。

## Review Focus

1. **SQL 占位符与 Spark 语法**：`${bizdate}`、`${self_define}`、`INSERT OVERWRITE TABLE ... PARTITION(...)` 必须不使解析崩溃，占位符表不进入图谱 — 测试在 Task 4。
2. **多语句 / 坏语句 SQL**：同一任务多条语句中部分解析失败时，其余语句继续产出且任务记入 `unparsed_sql`，不中断整个 build — 测试在 Task 4、Task 6。
3. **缩写与非法引用**：overlay 与 CLI 中的 `schema.table` / `schema.table.col` 需按配置默认值规范化；非法引用给清晰错误而非静默误解析 — 测试在 Task 1、Task 7、Task 11。
4. **环与自环**：任务依赖/血缘出现环或自引用时，build 不产生自依赖边，查询遍历用 visited 集终止 — 测试在 Task 6、Task 11。
5. **缺元数据的表**：无列元数据的表仍参与血缘查询，但不生成 Wren model；`mdl join` 对其给清晰错误；报告列出缺元数据表 — 测试在 Task 7、Task 12、Task 13。

---

### Task 1: 项目骨架、配置与表/字段标识

**Files:**
- Create: `.gitignore`, `pyproject.toml`, `rockdata.config.example.yaml`, `src/rockdata/__init__.py`, `tests/__init__.py`, `src/rockdata/config.py`, `src/rockdata/ids.py`, `tests/test_ids.py`, `tests/test_config.py`

**Interfaces:**
- Consumes: none
- Produces:
  - `config.py`: `@dataclass(frozen=True) ProjectDefaults(datasource: str="spark_catalog", catalog: str="spark_catalog", schema: str="default")`; `@dataclass(frozen=True) Config(name: str, defaults: ProjectDefaults, dataworks_dirs: list[Path], metadata_files: list[Path], skip_path_parts: list[str], output_dir: Path, sql_dialect: str="spark", wren_data_source: str="spark")`; `load_config(path: Path) -> Config`
  - `ids.py`: `class InvalidTableId(ValueError)`; `@dataclass(frozen=True) TableId(datasource: str, catalog: str, schema: str, table: str)` with `__str__` joining four parts; `normalize_table_id(raw: str, defaults: ProjectDefaults) -> TableId`; `table_id_from_str(raw: str) -> TableId`（仅接受四段）; `parse_field_ref(raw: str, defaults: ProjectDefaults) -> tuple[TableId, str]`; `field_key(table_id: TableId, column: str) -> str`（`f"{table_id}.{column}"`）; `is_intermediate_table(table_id: TableId) -> bool`; `model_name(table_id: TableId) -> str`

- [ ] **Step 1: 初始化 git 与 uv 项目**

```bash
git init
mkdir -p src/rockdata tests
touch src/rockdata/__init__.py tests/__init__.py
cat > pyproject.toml <<'EOF'
[project]
name = "rockdata"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = ["sqlglot>=25", "PyYAML>=6", "click>=8"]
[project.scripts]
rockdata = "rockdata.cli:main"
[dependency-groups]
dev = ["pytest>=8"]
[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
[tool.hatch.build.targets.wheel]
packages = ["src/rockdata"]
EOF
printf '.venv/\n__pycache__/\n*.pyc\n.pytest_cache/\nrockdata-out/\n' > .gitignore
uv sync
```

- [ ] **Step 2: 写失败测试**

`tests/test_ids.py`：
```python
import pytest
from rockdata.config import ProjectDefaults
from rockdata.ids import (InvalidTableId, is_intermediate_table, model_name,
    normalize_table_id, parse_field_ref, table_id_from_str)

D = ProjectDefaults(datasource="ds1", catalog="cat1", schema="default")

def test_normalize_two_three_four_parts():
    assert str(normalize_table_id("ODS.Orders", D)) == "ds1.cat1.ods.orders"
    assert str(normalize_table_id("cat2.ODS.Orders", D)) == "ds1.cat2.ods.orders"
    assert str(normalize_table_id("DS9.cat2.ods.orders", D)) == "ds9.cat2.ods.orders"

@pytest.mark.parametrize("raw", ["orders", "a.b.c.d.e", ""])
def test_invalid_table_id_raises(raw):
    with pytest.raises(InvalidTableId):
        normalize_table_id(raw, D)

def test_parse_field_ref_abbreviated_and_canonical():
    t, c = parse_field_ref("ods.orders.pay_amt", D)
    assert str(t) == "ds1.cat1.ods.orders" and c == "pay_amt"

def test_table_id_from_str_requires_four_parts():
    with pytest.raises(InvalidTableId):
        table_id_from_str("ods.orders")

def test_intermediate_detection():
    for raw in ["ds1.cat1.ods.tmp_orders", "ds1.cat1.ods.orders_tmp", "ds1.cat1.temp_x.orders"]:
        assert is_intermediate_table(normalize_table_id(raw, D))
    for raw in ["ds1.cat1.ods.attempt", "ds1.cat1.ods.optimize"]:
        assert not is_intermediate_table(normalize_table_id(raw, D))

def test_model_name():
    assert model_name(normalize_table_id("dws.fact-order", D)) == "dws__fact_order"
```

`tests/test_config.py`：
```python
from pathlib import Path
from rockdata.config import load_config

def test_load_config_resolves_relative_paths(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "rockdata.config.yaml").write_text(
        "project:\\n  name: demo\\n  default_datasource: ds1\\n  default_catalog: cat1\\nsources:\\n  dataworks_dirs: [src]\\n  metadata_files: [meta.sql]\\noutput_dir: out\\n",
        encoding="utf-8")
    cfg = load_config(tmp_path / "rockdata.config.yaml")
    assert cfg.name == "demo" and cfg.defaults.datasource == "ds1"
    assert cfg.dataworks_dirs == [tmp_path / "src"]
    assert cfg.metadata_files == [tmp_path / "meta.sql"]
    assert cfg.output_dir == tmp_path / "out"
    assert cfg.skip_path_parts == ["作废流程"]
    assert cfg.sql_dialect == "spark" and cfg.wren_data_source == "spark"
```

- [ ] **Step 3: 运行测试确认失败**

Run: `uv run pytest tests/test_ids.py tests/test_config.py -q`
Expected: FAIL（ModuleNotFoundError: rockdata）

- [ ] **Step 4: 实现 config.py 与 ids.py**

`load_config` 用 `yaml.safe_load`；相对路径相对配置文件所在目录解析；缺省值：`default_datasource/default_catalog="spark_catalog"`、`default_schema="default"`、`skip_path_parts=["作废流程"]`、`output_dir="rockdata-out"`、`sql_dialect="spark"`、`wren_data_source="spark"`。`normalize_table_id` 按段数 2/3/4 补齐并按小写规范化；`parse_field_ref` 按最后一个 `.` 切出列名，其余走 `normalize_table_id`；`is_intermediate_table` 规则：schema 或 table 小写匹配 `^(tmp|temp)(_|$)|(_(tmp|temp))$`；`model_name` = `f"{schema}__{table}"` 小写、非 `[a-z0-9_]` 字符转 `_`。创建 `rockdata.config.example.yaml` 展示完整配置。

- [ ] **Step 5: 运行测试通过并提交**

Run: `uv run pytest tests/test_ids.py tests/test_config.py -q` — Expected: PASS
```bash
git add .gitignore pyproject.toml rockdata.config.example.yaml src/rockdata tests DESIGN.md
git commit -m "feat: scaffold project, config and table identity helpers"
```

---

### Task 2: DataWorks 导出适配器

**Files:**
- Create: `src/rockdata/models.py`, `src/rockdata/adapters/__init__.py`, `src/rockdata/adapters/dataworks.py`, `tests/test_dataworks.py`

**Interfaces:**
- Consumes: `ProjectDefaults`
- Produces:
  - `models.py`: `@dataclass class TaskRecord(task_id: str, name: str, project: str, path: str, datasource: str, language: str, sql: str, scheduled_inputs: list[str], scheduled_outputs: list[str], source_file: str, source_hash: str)`
  - `dataworks.py`: `discover_tasks(source_dirs: list[Path], *, skip_path_parts: list[str] = ["作废流程"], default_datasource: str = "spark_catalog") -> list[TaskRecord]`

- [ ] **Step 1: 写失败测试** `tests/test_dataworks.py`

```python
import json, hashlib
from rockdata.adapters.dataworks import discover_tasks

def _write_schedule(root, rel, node, sql_file=None):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"version": "2.0.0", "spec": {"nodes": [node]}}, ensure_ascii=False), encoding="utf-8")
    if sql_file is not None:
        p.with_name(p.name.replace(".schedule.json", ".sql")).write_text(sql_file, encoding="utf-8")
    return p

def test_discovers_task_content_and_artifacts(tmp_path):
    node = {"id": "101", "name": "t1", "datasource": {"name": "ds", "metadata": {"calcEngineName": "emr_ds"}},
            "script": {"language": "spark-sql", "content": "INSERT OVERWRITE TABLE dwd.a SELECT id FROM ods.b"},
            "inputs": {"nodeOutputs": [{"data": "p.up_out"}]},
            "outputs": {"nodeOutputs": [{"data": "p.t1_out"}]}}
    p = _write_schedule(tmp_path, "DATAWORKS_PROJECT/业务流程/x/t1.schedule.json", node)
    tasks = discover_tasks([tmp_path])
    assert len(tasks) == 1
    t = tasks[0]
    assert t.task_id == "101" and t.name == "t1" and t.datasource == "emr_ds"
    assert t.scheduled_inputs == ["p.up_out"] and t.scheduled_outputs == ["p.t1_out"]
    assert t.source_hash == hashlib.sha256((p.read_text(encoding="utf-8") + "\n" + t.sql).encode()).hexdigest()

def test_falls_back_to_sibling_sql_file_and_skips_void_flow(tmp_path):
    node = {"id": "102", "name": "t2", "script": {"language": "spark-sql", "content": ""}, "inputs": {}, "outputs": {}}
    p = _write_schedule(tmp_path, "DATAWORKS_PROJECT/业务流程/x/t2.schedule.json", node, sql_file="SELECT 1")
    assert discover_tasks([tmp_path])[0].sql == "SELECT 1"
    _write_schedule(tmp_path, "DATAWORKS_PROJECT/作废流程/x/t3.schedule.json", {**node, "id": "103", "name": "t3"})
    assert [t.name for t in discover_tasks([tmp_path])] == ["t2"]
    p.write_text(p.read_text(encoding="utf-8").replace("t2", "t2x"), encoding="utf-8")
```

- [ ] **Step 2: 运行失败测试** `uv run pytest tests/test_dataworks.py -q` — Expected: FAIL（ModuleNotFoundError）

- [ ] **Step 3: 实现 `discover_tasks`**

递归查找 `*.schedule.json`；若相对路径任一段在 `skip_path_parts` 中跳过。取 `spec.nodes[0]`：`task_id=node["id"]`（缺失时用相对路径 sha1 前 12 位）；`sql=script.content`，为空则读同目录 `<name>.sql`（不存在则空串并让后续解析报未解析）；`datasource = node.datasource.metadata.calcEngineName or node.datasource.name or default_datasource`；`scheduled_inputs/outputs` 取 `inputs/outputs.nodeOutputs[].data`；`source_hash=sha256((schedule_json_text + "\n" + sql).encode()).hexdigest()`；`source_file=str(path)`；`path` 为相对 `source_dir` 的路径；`project` 取相对路径第一段。按 `str(source_file)` 排序保证确定性。

- [ ] **Step 4: 运行通过并提交**

Run: `uv run pytest tests/test_dataworks.py -q` — Expected: PASS
```bash
git add src/rockdata/models.py src/rockdata/adapters tests/test_dataworks.py
git commit -m "feat: DataWorks export adapter"
```

---

### Task 3: 文本表元数据适配器

**Files:**
- Modify: `src/rockdata/models.py`
- Create: `src/rockdata/adapters/metadata.py`, `tests/test_metadata.py`

**Interfaces:**
- Consumes: `normalize_table_id`, `ProjectDefaults`
- Produces（追加到 `models.py`）：
  - `@dataclass class ColumnMeta(name: str, type: str, comment: str = "")`
  - `@dataclass class TableMeta(table_id: TableId, description: str = "", columns: list[ColumnMeta] = field(default_factory=list))`
  - `@dataclass class MetadataLoadResult(tables: dict[str, TableMeta], errors: list[str])`
  - `metadata.py`: `load_metadata_files(paths: list[Path], defaults: ProjectDefaults) -> MetadataLoadResult`（`tables` 键为四段 `str(TableId)`）

- [ ] **Step 1: 写失败测试** `tests/test_metadata.py`

```python
from rockdata.adapters.metadata import load_metadata_files
from rockdata.config import ProjectDefaults

D = ProjectDefaults("ds1", "cat1", "default")

def test_ddl_json_csv_merge(tmp_path):
    ddl = tmp_path / "a.sql"
    ddl.write_text("CREATE TABLE dwd.orders (id BIGINT COMMENT '订单ID', amount DECIMAL(18,2)) COMMENT '订单表'", encoding="utf-8")
    js = tmp_path / "b.json"
    js.write_text('{"tables":[{"table":"dwd.orders","columns":[{"name":"amount","type":"DECIMAL(18,2)","comment":"金额"}]}]}', encoding="utf-8")
    csv = tmp_path / "c.csv"
    csv.write_text("table,column,type,comment,table_comment\ndws.fact,order_id,BIGINT,订单号,事实表\n", encoding="utf-8")
    res = load_metadata_files([ddl, js, csv], D)
    assert res.errors == []
    orders = res.tables["ds1.cat1.dwd.orders"]
    assert orders.description == "订单表"
    assert [c.name for c in orders.columns] == ["id", "amount"]
    assert orders.columns[0].comment == "订单ID" and orders.columns[1].comment == "金额"
    fact = res.tables["ds1.cat1.dws.fact"]
    assert fact.columns[0].comment == "订单号" and fact.description == "事实表"

def test_invalid_path_recorded_not_raised(tmp_path):
    res = load_metadata_files([tmp_path / "missing.sql"], D)
    assert res.errors and res.tables == {}
```

- [ ] **Step 2: 运行失败测试** `uv run pytest tests/test_metadata.py -q` — Expected: FAIL

- [ ] **Step 3: 实现 `load_metadata_files`**

路径可为文件或目录（目录递归按 `.sql/.ddl/.json/.csv` 排序）。DDL 用 `sqlglot.parse(..., read="spark")` 取 `exp.Create`（kind TABLE），表名走 `normalize_table_id`；列取列定义 `exp.ColumnDef` 的 name/kind，`COMMENT` 从 `exp.CommentColumnConstraint`/schema 注释提取；表注释从 `Create.args["properties"]` 的 `exp.SchemaCommentProperty` 提取。JSON 接受顶层 list 或 `{"tables": [...]}`，每项 `{table, description?, columns:[{name, type, comment?}]}`。CSV 表头固定 `table,column,type,comment,table_comment`。合并规则：同表同列名（小写）以**后读到的非空字段**覆盖；表 `description` 同理。单文件/语句解析失败或路径不存在写入 `errors` 继续。

- [ ] **Step 4: 运行通过并提交**

Run: `uv run pytest tests/test_metadata.py -q` — Expected: PASS
```bash
git add src/rockdata/models.py src/rockdata/adapters/metadata.py tests/test_metadata.py
git commit -m "feat: DDL/JSON/CSV table metadata adapter"
```

---

### Task 4: SQL 解析（Spark/Hive → 任务血缘与 join）

**Files:**
- Modify: `src/rockdata/models.py`
- Create: `src/rockdata/sqlparser.py`, `tests/test_sqlparser.py`

**Interfaces:**
- Consumes: `TableId`, `normalize_table_id`, `ProjectDefaults`
- Produces（追加到 `models.py`）：
  - `@dataclass class ColumnLineageEdge(from_table: TableId, from_column: str, to_table: TableId, to_column: str, expression: str)`
  - `@dataclass class ParsedJoin(left_table: TableId, left_columns: list[str], right_table: TableId, right_columns: list[str], condition: str)`
  - `@dataclass class ParsedTask(source_tables: list[TableId], output_tables: list[TableId], table_lineage: list[tuple[TableId, TableId]], column_lineage: list[ColumnLineageEdge], joins: list[ParsedJoin], statements_total: int, statements_failed: int, unparsed_reason: str | None)`
  - `sqlparser.py`: `parse_task_sql(sql: str, defaults: ProjectDefaults, table_schemas: dict[str, list[str]] | None = None, dialect: str = "spark") -> ParsedTask`; `parsed_to_json(task: ParsedTask) -> str`; `parsed_from_json(text: str) -> ParsedTask`

- [ ] **Step 1: 写失败测试** `tests/test_sqlparser.py`

```python
from rockdata.config import ProjectDefaults
from rockdata.sqlparser import parse_task_sql, parsed_to_json, parsed_from_json

D = ProjectDefaults("ds1", "cat1", "default")

def test_insert_join_column_lineage_and_join():
    sql = """INSERT OVERWRITE TABLE dwd.orders PARTITION(ds='20260101')
SELECT o.order_id AS order_id, o.pay_amt + o.fee AS total_amt
FROM ods.orders o JOIN ods.items i ON o.order_id = i.order_id"""
    p = parse_task_sql(sql, D)
    assert p.statements_failed == 0 and p.unparsed_reason is None
    assert [str(t) for t in p.output_tables] == ["ds1.cat1.dwd.orders"]
    assert {str(t) for t in p.source_tables} == {"ds1.cat1.ods.orders", "ds1.cat1.ods.items"}
    to = "ds1.cat1.dwd.orders"
    edges = {(e.to_column, str(e.from_table), e.from_column) for e in p.column_lineage}
    assert ("order_id", "ds1.cat1.ods.orders", "order_id") in edges
    assert ("total_amt", "ds1.cat1.ods.orders", "pay_amt") in edges
    assert ("total_amt", "ds1.cat1.ods.orders", "fee") in edges
    assert all(e.expression for e in p.column_lineage if e.to_column == "total_amt")
    assert len(p.joins) == 1
    j = p.joins[0]
    assert {str(j.left_table), str(j.right_table)} == {"ds1.cat1.ods.orders", "ds1.cat1.ods.items"}
    assert j.left_columns == ["order_id"] and j.right_columns == ["order_id"]
    assert ("ds1.cat1.ods.orders", to) in [(str(a), str(b)) for a, b in p.table_lineage]

def test_placeholders_do_not_crash_and_are_not_tables():
    sql = "INSERT OVERWRITE TABLE dws.t PARTITION(ds='${bizdate}') SELECT ${self_define} AS c FROM ${self_define}"
    p = parse_task_sql(sql, D)
    assert p.statements_failed == 0
    assert all("__rd_var" not in str(t) for t in p.source_tables + p.output_tables)

def test_malformed_statement_is_partial_and_multi_statement():
    sql = "INSERT OVERWRITE TABLE dwd.a SELECT id FROM ods.b; THIS IS BROKEN; INSERT OVERWRITE TABLE dwd.c SELECT id FROM ods.d"
    p = parse_task_sql(sql, D)
    assert p.statements_total == 3 and p.statements_failed == 1
    assert {str(t) for t in p.output_tables} == {"ds1.cat1.dwd.a", "ds1.cat1.dwd.c"}
    assert p.unparsed_reason is not None

def test_cte_and_ctas_star_with_schema():
    p = parse_task_sql("INSERT OVERWRITE TABLE dwd.t2 WITH a AS (SELECT id, amt FROM ods.t1) SELECT id, SUM(amt) AS total FROM a GROUP BY id", D)
    edges = {(e.to_column, str(e.from_table), e.from_column) for e in p.column_lineage}
    assert ("id", "ds1.cat1.ods.t1", "id") in edges and ("total", "ds1.cat1.ods.t1", "amt") in edges
    p2 = parse_task_sql("CREATE TABLE dwd.copy AS SELECT * FROM ods.orders", D,
        table_schemas={"ds1.cat1.ods.orders": ["order_id", "amt"]})
    assert {e.to_column for e in p2.column_lineage} == {"order_id", "amt"}

def test_serialization_roundtrip():
    p = parse_task_sql("INSERT OVERWRITE TABLE dwd.a SELECT id FROM ods.b", D)
    assert parsed_from_json(parsed_to_json(p)) == p
```

- [ ] **Step 2: 运行失败测试** `uv run pytest tests/test_sqlparser.py -q` — Expected: FAIL

- [ ] **Step 3: 实现 `sqlparser.py`**

预处理：`re.sub(r"\$\{[^}]+\}", lambda m: f"__rd_var_{i}__", sql)`（占位符在引号内变字面量、引号外变标识符）；归一化表名时丢弃含 `__rd_var_` 前缀的引用而不报错。用 `sqlglot.parse(preprocessed, read=dialect)` 逐语句解析，单语句异常计入 `statements_failed` 并写入 `unparsed_reason`（局部失败仍保留其他语句结果；全部失败则 `unparsed_reason` 汇总）。识别写目标：`exp.Insert` 的 `this`（table）与 `exp.Create`（kind TABLE / 带 `AS SELECT`）的 `this`，建表列名来自列定义（CTAS 无列定义时来自 select 投影）。源表与列血缘：用 `sqlglot.lineage.lineage(output_column, stmt_sql, schema=..., dialect=dialect)`（schema 由 `table_schemas` 转成 `{catalog? schema.table: {col: type}}`，类型任意字符串如 "TEXT"；同时用 `qualify` 展开 `SELECT *`）遍历叶节点 `exp.Table` 得到物理表/列；输出投影表达式取目标 SELECT 对应 `exp.Alias`/投影 SQL（`expr.sql(dialect=dialect)`）。join 条件：从每个 `exp.Join` 的 `on` 条件中抽取 `exp.EQ` 两侧分别为不同表的列引用，合成 `ParsedJoin`（多列以 AND 连，左右列列表等长；非等值 join 忽略）。`table_lineage` 去重排序；`ParsedTask` 序列化用 `dataclasses.asdict` + TableId 与 tuple 转字符串列表（`parsed_from_json` 反向还原）。

- [ ] **Step 4: 运行通过并提交**
Run: `uv run pytest tests/test_sqlparser.py -q` — Expected: PASS
```bash
git add src/rockdata/models.py src/rockdata/sqlparser.py tests/test_sqlparser.py
git commit -m "feat: sqlglot task SQL parser for table/column lineage and joins"
```

---

### Task 5: SQLite 存储、视图与增量缓存

**Files:**
- Modify: `src/rockdata/models.py`
- Create: `src/rockdata/store.py`, `tests/test_store.py`

**Interfaces:**
- Consumes: `TaskRecord`; `TableId`
- Produces（追加到 `models.py`）：`SlotRow(task_id, slot_type, table_id, upstream_task_id, is_intermediate, ordinal)`、`TaskDepRow(from_task_id, to_task_id, dep_type)`、`TableRow(table_id, datasource, catalog, schema_name, name, is_intermediate, description, description_source)`、`ColumnRow(table_id, column_name, data_type, ordinal, description, description_source, is_canonical)`、`TableLineageRow(from_table_id, to_table_id, task_id, source="parsed", verification="unverified")`、`ColumnLineageRow(from_table_id, from_column, to_table_id, to_column, task_id, expression, expr_description="", expr_description_source="", source="parsed", verification="unverified")`、`ConflictRow(kind, table_id, column_name, related_table_id, related_column, summary, evidence, canonical_field)`、`UnparsedRow(task_id, source_file, reason)`、`SearchDoc(kind, key, name, body)` 均为 `@dataclass`。
- Produces（`store.py`）：`SCHEMA_VERSION = "1"`；`init_db(db_path: Path) -> sqlite3.Connection`；`write_snapshot(db_path: Path, *, tasks: list[TaskRecord], slots: list[SlotRow], task_deps: list[TaskDepRow], tables: list[TableRow], columns: list[ColumnRow], table_lineage: list[TableLineageRow], column_lineage: list[ColumnLineageRow], conflicts: list[ConflictRow], unparsed: list[UnparsedRow], search_docs: list[SearchDoc], meta: dict[str, str]) -> None`；`read_source_cache(db_path: Path) -> dict[str, tuple[str, str]]`（source_file → (hash, parsed_json)）；`write_source_cache(db_path: Path, entries: dict[str, tuple[str, str]]) -> None`。

- [ ] **Step 1: 写失败测试** `tests/test_store.py`

```python
import sqlite3
from rockdata.models import (ColumnRow, SearchDoc, SlotRow, TableLineageRow, TableRow, TaskRecord)
from rockdata.store import init_db, read_source_cache, write_snapshot, write_source_cache

def _snapshot(db):
    write_snapshot(db, tasks=[TaskRecord("t1","n1","p","x","ds","spark-sql","SELECT 1",[],[],"f","h")],
        slots=[SlotRow("t1","output","ds1.cat1.dwd.a",None,False,0)],
        task_deps=[], tables=[TableRow("ds1.cat1.dwd.a","ds1","cat1","dwd","a",False,"表A","metadata")],
        columns=[ColumnRow("ds1.cat1.dwd.a","id","BIGINT",0,"主键","metadata",True)],
        table_lineage=[TableLineageRow("ds1.cat1.ods.b","ds1.cat1.dwd.a","t1")],
        column_lineage=[], conflicts=[], unparsed=[],
        search_docs=[SearchDoc("column","ds1.cat1.dwd.a.id","id","订单ID")], meta={"schema_version":"1"})

def test_schema_views_and_snapshot_replaces_graph_keeps_cache(tmp_path):
    db = tmp_path / "r.db"
    init_db(db).close()
    write_source_cache(db, {"f": ("h1", '{"x":1}')})
    _snapshot(db)
    _snapshot(db)  # idempotent replace
    c = sqlite3.connect(db); c.row_factory = sqlite3.Row
    assert c.execute("select count(*) n from tasks").fetchone()["n"] == 1
    assert c.execute("select count(*) n from table_lineage").fetchone()["n"] == 1
    views = {r["name"] for r in c.execute("select name from sqlite_master where type in ('view','table')")}
    assert {"v_fields","v_field_lineage","v_table_lineage","v_task_deps","v_task_slots","v_conflicts"} <= views
    row = c.execute("select * from search_index where search_index match '订单ID'").fetchone()
    assert row is not None
    assert read_source_cache(db) == {"f": ("h1", '{"x":1}')}
    assert c.execute("select * from v_tables").fetchone()["description"] == "表A"
```

- [ ] **Step 2: 运行失败测试** `uv run pytest tests/test_store.py -q` — Expected: FAIL

- [ ] **Step 3: 实现 `store.py`**

建表 SQL（精确列名，后续任务依赖）：
```sql
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS source_cache(source_file TEXT PRIMARY KEY, content_hash TEXT NOT NULL, parsed_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tasks(task_id TEXT PRIMARY KEY, name TEXT NOT NULL, project TEXT, path TEXT, datasource TEXT,
  language TEXT, sql TEXT, scheduled_inputs TEXT, scheduled_outputs TEXT, source_file TEXT, source_hash TEXT);
CREATE TABLE IF NOT EXISTS task_slots(task_id TEXT NOT NULL, slot_type TEXT NOT NULL CHECK(slot_type IN ('input','output')),
  table_id TEXT NOT NULL, upstream_task_id TEXT, is_intermediate INTEGER NOT NULL DEFAULT 0, ordinal INTEGER NOT NULL,
  PRIMARY KEY(task_id, slot_type, table_id, ordinal));
CREATE TABLE IF NOT EXISTS task_deps(from_task_id TEXT NOT NULL, to_task_id TEXT NOT NULL,
  dep_type TEXT NOT NULL CHECK(dep_type IN ('scheduled','data','both')), PRIMARY KEY(from_task_id, to_task_id));
CREATE TABLE IF NOT EXISTS tables(table_id TEXT PRIMARY KEY, datasource TEXT NOT NULL, catalog TEXT NOT NULL,
  schema_name TEXT NOT NULL, name TEXT NOT NULL, is_intermediate INTEGER NOT NULL DEFAULT 0,
  description TEXT NOT NULL DEFAULT '', description_source TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS columns(table_id TEXT NOT NULL, column_name TEXT NOT NULL, data_type TEXT NOT NULL DEFAULT '',
  ordinal INTEGER NOT NULL DEFAULT 0, description TEXT NOT NULL DEFAULT '', description_source TEXT NOT NULL DEFAULT '',
  is_canonical INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(table_id, column_name));
CREATE TABLE IF NOT EXISTS table_lineage(from_table_id TEXT NOT NULL, to_table_id TEXT NOT NULL, task_id TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'parsed', verification TEXT NOT NULL DEFAULT 'unverified',
  PRIMARY KEY(from_table_id, to_table_id, task_id, source));
CREATE TABLE IF NOT EXISTS column_lineage(from_table_id TEXT NOT NULL, from_column TEXT NOT NULL, to_table_id TEXT NOT NULL,
  to_column TEXT NOT NULL, task_id TEXT NOT NULL, expression TEXT NOT NULL DEFAULT '',
  expr_description TEXT NOT NULL DEFAULT '', expr_description_source TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT 'parsed', verification TEXT NOT NULL DEFAULT 'unverified',
  PRIMARY KEY(from_table_id, from_column, to_table_id, to_column, task_id, source));
CREATE TABLE IF NOT EXISTS conflicts(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, table_id TEXT NOT NULL DEFAULT '',
  column_name TEXT NOT NULL DEFAULT '', related_table_id TEXT NOT NULL DEFAULT '', related_column TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL, evidence TEXT NOT NULL DEFAULT '', canonical_field TEXT);
CREATE TABLE IF NOT EXISTS unparsed_sql(task_id TEXT PRIMARY KEY, source_file TEXT NOT NULL, reason TEXT NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS search_index USING fts5(kind UNINDEXED, key UNINDEXED, name, body, tokenize='trigram');
```
视图：`v_task_slots`（slot + table 描述 join）、`v_task_deps`、`v_table_lineage`、`v_field_lineage`（column_lineage + task name join，含 from_field/to_field 拼接列）、`v_fields`（columns join tables）、`v_conflicts`、`v_tables`、`v_tasks`。`write_snapshot` 在单事务内先 DELETE 所有图相关表与 `search_index` 再批量 insert，保留 `source_cache`；`scheduled_inputs/outputs` 以 JSON 存储。

- [ ] **Step 4: 运行通过并提交**
Run: `uv run pytest tests/test_store.py -q` — Expected: PASS
```bash
git add src/rockdata/models.py src/rockdata/store.py tests/test_store.py
git commit -m "feat: SQLite graph store, views, FTS5 index and parse cache"
```

---

### Task 6: 构建流水线（assembled graphs + incremental build + `rockdata build`）

**Files:**
- Create: `src/rockdata/build.py`, `src/rockdata/cli.py`, `tests/test_build.py`

**Interfaces:**
- Consumes: `Config`, `discover_tasks`, `load_metadata_files`, `parse_task_sql`, `parsed_to_json/from_json`, `store.*`, model rows
- Produces:
  - `@dataclass class BuildResult(tasks: int, tasks_parsed: int, tasks_reused: int, tables: int, columns: int, table_edges: int, column_edges: int, task_deps: int, conflicts: int, unparsed: int, models: int, out_dir: Path)`
  - `build(config: Config, *, force: bool = False) -> BuildResult`
  - `cli.py`: click group `main` 与 `build` 命令（`--config PATH` 默认 `rockdata.config.yaml`，`--force`）。

- [ ] **Step 1: 写失败测试** `tests/test_build.py`

```python
import json, sqlite3
from rockdata.build import build
from rockdata.config import load_config

def _make_project(tmp_path):
    src = tmp_path / "dw"
    def task(tid, name, sql, outs, ins):
        p = src / f"{name}.schedule.json"; p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"spec": {"nodes": [{"id": tid, "name": name,
            "script": {"language": "spark-sql", "content": sql},
            "inputs": {"nodeOutputs": [{"data": x} for x in ins]},
            "outputs": {"nodeOutputs": [{"data": x} for x in outs]}}]}}), encoding="utf-8")
    task("t1", "a", "INSERT OVERWRITE TABLE dwd.a SELECT id, amt FROM ods.b", ["p.a_out"], [])
    task("t2", "c", "INSERT OVERWRITE TABLE dws.c SELECT id, SUM(amt) AS total FROM dwd.a GROUP BY id", ["p.c_out"], ["p.a_out"])
    (tmp_path / "meta.sql").write_text("CREATE TABLE dwd.a (id BIGINT, amt DECIMAL(18,2)); CREATE TABLE dws.c (id BIGINT, total DECIMAL(18,2))", encoding="utf-8")
    (tmp_path / "rockdata.config.yaml").write_text("project:\\n  name: demo\\nsources:\\n  dataworks_dirs: [dw]\\n  metadata_files: [meta.sql]\\noutput_dir: out\\n", encoding="utf-8")
    return load_config(tmp_path / "rockdata.config.yaml")

def test_build_slots_deps_and_incremental(tmp_path):
    cfg = _make_project(tmp_path)
    r = build(cfg)
    assert (r.tasks, r.tasks_parsed, r.tasks_reused) == (2, 2, 0)
    db = cfg.output_dir / "rockdata.db"
    c = sqlite3.connect(db); c.row_factory = sqlite3.Row
    deps = c.execute("select * from task_deps").fetchall()
    assert len(deps) == 1 and (deps[0]["from_task_id"], deps[0]["to_task_id"], deps[0]["dep_type"]) == ("t1", "t2", "both")
    slot = c.execute("select * from task_slots where task_id='t2' and slot_type='input'").fetchone()
    assert slot["table_id"] == "spark_catalog.spark_catalog.dwd.a" and slot["upstream_task_id"] == "t1"
    assert c.execute("select count(*) from tasks").fetchone()[0] == 2
    assert build(cfg).tasks_reused == 2
    (tmp_path / "noop").write_text("x")
    r2 = build(cfg)
    assert r2.tasks_reused == 2 and r2.tasks_parsed == 0
    # modify one task
    p = tmp_path / "dw" / "a.schedule.json"
    p.write_text(p.read_text(encoding="utf-8").replace("ods.b", "ods.b2"), encoding="utf-8")
    r3 = build(cfg)
    assert (r3.tasks_parsed, r3.tasks_reused) == (1, 1)
    assert build(cfg, force=True).tasks_reused == 0
```

- [ ] **Step 2: 运行失败测试** `uv run pytest tests/test_build.py -q` — Expected: FAIL

- [ ] **Step 3: 实现 `build.py` 与最小 `cli.py`**

`build(config, force=False)` 流程：
1. `metadata = load_metadata_files(config.metadata_files, config.defaults)`；`tasks = discover_tasks(config.dataworks_dirs, skip_path_parts=config.skip_path_parts, default_datasource=config.defaults.datasource)`。
2. `cache = {} if force else read_source_cache(db_path)`；对每个 task：命中且 hash 相同 → `parsed_from_json` 复用（`tasks_reused += 1`）；否则 `parse_task_sql(task.sql, config.defaults, table_schemas, dialect=config.sql_dialect)`（`table_schemas` 来自 metadata 四段表 id → 列名列表），`tasks_parsed += 1`。写回新的 `source_cache`。
3. 合成 `tables`/`columns`：收集所有 source/output 表 + metadata 表；`TableRow.is_intermediate = is_intermediate_table(tid)`；metadata 表 description/comment 写入 description，source=`"metadata"`（非空时）；列类型/备注同样来源 `"metadata"`；无 metadata 的列（仅出现在 column_lineage 的 from/to 字段）补充 `ColumnRow(data_type="", description="", ordinal=按名称排序)`。所有集合排序输出保证确定性。
4. 槽位与依赖：
   - 非中间表才占槽位：`output_slots = parsed.output_tables` 去重非中间；`input_slots = parsed.source_tables` 去重非中间。`upstream_task_id` = 产出该表的非自身任务中**恰好一个**时填其 task_id，0 或多个则 `None`。
   - 调度依赖：建立 `scheduled_outputs artifact -> task_ids` 映射；对每个 task 的 `scheduled_inputs` 匹配到的其他 task 加边 `producer -> task`，类型 `"scheduled"`；不匹配则忽略。过滤自环。
   - 数据依赖：对每个非中间表，producers=输出该表的 task，consumers=输入该表的 task；对每对 `p != c` 加边 `p -> c`，类型 `"data"`；已有 scheduled 边则合并为 `"both"`；过滤自环。
   - 合成 `TaskDepRow` 按 `(from,to)` 唯一。
5. 组装 `table_lineage`/`column_lineage`（source/verification 默认值），`UnparsedRow`：`parsed.unparsed_reason` 非空的任务写入 `unparsed_sql`。
6. 调用 `write_snapshot(...)`（此时 conflicts/search_docs 为空/先传空 list；Task 8/9/10/13 会继续扩展此处并调用 MDL/report）。
7. `cli.py`：`@click.group() main()`；`build` 命令读配置、调用 `build`、打印各计数与输出路径。

- [ ] **Step 4: 补充中间表/坏 SQL 测试并运行通过**

在 `tests/test_build.py` 追加：
```python
def test_intermediate_not_slot_and_unparsed_task_survives(tmp_path):
    cfg = _make_project(tmp_path)
    p = tmp_path / "dw" / "a.schedule.json"
    p.write_text(p.read_text(encoding="utf-8").replace("INSERT OVERWRITE TABLE dwd.a SELECT id, amt FROM ods.b",
        "INSERT OVERWRITE TABLE tmp_work SELECT id FROM ods.b; INSERT OVERWRITE TABLE dwd.a SELECT id, amt FROM ods.b"), encoding="utf-8")
    r = build(cfg)
    c = sqlite3.connect(cfg.output_dir / "rockdata.db")
    assert c.execute("select count(*) from task_slots where table_id like '%tmp_work'").fetchone()[0] == 0
    assert c.execute("select is_intermediate from tables where name='tmp_work'").fetchone()[0] == 1
    assert c.execute("select count(*) from table_lineage where to_table_id like '%tmp_work'").fetchone()[0] == 1
    p.write_text(p.read_text(encoding="utf-8").replace("INSERT OVERWRITE TABLE tmp_work SELECT id FROM ods.b; ", "").replace("INSERT OVERWRITE TABLE dwd.a SELECT id, amt FROM ods.b", "BROKEN SQL"), encoding="utf-8")
    r2 = build(cfg, force=True)
    assert r2.unparsed == 1 and r2.tasks == 2
```
Run: `uv run pytest tests/test_build.py -q` — Expected: PASS
```bash
git add src/rockdata/build.py src/rockdata/cli.py tests/test_build.py
git commit -m "feat: build pipeline with slots, dependency derivation and incremental cache"
```

---

### Task 7: Wren MDL 生成、overlay 加载与 effective 合并

**Files:**
- Modify: `src/rockdata/models.py`
- Create: `src/rockdata/mdl.py`, `tests/test_mdl.py`

**Interfaces:**
- `models.py` 追加：`@dataclass class TransformDesc(from_field: str, to_field: str, description: str, source: str)`、`@dataclass class SynonymGroup(fields: list[str], reason: str = "")`、`@dataclass class CanonicalDecl(field: str, aliases: list[str], reason: str = "")`、`@dataclass class RelationshipDef(name: str, models: list[str], join_type: str, condition: str, source: str = "parsed", task_ids: list[str] = field(default_factory=list))`。
- `mdl.py`：
  - `class OverlayError(ValueError)`
  - `@dataclass class MdlOverlay(table_descriptions: dict[str, tuple[str, str]], column_descriptions: dict[str, tuple[str, str]], transforms: list[TransformDesc], synonyms: list[SynonymGroup], canonical: list[CanonicalDecl], human_relationships: list[RelationshipDef], cubes: list[dict])`
  - `@dataclass class EffectiveMdl(relationships: list[RelationshipDef], models: dict[str, str])`（`models`: table_id → model_name）
  - `load_overlay(overlay_dir: Path, defaults: ProjectDefaults) -> MdlOverlay`（缺文件返回空对象；YAML 语法/字段错误抛 `OverlayError` 带文件路径）
  - `relationships_from_parsed(parsed_by_task: dict[str, ParsedTask], models_by_table: dict[str, str]) -> list[RelationshipDef]`
  - `write_generated_mdl(generated_dir: Path, *, config: Config, tables: list[TableRow], columns: list[ColumnRow], relationships: list[RelationshipDef], cubes: list[dict] | None = None) -> None`
  - `write_effective_mdl(out_dir: Path, *, config: Config, tables: list[TableRow], columns: list[ColumnRow], relationships: list[RelationshipDef], overlay: MdlOverlay) -> EffectiveMdl`

**Overlay 文件约定**（位于 `out_dir/mdl/overlay/`，全部可选）：
- `semantic.yaml`：`tables: {"schema.table": {description, source, columns: {col: {description, source}}}}`；`transforms: [{from: "schema.t.col", to: "schema.t2.col", description, source}]`；`synonyms: [{fields: ["schema.t.col", ...], reason}]`。表键 `normalize_table_id`，字段 `parse_field_ref` 规范成四段 `field_key`；`source` 只允许 `llm|human`。
- `canonical.yaml`：`canonical_fields: [{field, aliases: [], reason}]`（规范成四段 field_key）。
- `relationships.yaml`：Wren 格式 `relationships: [{name, models: [...], join_type, condition}]`（`source` 固定 `"human"`）。
- `cubes.yaml`：`cubes: [<完整 Wren cube 对象>]`。

- [ ] **Step 1: 写失败测试** `tests/test_mdl.py`

```python
import sqlite3, yaml, pytest
from rockdata.config import ProjectDefaults
from rockdata.ids import normalize_table_id
from rockdata.mdl import (OverlayError, load_overlay, relationships_from_parsed, write_effective_mdl, write_generated_mdl)
from rockdata.models import (ColumnRow, ParsedJoin, ParsedTask, RelationshipDef, TableRow, TaskRecord)
from rockdata.models import ColumnLineageEdge

D = ProjectDefaults("ds1", "cat1", "default")
T1, T2 = normalize_table_id("dwd.orders", D), normalize_table_id("dwd.customers", D)

def _rows():
    tables = [TableRow(str(T1), "ds1", "cat1", "dwd", "orders", False, "订单表", "metadata"),
              TableRow(str(T2), "ds1", "cat1", "dwd", "customers", False, "", "")]
    cols = [ColumnRow(str(T1), "id", "BIGINT", 0, "订单ID", "metadata", False),
            ColumnRow(str(T1), "customer_id", "BIGINT", 1, "", ""),
            ColumnRow(str(T2), "id", "BIGINT", 0, "", "")]
    return tables, cols

def test_generate_mdl_and_skip_table_without_columns(tmp_path):
    tables, cols = _rows()
    tables.append(TableRow("ds1.cat1.ods.raw", "ds1", "cat1", "ods", "raw", False, "", ""))
    out = tmp_path / "generated"
    write_generated_mdl(out, config=type("C", (), {"name": "demo", "defaults": D, "wren_data_source": "spark"})(),
        tables=tables, columns=cols, relationships=[])
    proj = yaml.safe_load((out / "wren_project.yml").read_text())
    assert proj == {"schema_version": 5, "name": "demo", "catalog": "cat1", "schema": "default", "data_source": "spark"}
    m = yaml.safe_load((out / "models" / "dwd__orders" / "metadata.yml").read_text())
    assert m["name"] == "dwd__orders" and m["table_reference"] == {"catalog": "cat1", "schema": "dwd", "table": "orders"}
    assert m["columns"][0]["name"] == "id" and m["columns"][0]["properties"]["description"] == "订单ID"
    assert not (out / "models" / "ods__raw").exists()
    assert yaml.safe_load((out / "relationships.yml").read_text()) == {"relationships": []}

def test_overlay_load_and_errors(tmp_path):
    ov = tmp_path / "overlay"; ov.mkdir()
    (ov / "semantic.yaml").write_text('''tables:
  dwd.orders:
    description: 订单事实
    source: human
    columns:
      id: {description: 主键, source: llm}
transforms:
  - from: ods.raw.id
    to: dwd.orders.id
    description: 直通
    source: llm
synonyms:
  - fields: [dwd.orders.id, dwd.customers.id]
    reason: 同为主键
''', encoding="utf-8")
    (ov / "canonical.yaml").write_text("canonical_fields:\n  - field: dwd.orders.id\n    aliases: [dwd.customers.id]\n    reason: 订单侧标准\n", encoding="utf-8")
    o = load_overlay(ov, D)
    assert o.table_descriptions["ds1.cat1.dwd.orders"] == ("订单事实", "human")
    assert o.column_descriptions["ds1.cat1.dwd.orders.id"] == ("主键", "llm")
    assert o.transforms[0].from_field == "ds1.cat1.ods.raw.id"
    assert o.canonical[0].aliases == ["ds1.cat1.dwd.customers.id"]
    (ov / "semantic.yaml").write_text('''tables:
  dwd.orders:
    description: x
    source: robot
''', encoding="utf-8")
    with pytest.raises(OverlayError):
        load_overlay(ov, D)

def test_relationships_from_parsed_and_effective_human_override(tmp_path):
    task = TaskRecord("t1", "n", "p", "x", "ds", "spark-sql", "", [], [], "f", "h")
    pt = ParsedTask([T1], [T2], [(T1, T2)], [ColumnLineageEdge(T1, "customer_id", T2, "id", "x")],
        [ParsedJoin(T1, ["customer_id"], T2, ["id"], "orders.customer_id = customers.id")], 1, 0, None)
    rels = relationships_from_parsed({"t1": pt}, {str(T1): "dwd__orders", str(T2): "dwd__customers"})
    assert len(rels) == 1 and rels[0].name == "rel_dwd__orders_customer_id_to_dwd__customers_id"
    assert rels[0].condition == "dwd__orders.customer_id = dwd__customers.id"
    assert len(relationships_from_parsed({"t1": pt}, {str(T1): "dwd__orders"})) == 0
    tables, cols = _rows()
    human = RelationshipDef("h1", ["dwd__customers", "dwd__orders"], "MANY_TO_ONE", "dwd__customers.id = dwd__orders.customer_id", "human")
    ov = tmp_path / "overlay"; ov.mkdir()
    eff = write_effective_mdl(tmp_path, config=type("C", (), {"name": "demo", "defaults": D, "wren_data_source": "spark"})(),
        tables=tables, columns=cols, relationships=rels, overlay=type("O", (), {
            "human_relationships": [human], "cubes": [], "table_descriptions": {}, "column_descriptions": {},
            "canonical": []})())
    assert eff.relationships == [human]
    written = yaml.safe_load((tmp_path / "mdl" / "effective" / "relationships.yml").read_text())
    assert len(written["relationships"]) == 1 and written["relationships"][0]["name"] == "h1"
```

- [ ] **Step 2: 运行失败测试** `uv run pytest tests/test_mdl.py -q` — Expected: FAIL

- [ ] **Step 3: 实现 `mdl.py`**

- `models_by_table` 在 build 中以有 metadata 列（`data_type != ""`）的表映射 `str(TableId) -> model_name(TableId)`；`relationships_from_parsed` 遍历每个 task 的 `ParsedTask.joins`，仅当两侧 table_id 都在 `models_by_table` 中才生成；模型顺序按 join 左右，name 为 `f"rel_{left_model}_{'_'.join(left_cols)}_to_{right_model}_{'_'.join(right_cols)}"` 再整体转小写非字母数字→`_`；condition = `" AND ".join(f"{left_model}.{lc} = {right_model}.{rc}")`；`task_ids=[task_id]`；按 (name, condition) 排序去重合并 task_ids。
- `write_generated_mdl`：`wren_project.yml` 使用 `schema_version: 5, name, catalog=config.defaults.catalog, schema=config.defaults.schema, data_source=config.wren_data_source`；只为存在至少一列 `data_type != ""` 的表创建 `models/<model>/metadata.yml`（`name, properties: {description, rockdata_table_id}, table_reference: {catalog, schema, table}, columns: [{name, type, is_calculated: false, not_null: false, is_primary_key: false, properties: {description?, rockdata_canonical?}}], cached: false`）；`relationships.yml` 写 `{"relationships": [...]}`；`cubes/<cube name>/metadata.yml` 从 cubes 写（若提供）。
- `load_overlay`：按上面文件约定解析，缺失文件跳过，源校验失败或 YAML 错误抛 `OverlayError(f"{file}: {msg}")`。
- `write_effective_mdl`：先 `write_generated_mdl(out_dir/"mdl"/"generated", ...)`；从 generated relationships 开始，对每条 human relationship 删除 generated 中**无序 model 对相同**的 relationship 再加入 human（human 优先）；其余保留；合并后写 `out_dir/"mdl"/"effective"` 的完整 Wren 项目文件（含 overlay cubes 与描述合并后的 column properties）；返回 `EffectiveMdl(relationships=effective_rels, models=models_by_table)`。

- [ ] **Step 4: 运行通过并提交**
Run: `uv run pytest tests/test_mdl.py -q` — Expected: PASS
```bash
git add src/rockdata/models.py src/rockdata/mdl.py tests/test_mdl.py
git commit -m "feat: Wren MDL generated/overlay/effective layer and join relationships"
```

---

### Task 8: 冲突检测、标准字段标记与 `conflict list`

**Files:**
- Create: `src/rockdata/conflicts.py`, `tests/test_conflicts.py`
- Modify: `src/rockdata/build.py`, `src/rockdata/cli.py`

**Interfaces:**
- Consumes: `RelationshipDef`, `CanonicalDecl`, `SynonymGroup`, `MdlOverlay`, `load_overlay`, `relationships_from_parsed`, `write_effective_mdl`, `ColumnLineageRow`
- Produces:
  - `detect_conflicts(*, parsed_relationships: list[RelationshipDef], human_relationships: list[RelationshipDef], canonical_decls: list[CanonicalDecl], synonym_groups: list[SynonymGroup], column_expressions: dict[str, list[str]]) -> list[ConflictRow]`
  - build 集成：加载 overlay、调用 `write_effective_mdl`、`relationships_from_parsed`、`detect_conflicts`，把 `columns.is_canonical = 1` 应用于 canonical 声明字段及生成的 canonical 组中的标准字段，写入 `conflicts` 表，`BuildResult.conflicts` 与 `models` 填充。
  - CLI：`rockdata conflict list [--kind KIND] [--json]`（`--config` 默认 `rockdata.config.yaml`）。

- [ ] **Step 1: 写失败测试** `tests/test_conflicts.py`

```python
from rockdata.conflicts import detect_conflicts
from rockdata.models import CanonicalDecl, RelationshipDef, SynonymGroup

def _rel(name, models, cond):
    return RelationshipDef(name, models, "MANY_TO_ONE", cond)

def test_join_mismatch_and_orientation_equivalence():
    p = [_rel("p1", ["m1", "m2"], "m1.a = m2.b")]
    same = [_rel("h1", ["m2", "m1"], "m2.b = m1.a")]
    assert detect_conflicts(parsed_relationships=p, human_relationships=same, canonical_decls=[], synonym_groups=[], column_expressions={}) == []
    diff = [_rel("h2", ["m1", "m2"], "m1.a = m2.c")]
    cs = detect_conflicts(parsed_relationships=p, human_relationships=diff, canonical_decls=[], synonym_groups=[], column_expressions={})
    assert [c.kind for c in cs] == ["join_mismatch"] and "m1.a = m2.b" in cs[0].evidence and "m1.a = m2.c" in cs[0].evidence

def test_join_ambiguous_when_multiple_parsed_conditions():
    p = [_rel("p1", ["m1", "m2"], "m1.a = m2.b"), _rel("p2", ["m1", "m2"], "m1.x = m2.y")]
    cs = detect_conflicts(parsed_relationships=p, human_relationships=[], canonical_decls=[], synonym_groups=[], column_expressions={})
    assert [c.kind for c in cs] == ["join_ambiguous"]

def test_canonical_marks_non_canonical_and_missing_canonical():
    decl = CanonicalDecl("ds.cat.s.a.id", ["ds.cat.s.b.id"], "a 是标准")
    cs = detect_conflicts(parsed_relationships=[], human_relationships=[], canonical_decls=[decl], synonym_groups=[],
        column_expressions={"ds.cat.s.a.id": ["a.id"], "ds.cat.s.b.id": ["b.id"]})
    non = [c for c in cs if c.kind == "non_canonical"]
    assert len(non) == 1 and non[0].canonical_field == "ds.cat.s.a.id" and non[0].column_name == "id"
    syn = [SynonymGroup(["ds.cat.s.x.amt", "ds.cat.s.y.amt"], "同义")]
    cs2 = detect_conflicts(parsed_relationships=[], human_relationships=[], canonical_decls=[], synonym_groups=syn, column_expressions={})
    assert [c.kind for c in cs2] == ["missing_canonical"] and cs2[0].canonical_field is None

def test_definition_mismatch_within_group():
    syn = [SynonymGroup(["ds.cat.s.a.amt", "ds.cat.s.b.amt"], "同义")]
    decl = CanonicalDecl("ds.cat.s.a.amt", ["ds.cat.s.b.amt"], "标准")
    exprs = {"ds.cat.s.a.amt": ["SUM(x)"], "ds.cat.s.b.amt": ["SUM(y)"]}
    cs = detect_conflicts(parsed_relationships=[], human_relationships=[], canonical_decls=[decl], synonym_groups=syn, column_expressions=exprs)
    kinds = {c.kind for c in cs}
    assert {"non_canonical", "definition_mismatch"} <= kinds
```

- [ ] **Step 2: 运行失败测试** `uv run pytest tests/test_conflicts.py -q` — Expected: FAIL

- [ ] **Step 3: 实现 `conflicts.py` 并接入 build/cli**

- 条件规范化：`normalize_condition("m2.b = m1.a")` → `frozenset({frozenset({"m1.a","m2.b"})})`（小写、去空白、按 `=` 拆左右排序）；model 对 key = `frozenset(models)`（同对忽略顺序）。
- `join_mismatch`：同 model 对同时存在 parsed/human，且规范化条件集合不同 → 每个不一致对产出一行 `ConflictRow(kind="join_mismatch", table_id="", column_name="", related_table_id="", related_column="", summary="解析 join 与人工声明不一致: ...", evidence="parsed: ... | human: ...", canonical_field=None)`。
- `join_ambiguous`：同 model 对（考虑该对的 parsed 与 human 合并后）存在 ≥2 个不同规范化条件且不是 `join_mismatch`（即仅一侧 >1 条件）→ 一行 `join_ambiguous`，evidence 列出全部条件。human 存在时只 override 同对 generated 写 effective；冲突仍入报告。
- 字段组：`groups = [[decl.field]+decl.aliases for decl in canonical_decls] + [syn.fields for syn in synonym_groups]`，成员去重保序；`canonical_set = {d.field for d in canonical_decls}`。对每组：若 `members ∩ canonical_set` 为空 → 一行 `missing_canonical`（evidence 列全部成员，summary "语义等价的字段未指定标准字段"）；若恰有一个标准字段 `canon` → 对其余每个成员产出 `non_canonical`（table_id/column 来自成员 field_key 拆分；`canonical_field=canon`；summary f"{member} 不是标准字段，标准字段为 {canon}"）；若多个标准字段 → 仍取按字母序第一个为 canon，其余非标准成员逐个 non_canonical（记录 evidence 提及多个声明）。`definition_mismatch`：若组内成员的 `column_expressions` 合并后规范化表达式（去空白、小写）出现 >1 个不同 → 一行 `definition_mismatch`，evidence 为 `field: expr` 列表，`canonical_field` 为该组标准字段（若有）。
- `build.py` 修改：在步骤 3 之前 `overlay = load_overlay(out_dir/"mdl"/"overlay", config.defaults)`；`models_by_table = {t.table_id: model_name(table_id_from_str(t.table_id)) for t in tables if any(col.table_id == t.table_id and col.data_type for col in columns)}`（Task 9 会把语义列加入，但 model 条件仅 metadata 列）；`parsed_rels = relationships_from_parsed(parsed_by_task, models_by_table)`；`effective = write_effective_mdl(...)`；`column_expressions` 由 `ColumnLineageRow` 按 `field_key(to_table, to_column)` 聚合 expression；`conflicts = detect_conflicts(parsed_relationships=parsed_rels, human_relationships=overlay.human_relationships, canonical_decls=overlay.canonical, synonym_groups=overlay.synonyms, column_expressions=column_expressions)`；把 canonical 标准字段集合（canonical decls 的 field + 每组确定的 canon）写成 `columns[i].is_canonical=True`（对已存在 ColumnRow；inferred 列也补建如果不在则跳过）。`BuildResult.conflicts = len(conflicts)`, `BuildResult.models = len(models_by_table)`。CLI `conflict list --kind --json` 查询 `conflicts` 表并按字段过滤。

- [ ] **Step 4: 运行通过并提交**
Run: `uv run pytest tests/test_conflicts.py tests/test_build.py -q` — Expected: PASS
```bash
git add src/rockdata/conflicts.py src/rockdata/build.py src/rockdata/cli.py tests/test_conflicts.py
git commit -m "feat: conflict detection, canonical field marking and conflict CLI"
```

---

### Task 9: 语义补全待办 `semantic pending` 与 overlay 描述合并

**Files:**
- Create: `src/rockdata/semantic.py`, `tests/test_semantic.py`
- Modify: `src/rockdata/build.py`, `src/rockdata/cli.py`

**Interfaces:**
- Consumes: `MdlOverlay`, `TransformDesc`, `TableRow`, `ColumnRow`, `ColumnLineageRow`
- Produces:
  - `apply_semantic_overlay(*, tables: list[TableRow], columns: list[ColumnRow], column_lineage: list[ColumnLineageRow], overlay: MdlOverlay) -> tuple[list[TableRow], list[ColumnRow], list[ColumnLineageRow]]`
  - `pending_semantics(out_dir: Path, defaults: ProjectDefaults, table_patterns: list[str]) -> dict`
  - CLI：`rockdata semantic pending --tables PATTERN [--tables PATTERN ...] [--json]`（`--tables` 必填可多次）。

- [ ] **Step 1: 写失败测试** `tests/test_semantic.py`

```python
import json, sqlite3
from rockdata.build import build
from rockdata.semantic import pending_semantics
from rockdata.config import load_config
from tests.test_build import _make_project

def test_semantic_pending_only_specified_tables_and_overlay_applies(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    out = cfg.output_dir
    ov = out / "mdl" / "overlay"; ov.mkdir(parents=True, exist_ok=True)
    (ov / "semantic.yaml").write_text('''tables:
  dwd.a:
    description: A 订单表
    source: llm
    columns:
      id: {description: 主键, source: llm}
      amt: {description: 金额, source: llm}
transforms:
  - from: ods.b.id
    to: dwd.a.id
    description: 主键直通
    source: llm
  - from: ods.b.amt
    to: dwd.a.amt
    description: 金额直通
    source: llm
''', encoding="utf-8")
    build(cfg)
    c = sqlite3.connect(out / "rockdata.db"); c.row_factory = sqlite3.Row
    row = c.execute("select description, description_source from columns where table_id='spark_catalog.spark_catalog.dwd.a' and column_name='amt'").fetchone()
    assert row["description"] == "金额" and row["description_source"] == "llm"
    assert c.execute("select description from tables where table_id='spark_catalog.spark_catalog.dwd.a'").fetchone()[0] == "A 订单表"
    pend = pending_semantics(out, cfg.defaults, ["dws.c"])
    assert [t["table_id"] for t in pend["tables"]] == ["spark_catalog.spark_catalog.dws.c"]
    assert all(t["table_id"] != "spark_catalog.spark_catalog.dwd.a" for t in pend["tables"])
    pend2 = pending_semantics(out, cfg.defaults, ["dwd.a"])
    assert pend2["tables"] == [] and pend2["transforms"] == []
```

- [ ] **Step 2: 运行失败测试** `uv run pytest tests/test_semantic.py -q` — Expected: FAIL

- [ ] **Step 3: 实现 `semantic.py` 并接入 build**

`apply_semantic_overlay`：对每张表，若 overlay 中存在该 table_id 描述 → 覆盖 `description`/`description_source`；否则保留 metadata 来源；列同理（列 overlay key 为 `field_key`）；对每条 ColumnLineageRow，若存在 transform 且 `from_field == field_key(from_table,from_column)` 且 `to_field == field_key(to_table,to_column)` → 写入 `expr_description` 与 `expr_description_source`（若匹配多条取最后一条）。build 在解析后、组装 TableRow/ColumnRow 之后调用它，再把结果交给 snapshot/MDL/conflicts。`pending_semantics(out_dir, defaults, patterns)`：打开 `out_dir/rockdata.db`；用 `fnmatch` 将 pattern 同时匹配四段 `table_id`、`schema.table`、`catalog.schema.table`（pattern 先 lower）；仅保留匹配表；表描述缺失（`description_source not in ("llm","human")`）、任一列同样缺失、或任一 `to_table_id` 匹配该表且 `expr_description_source not in ("llm","human")` 的 lineage 行 → 组装 JSON：
```json
{"tables": [{"table_id": "...", "description": "...", "columns": [{"name": "...", "type": "...", "description": "..."}]}], "transforms": [{"from_field": "...", "to_field": "...", "expression": "...", "description": "..."}]}
```
只返回有缺失项的表/转换；结果按 table_id 排序。CLI 调用后默认直接 `json.dumps(ensure_ascii=False, indent=2)` 输出（`--json` 等价）。

- [ ] **Step 4: 运行通过并提交**
Run: `uv run pytest tests/test_semantic.py -q` — Expected: PASS
```bash
git add src/rockdata/semantic.py src/rockdata/build.py src/rockdata/cli.py tests/test_semantic.py
git commit -m "feat: semantic pending workflow and overlay description merge"
```

---

### Task 10: FTS5 全文/名称搜索与 `search` 命令

**Files:**
- Create: `src/rockdata/search.py`, `tests/test_search.py`
- Modify: `src/rockdata/build.py`, `src/rockdata/cli.py`

**Interfaces:**
- Consumes: `SearchDoc`, `TaskRecord`, `TableRow`, `ColumnRow`, `field_key`, `write_snapshot`
- Produces:
  - `build_search_docs(*, tasks: list[TaskRecord], tables: list[TableRow], columns: list[ColumnRow], closed_models: dict[str, str] | None = None) -> list[SearchDoc]`（`closed_models`: model_name → description，可选）
  - `search(out_dir: Path, query: str, limit: int = 20) -> list[dict]` → `[{"kind","key","name","snippet"}]`
  - build 在 MDL 合并后构建 docs 并传入 `write_snapshot(search_docs=...)`。
  - CLI：`rockdata search QUERY [--limit N] [--json]`。

- [ ] **Step 1: 写失败测试** `tests/test_search.py`

```python
from rockdata.build import build
from rockdata.search import search
from tests.test_build import _make_project

def test_search_fts_name_and_short_chinese_fallback(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    res = search(cfg.output_dir, "dwd.a", limit=10)
    assert res and any(r["kind"] == "table" and r["key"].endswith("dwd.a") for r in res)
    res2 = search(cfg.output_dir, "SUM(amt)")
    assert any(r["kind"] == "task" and r["name"] == "c" for r in res2)
    # 两字中文走 LIKE 回退（trigram 需要 >=3 字符）
    ov = cfg.output_dir / "mdl" / "overlay"; ov.mkdir(parents=True, exist_ok=True)
    (ov / "semantic.yaml").write_text('tables:\n  dwd.a:\n    description: 订单金额表\n    source: human\n', encoding="utf-8")
    build(cfg)
    res3 = search(cfg.output_dir, "订单", limit=5)
    assert any(r["kind"] == "table" and r["key"].endswith("dwd.a") for r in res3)
    assert len(search(cfg.output_dir, "id", limit=1)) == 1
```

- [ ] **Step 2: 运行失败测试** `uv run pytest tests/test_search.py -q` — Expected: FAIL

- [ ] **Step 3: 实现 `search.py`**

`build_search_docs` 产出：
- table doc：`SearchDoc("table", table_id, table_id, f"{description}\n{' '.join(col names + col descriptions)}")`
- column doc：`SearchDoc("column", field_key(table_id, column_name), column_name, f"{table_id}\n{description}")`
- task doc：`SearchDoc("task", task_id, name, f"{task_id}\n{path}\n{sql}")`
- model doc（若 closed_models）：`SearchDoc("model", model_name, model_name, description)`
`search`：打开只读连接；`q = query.strip()`；长度 `>=3` 用 `SELECT kind,key,name,body,bm25(search_index) score FROM search_index WHERE search_index MATCH ? ORDER BY score LIMIT ?`（查询前把 `"` 转义/包成 phrase，失败则回退 LIKE）；否则 `WHERE lower(name) LIKE ? OR lower(body) LIKE ?`；无论哪条路径 `snippet` 都从 `body` 中匹配位置截取前后 40 字符（无匹配截前 80）；按 FTS 分数或 name 命中优先排序。中文 2 字 "订单" 通过 LIKE 命中 description。

- [ ] **Step 4: 运行通过并提交**
Run: `uv run pytest tests/test_search.py -q` — Expected: PASS
```bash
git add src/rockdata/search.py src/rockdata/build.py src/rockdata/cli.py tests/test_search.py
git commit -m "feat: FTS5 full-text and name search with short-query fallback"
```

---

### Task 11: 领域查询 API（表/字段/血缘/任务）与 CLI

**Files:**
- Create: `src/rockdata/query.py`, `tests/test_query.py`, `tests/test_cli_queries.py`
- Modify: `src/rockdata/cli.py`

**Interfaces:**
- Consumes: `normalize_table_id`, `parse_field_ref`, `field_key`, store tables/views；只读打开 `out_dir/"rockdata.db"`。
- Produces（均在 `query.py`）：`class QueryError(LookupError)`；查询函数统一以 `out_dir: Path` 定位数据库：
  - `show_table(out_dir: Path, table_ref: str, defaults: ProjectDefaults) -> dict` → `{"table": {...}, "columns": [...], "producing_tasks": [...], "consuming_tasks": [...]}`（producing= `task_slots` slot_type='output' 的 task；consuming= input；列含 `is_canonical`）
  - `show_field(out_dir: Path, field_ref: str, defaults: ProjectDefaults) -> dict` → `{"field": {"field": field_key, "table_id", "column", "data_type", "description", "description_source", "is_canonical"}, "conflicts": [...]}`（conflicts 匹配 table_id/column_name 或 canonical_field == field_key）
  - `lineage_field(out_dir: Path, field_ref: str, defaults: ProjectDefaults, *, up: int = 1, down: int = 1) -> dict` → `{"root": field_key, "upstream": [edge...], "downstream": [edge...]}`，edge = `{"from_field","to_field","task_id","task_name","expression","expr_description","description_source","source","verification","hop"}`
  - `lineage_table(out_dir: Path, table_ref: str, defaults: ProjectDefaults, *, up: int = 1, down: int = 1) -> dict` → `{"root": table_id, "upstream": [edge...], "downstream": [edge...]}`，edge 含 `from_table_id/to_table_id/task_id/task_name/hop/source/verification`
  - `show_task(out_dir: Path, task_id: str) -> dict` → `{"task": {...}, "input_slots": [...], "output_slots": [...], "deps": [...]}`（slots 含 table_id/upstream_task_id/is_intermediate；deps 含上游/下游 `TaskDepRow`）
  - `task_deps(out_dir: Path, task_id: str, *, up: int = 1, down: int = 1, direction: str = "both") -> dict` → `{"root": task_id, "upstream": [dep edge + hop], "downstream": [...]}`
  - CLI 命令（全部 `--json` 输出 JSON；否则简洁文本）：`table show TABLE`、`field show FIELD`、`lineage table TABLE [--up N --down N]`、`lineage field FIELD [--up N --down N]`、`task show TASK_ID`、`task deps TASK_ID [--up N --down N]`。

- [ ] **Step 1: 写失败测试** `tests/test_query.py`

```python
import sqlite3, pytest
from rockdata.config import load_config
from rockdata.build import build
from rockdata.ids import normalize_table_id
from rockdata.query import (QueryError, lineage_field, lineage_table, show_field, show_table, show_task, task_deps)
from tests.test_build import _make_project

def _built(tmp_path):
    cfg = _make_project(tmp_path); build(cfg); return cfg

def test_table_field_and_lineage_queries(tmp_path):
    cfg = _built(tmp_path)
    t = show_table(cfg.output_dir, "dwd.a", cfg.defaults)
    assert [c["column_name"] for c in t["columns"]] == ["id", "amt"]
    assert t["producing_tasks"][0]["task_id"] == "t1"
    assert show_table(cfg.output_dir, "dws.c", cfg.defaults)["consuming_tasks"] == []
    f = show_field(cfg.output_dir, "dwd.a.amt", cfg.defaults)
    assert f["field"]["field"].endswith("dwd.a.amt") and f["field"]["table_id"].endswith("dwd.a")
    lf = lineage_field(cfg.output_dir, "dws.c.total", cfg.defaults, up=3, down=0)
    ups = {(e["from_field"], e["to_field"], e["task_id"]) for e in lf["upstream"]}
    assert any(x[1].endswith("dws.c.total") and "SUM" in next(e["expression"] for e in lf["upstream"] if e["to_field"] == x[1]) for x in ups)
    assert lf["downstream"] == []
    lt = lineage_table(cfg.output_dir, "dwd.a", cfg.defaults, up=1, down=1)
    assert any(e["from_table_id"].endswith("ods.b") and e["to_table_id"].endswith("dwd.a") for e in lt["upstream"])
    assert any(e["to_table_id"].endswith("dws.c") for e in lt["downstream"])

def test_task_show_and_deps(tmp_path):
    cfg = _built(tmp_path)
    ts = show_task(cfg.output_dir, "t2")
    assert ts["input_slots"][0]["table_id"].endswith("dwd.a")
    assert ts["input_slots"][0]["upstream_task_id"] == "t1"
    assert ts["output_slots"][0]["table_id"].endswith("dws.c")
    td = task_deps(cfg.output_dir, "t2", up=2, down=0)
    assert td["upstream"][0]["from_task_id"] == "t1" and td["upstream"][0]["dep_type"] == "both"

def test_cycle_traversal_terminates_and_not_found_errors(tmp_path):
    cfg = _built(tmp_path)
    c = sqlite3.connect(cfg.output_dir / "rockdata.db")
    c.execute("insert into task_deps values ('t2','t1','data') ON CONFLICT DO NOTHING")  # make cycle t1<->t2
    c.execute("insert into column_lineage(from_table_id,from_column,to_table_id,to_column,task_id,expression) values ('spark_catalog.spark_catalog.dws.c','total','spark_catalog.spark_catalog.dwd.a','amt','t2','x')")
    c.commit(); c.close()
    td = task_deps(cfg.output_dir, "t1", up=10, down=10)
    assert len(td["upstream"]) <= 4 and len(td["downstream"]) <= 4
    lf = lineage_field(cfg.output_dir, "dwd.a.amt", cfg.defaults, up=10, down=10)
    assert lf["upstream"] and lf["downstream"]
    with pytest.raises(QueryError):
        show_table(cfg.output_dir, "nope.missing", cfg.defaults)
    with pytest.raises(QueryError):
        show_task(cfg.output_dir, "missing-task")
```

- [ ] **Step 2: 运行失败测试** `uv run pytest tests/test_query.py -q` — Expected: FAIL

- [ ] **Step 3: 实现 `query.py` 与 CLI 子命令**

- 只读连接：`sqlite3.connect(f"file:{out_dir / 'rockdata.db'}?mode=ro", uri=True)`；统一设置 `row_factory=sqlite3.Row`。
- 表/字段引用用 `normalize_table_id` / `parse_field_ref` 规范化后查 `tables`/`columns`；不存在抛 `QueryError(f"table not found: {table_id}")` / `field not found`。单段或 >4 段引用由 `InvalidTableId` 转 `QueryError` 包装给 CLI 清晰错误（CLI 捕 `QueryError` 用 `click.ClickException` 退出码 1）。
- 血缘遍历：BFS/DFS 用 `visited` 集合，起点即在 visited；`up` 沿 to→from（field）或 to_table→from_table（table），`down` 反向，最多展开 `up`/`down` 跳；`hop` 为从根起的跳数；`up=0`/`down=0` 不遍历。边按 `(hop, from, to, task_id)` 排序。字段 lineage join `tasks` 取 task_name；只返回的边仍都是解析血缘（`source='parsed'`）。
- `task_deps`：BFS 沿 `task_deps`；`direction` 为 `"up"|"down"|"both"`；up 展开 `to_task_id == current -> from_task_id`，down 反之；`up=0` 不展开 up；节点集 visited 防环；结果含已访问去重边。
- CLI 用 click group `lineage`、`table`、`field`、`task` 嵌套子命令；`--json` 用 `json.dumps(..., ensure_ascii=False, indent=2, default=str)`。`tests/test_cli_queries.py` 用 `click.testing.CliRunner` 调用 `rockdata --help` 与 `table show dwd.a --json`（用 `_make_project` 的 tmp_path，cwd 切到 tmp）验证 JSON 输出与退出码。

- [ ] **Step 4: 运行通过并提交**
Run: `uv run pytest tests/test_query.py tests/test_cli_queries.py -q` — Expected: PASS
```bash
git add src/rockdata/query.py src/rockdata/cli.py tests/test_query.py tests/test_cli_queries.py
git commit -m "feat: domain query API and CLI for tables, fields, lineage and tasks"
```

---

### Task 12: `mdl join` 与只读 `sql` 逃生口

**Files:**
- Modify: `src/rockdata/query.py`, `src/rockdata/cli.py`
- Create/Modify tests: `tests/test_query_mdl_sql.py`

**Interfaces:**
- Consumes: `write_effective_mdl` 产物 `out_dir/mdl/effective/relationships.yml`、`normalize_table_id`、`model_name`、SQLite 视图
- Produces:
  - `mdl_joins(out_dir: Path, table_a: str, table_b: str, defaults: ProjectDefaults) -> dict` → `{"models": [ma, mb], "relationships": [{"name","models","join_type","condition"}]}`
  - `sql_query(out_dir: Path, sql_text: str, limit: int = 1000) -> list[dict]`
  - CLI：`rockdata mdl join TABLE_A TABLE_B [--json]`；`rockdata sql "SQL" [--json]`。

- [ ] **Step 1: 写失败测试** `tests/test_query_mdl_sql.py`

```python
import pytest
from rockdata.build import build
from rockdata.query import QueryError, mdl_joins, sql_query
from tests.test_build import _make_project

def test_mdl_join_and_short_table_error(tmp_path):
    cfg = _make_project(tmp_path)
    ov = cfg.output_dir / "mdl" / "overlay"; ov.mkdir(parents=True, exist_ok=True)
    (ov / "relationships.yaml").write_text('''relationships:
  - name: a_c
    models: [dwd__a, dws__c]
    join_type: MANY_TO_ONE
    condition: dwd__a.id = dws__c.id
''', encoding="utf-8")
    build(cfg)
    res = mdl_joins(cfg.output_dir, "dwd.a", "dws.c", cfg.defaults)
    assert res["models"] == ["dwd__a", "dws__c"] and res["relationships"][0]["name"] == "a_c"
    assert mdl_joins(cfg.output_dir, "dws.c", "dwd.a", cfg.defaults)["relationships"][0]["condition"] == "dwd__a.id = dws__c.id"
    # ods.b has no metadata columns -> no Wren model
    with pytest.raises(QueryError):
        mdl_joins(cfg.output_dir, "ods.b", "dwd.a", cfg.defaults)

def test_sql_escape_hatch_read_only_validation(tmp_path):
    cfg = _make_project(tmp_path); build(cfg)
    rows = sql_query(cfg.output_dir, "SELECT * FROM v_table_lineage", limit=10)
    assert rows and "from_table_id" in rows[0]
    rows2 = sql_query(cfg.output_dir, "WITH x AS (SELECT 1 AS n) SELECT n FROM x")
    assert rows2 == [{"n": 1}]
    for bad in ["DELETE FROM tasks", "ATTACH DATABASE 'x.db' AS x", "SELECT 1; SELECT 2", "PRAGMA table_info(tasks)"]:
        with pytest.raises(QueryError):
            sql_query(cfg.output_dir, bad)
```

- [ ] **Step 2: 运行失败测试** `uv run pytest tests/test_query_mdl_sql.py -q` — Expected: FAIL

- [ ] **Step 3: 实现并接入 CLI**

- `mdl_joins`：两表规范化为 TableId→model_name；读 `out_dir/mdl/effective/relationships.yml`（不存在则空列表）；若任一 model 名不在 `out_dir/mdl/effective/models/` 目录中抛 `QueryError(f"table has no Wren model (missing column metadata): {table_id}")`；过滤 unordered models 对等于 {ma, mb} 的 relationship，按 name 排序。CLI 输出。
- `sql_query`：用 sqlglot 解析单条语句（`sqlglot.parse` 长度必须为 1）且根节点为 `exp.Select`/`exp.Union`/`exp.Subquery`（WITH 包在 Select 内）或等价只读查询；文本层面拒绝多语句与关键字 `insert|update|delete|drop|alter|create|attach|detach|pragma|vacuum|replace|reindex`（大小写不敏感，词边界）；以 `file:{db}?mode=ro` 只读 URI 连接，`limit` 通过 `fetchmany(limit + 1)` 后在 Python 截断到 `limit`；返回 `[dict(row)]`。非只读或解析失败抛 `QueryError`。CLI `sql` 命令（参数 `SQL`，`--limit`）。

- [ ] **Step 4: 运行通过并提交**
Run: `uv run pytest tests/test_query_mdl_sql.py -q` — Expected: PASS
```bash
git add src/rockdata/query.py src/rockdata/cli.py tests/test_query_mdl_sql.py
git commit -m "feat: mdl join query and read-only SQL escape hatch"
```

---

### Task 13: 报告与自包含 HTML 力导向可视化

**Files:**
- Create: `src/rockdata/report.py`, `tests/test_report.py`
- Modify: `src/rockdata/build.py`

**Interfaces:**
- Consumes: SQLite 只读查询
- Produces:
  - `write_reports(out_dir: Path) -> tuple[Path, Path]` 写出 `out_dir/"report.html"` 与 `out_dir/"report.md"`，返回 `(html_path, md_path)`；build 末尾调用。
  - HTML 结构约束：顶部 tab（`任务依赖图`、`表/字段血缘图`、`报告`）；内嵌 `window.ROCKDATA = {...}` JSON 含 `tasks, task_deps, tables, columns, table_lineage, column_lineage, conflicts, unparsed`；自包含 vanilla JS + `<canvas>` 实现力导向布局、节点拖拽、点击右侧详情面板、搜索框；无任何外链 `src=`/`href=` 到 http(s)。

- [ ] **Step 1: 写失败测试** `tests/test_report.py`

```python
import sqlite3
from rockdata.build import build
from tests.test_build import _make_project

def test_html_and_markdown_report(tmp_path):
    cfg = _make_project(tmp_path); build(cfg)
    out = cfg.output_dir
    c = sqlite3.connect(out / "rockdata.db"); c.row_factory = sqlite3.Row
    html = (out / "report.html").read_text(encoding="utf-8")
    assert all(x in html for x in ["任务依赖图", "表/字段血缘图", "报告", "window.ROCKDATA", "<canvas"])
    assert 'src="http' not in html and 'href="http' not in html
    assert "ods.b" in html and "dws.c" in html and "t1" in html
    md = (out / "report.md").read_text(encoding="utf-8")
    assert "任务" in md and "表" in md and "dws.c" in md
    # missing metadata table ods.b appears in report as missing metadata
    assert "缺元数据" in html and "ods.b" in html
```

- [ ] **Step 2: 运行失败测试** `uv run pytest tests/test_report.py -q` — Expected: FAIL

- [ ] **Step 3: 实现 `report.py` 并接入 build**

- 从 db 读取全部图数据 + 统计：task/table/column/edge 数；关键节点（table 度数 top 10、task 度数 top 10）；孤立表（无 table_lineage 且无 task_slots 引用）；缺元数据表（`tables` 中无 `columns.data_type != ''` 的行）；`unparsed_sql` 列表；`conflicts` 列表（含 canonical_field）。HTML 的 `<script>` 内嵌 JSON 用 `json.dumps(...).replace("</", "<\\/")`；`report.md` 用标题/表格列出统计、关键节点、缺元数据表、未解析 SQL、冲突列表。
- HTML `<style>` 内联，`<script>` 内联实现：tab 切换；canvas 力导向（斥力/弹簧/阻尼迭代，requestAnimationFrame）；点击节点设置详情面板；搜索框按 name 高亮/过滤；两个视图分别渲染 tasks+task_deps 与 tables+columns+table_lineage+column_lineage（表节点与字段节点用不同颜色，字段节点 key 用 `table_id#col`）；报告 tab 列出统计/缺元数据/未解析/冲突。
- build 修改：在 SQLite/MDL/搜索全部完成后调用 `write_reports(out_dir)`。

- [ ] **Step 4: 运行通过并提交**
Run: `uv run pytest tests/test_report.py -q` — Expected: PASS
```bash
git add src/rockdata/report.py src/rockdata/build.py tests/test_report.py
git commit -m "feat: self-contained HTML force-directed report and markdown report"
```

---

### Task 14: 图库导出（Neo4j Cypher + 通用 JSON）

**Files:**
- Create: `src/rockdata/export.py`, `tests/test_export.py`
- Modify: `src/rockdata/cli.py`

**Interfaces:**
- Consumes: SQLite 只读查询
- Produces:
  - `export_json(out_dir: Path) -> Path` 写 `out_dir/"exports"/"graph.json"`，键：`tasks, task_slots, task_deps, tables, columns, table_lineage, column_lineage, conflicts, unparsed_sql`
  - `export_cypher(out_dir: Path) -> list[Path]` 写 `out_dir/"exports"/"neo4j_tasks.cypher"`、`out_dir/"exports"/"neo4j_lineage.cypher"`
  - CLI：`rockdata export [--format cypher|json|all] [--json]`（默认 `all`；`--json` 打印导出的文件路径）。

- [ ] **Step 1: 写失败测试** `tests/test_export.py`

```python
import json
from rockdata.build import build
from rockdata.export import export_cypher, export_json
from tests.test_build import _make_project

def test_exports_json_and_cypher(tmp_path):
    cfg = _make_project(tmp_path); build(cfg)
    # inject a quote to verify escaping
    json_path = export_json(cfg.output_dir)
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert {"tasks","task_deps","tables","columns","table_lineage","column_lineage"} <= set(data)
    assert any(t["task_id"] == "t1" for t in data["tasks"])
    paths = export_cypher(cfg.output_dir)
    names = {p.name for p in paths}
    assert {"neo4j_tasks.cypher", "neo4j_lineage.cypher"} <= names
    tasks_cy = (cfg.output_dir / "exports" / "neo4j_tasks.cypher").read_text(encoding="utf-8")
    assert "MERGE (t:Task" in tasks_cy and "TASK_DEPENDS" in tasks_cy and "'t1'" in tasks_cy
    lin_cy = (cfg.output_dir / "exports" / "neo4j_lineage.cypher").read_text(encoding="utf-8")
    assert "MERGE (t:Table" in lin_cy and "COLUMN_LINEAGE" in lin_cy and "TABLE_LINEAGE" in lin_cy
```

- [ ] **Step 2: 运行失败测试** `uv run pytest tests/test_export.py -q` — Expected: FAIL

- [ ] **Step 3: 实现 `export.py` 与 CLI**

Cypher 转义：单引号 `'` → `\'`，反斜杠 `\` → `\\`，换行 `\n` → `\\n`。`neo4j_tasks.cypher` 用 `MERGE (t:Task {task_id: '...'}) SET t.name=...` 与 `MATCH (a:Task {task_id:'x'}), (b:Task {task_id:'y'}) MERGE (a)-[:TASK_DEPENDS {dep_type:'both'}]->(b);`；`neo4j_lineage.cypher` 用 `:Table`/`:Column` 节点（Column key 用 `field_key` 属性）与 `TABLE_LINEAGE`、`COLUMN_LINEAGE`（带 expression/task_id）关系。`export_json` 查询各表转 list[dict]。CLI `export` 命令按 format 分发，打印路径。

- [ ] **Step 4: 运行通过并提交**
Run: `uv run pytest tests/test_export.py -q` — Expected: PASS
```bash
git add src/rockdata/export.py src/rockdata/cli.py tests/test_export.py
git commit -m "feat: Neo4j Cypher and JSON graph exports"
```

---

### Task 15: 单一 rockdata Skill、README 与端到端验收

**Files:**
- Create: `skills/rockdata/SKILL.md`, `README.md`, `tests/test_e2e.py`
- Modify: `tests/__init__.py`（若尚未存在，空文件）

**Interfaces:**
- Consumes: 全部 CLI 命令
- Produces: `skills/rockdata/SKILL.md`（frontmatter `name: rockdata` + 触发描述；工作流：检查 `rockdata-out/rockdata.db` 存在且新鲜否则 `rockdata build`；查询速查表覆盖五个目标；语义补全流程只对 `semantic pending --tables <pattern>` 指定表写 overlay（semantic.yaml / canonical.yaml / relationships.yaml）后重建；`sql` 逃生口说明；输出预算/`--json` 提示）。README：安装（`uv sync`）、配置示例、`rockdata build`、技能安装（复制/软链 `skills/rockdata` 到 `~/.claude/skills/rockdata`）、命令列表与视图名。

- [ ] **Step 1: 写端到端失败测试** `tests/test_e2e.py`

```python
import json, subprocess, sys
from pathlib import Path
from rockdata.build import build
from rockdata.config import load_config
from rockdata.query import lineage_field, mdl_joins, show_field, show_table, show_task
from tests.test_build import _make_project

def test_end_to_end_five_goals(tmp_path):
    cfg = _make_project(tmp_path)
    # overlay: semantic + canonical + join conflict
    ov = cfg.output_dir / "mdl" / "overlay"; ov.mkdir(parents=True, exist_ok=True)
    (ov / "semantic.yaml").write_text("tables:\n  dws.c:\n    description: 汇总表\n    source: human\n    columns:\n      total: {description: 总金额, source: llm}\n", encoding="utf-8")
    (ov / "canonical.yaml").write_text("canonical_fields:\n  - field: dwd.a.amt\n    aliases: [dws.c.total]\n    reason: 金额标准\n", encoding="utf-8")
    (ov / "relationships.yaml").write_text("relationships:\n  - name: a_c\n    models: [dwd__a, dws__c]\n    join_type: MANY_TO_ONE\n    condition: dwd__a.id = dws__c.id\n", encoding="utf-8")
    build(cfg)
    out = cfg.output_dir
    md = (out / "report.html").read_text(encoding="utf-8")
    assert "任务依赖图" in md and "表/字段血缘图" in md and "报告" in md
    # goal 1+5: task deps & task tables
    ts = show_task(out, "t2")
    assert ts["input_slots"][0]["table_id"].endswith("dwd.a") and ts["output_slots"][0]["table_id"].endswith("dws.c")
    # goal 2: MDL & join
    mdl = mdl_joins(out, "dwd.a", "dws.c", cfg.defaults)
    assert mdl["relationships"][0]["name"] == "a_c"
    assert (out / "mdl" / "generated" / "wren_project.yml").exists()
    # goal 3: canonical + conflict
    f = show_field(out, "dws.c.total", cfg.defaults)
    assert any(c["kind"] == "non_canonical" and c["canonical_field"].endswith("dwd.a.amt") for c in f["conflicts"])
    # goal 4: lineage with processing description/expr
    lf = lineage_field(out, "dws.c.total", cfg.defaults, up=3, down=0)
    assert lf["upstream"] and any("SUM" in e["expression"] for e in lf["upstream"])
    # CLI smoke
    r = subprocess.run([sys.executable, "-m", "rockdata.cli", "search", "dws", "--json"], cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0 and "dws.c" in r.stdout
    skill = (Path(__file__).resolve().parents[1] / "skills" / "rockdata" / "SKILL.md").read_text(encoding="utf-8")
    for needle in ["rockdata build", "rockdata search", "rockdata lineage field", "rockdata task show", "rockdata task deps", "rockdata mdl join", "rockdata semantic pending --tables", "rockdata conflict list", "rockdata sql"]:
        assert needle in skill
```

- [ ] **Step 2: 运行失败测试** `uv run pytest tests/test_e2e.py -q` — Expected: FAIL（缺 SKILL.md / `python -m rockdata.cli` 入口）

- [ ] **Step 3: 实现 Skill、README 与 `__main__` 入口**

- 在 `src/rockdata/cli.py` 末尾加 `if __name__ == "__main__": main()`（使 `python -m rockdata.cli` 可运行；子命令 `search` 等已存在）。
- `skills/rockdata/SKILL.md` 包含 frontmatter（`name: rockdata`、`description` 触发词：数仓、血缘、表含义、字段标准、任务依赖、join、Wren MDL 等），正文含：
  - 判断产物：若 `rockdata-out/rockdata.db` 不存在或源/配置比产物新 → 先 `rockdata build`（可加 `--force`）。
  - 速查表（每条写明用途与示例命令）：`rockdata search "关键词" --json`；`rockdata table show <表> --json`；`rockdata field show <表.字段> --json`；`rockdata lineage field <表.字段> --up 3 --down 0 --json`（来源+加工表达式/说明）；`rockdata lineage table <表> --up 1 --down 1`；`rockdata task show <task_id> --json`（来源表/产出表）；`rockdata task deps <task_id> --up 2 --down 2 --json`；`rockdata mdl join <表A> <表B> --json`；`rockdata conflict list --json`；`rockdata sql "SELECT ... FROM v_field_lineage"`（只读逃生口）。
  - 语义补全流程：严格只对用户指定表运行 `rockdata semantic pending --tables <pattern> --json` → 读待补清单与相关 SQL/血缘 → 写 `rockdata-out/mdl/overlay/semantic.yaml`（来源 `llm`）、`canonical.yaml`、`relationships.yaml` → `rockdata build` → `rockdata conflict list` 检查。
  - 说明四段式表标识与缩写接受规则。
- `README.md` 写上述安装/使用说明。

- [ ] **Step 4: 全量测试通过并提交**

Run: `uv run pytest -q` — Expected: 全部 PASS（含 Task 1-15 所有测试）
```bash
git add skills/rockdata/SKILL.md README.md src/rockdata/cli.py tests/test_e2e.py tests/__init__.py
git commit -m "feat: rockdata skill, README and end-to-end acceptance test"
```

---

## Self-Review Notes

- **Spec coverage**：DESIGN.md 的定位/五目标对应 Task 1-15；三存储分离（Task 5-7）；四段式标识与槽位/中间表（Task 1、6）；任务依赖双类型（Task 6）；MDL generated/overlay/effective 与 Wren v5 布局（Task 7）；标准字段/冲突（Task 8）；只对指定表补语义（Task 9）；FTS5 搜索（Task 10）；血缘/任务/表查询（Task 11）；join 与只读 sql（Task 12）；HTML 两视图+报告、Cypher/JSON 导出（Task 13、14）；单 Skill（Task 15）。未包含（按设计后置）：实际血缘 adapter 与印证命令、调度平台/库元数据直连 adapter、FalkorDB/GraphML、版本快照。
- **类型一致性**：`TableId` / `SlotRow` / `TaskDepRow` / `TableRow` / `ColumnRow` / `TableLineageRow` / `ColumnLineageRow` / `ConflictRow` / `UnparsedRow` / `SearchDoc` 定义在 Task 1-5，后续任务引用同名同字段；`BuildResult` 字段在 Task 6 定义、Task 8 填充 conflicts/models；`EffectiveMdl` 在 Task 7 定义并在 Task 12 通过 `relationships.yml` 文件消费。
- **已知默认取舍**：MDL model 只为有 metadata 列的表生成；overlay 关系使用 model 名与 Wren condition 语法；`tests/__init__.py` 在 Task 1 创建，后续测试可从 `tests.test_build` 复用 `_make_project`。
