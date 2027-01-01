---
name: rockdata
description: >-
  本地数仓知识图谱查询工具（rockdata CLI）。当用户问及数仓/数据仓库相关问题时使用：
  表的含义与字段含义、字段标准/标准字段、字段同义与冲突、血缘（字段级/表级、来源表、
  加工逻辑/加工口径）、指标知识库（指标检索、指标口径、指标来源表/字段、指标 SQL 构建）、
  任务依赖（调度依赖、数据依赖、任务的输入输出表）、join 条件与 Wren MDL、搜索数仓对象，
  或提到 rockdata、rockdata-out、语义补全/语义覆盖层时触发。只读查询优先，语义补全仅针对用户指定的表。
---

# rockdata：数仓知识图谱 Skill

`rockdata` 是一个纯本地 CLI（SQLite 快照 + MDL 文件），把 DataWorks 导出的调度任务和
文本元数据解析成"任务图 / 血缘图 / 语义层"三份逻辑分离的存储，供 Agent 用少量结构化
查询代替大量 grep 和读 SQL。

## 0. 表标识规则（先读这个）

- 表的完整标识是**四段式**：`datasource.catalog.schema.table`，全部小写。
- 命令里可以写缩写：2 段 = `schema.table`，3 段 = `catalog.schema.table`，缺省部分用
  项目配置里的 `project.default_datasource / default_catalog / default_schema` 补齐。
- 字段引用 = 表标识（可用缩写）+ `.` + 列名，如 `dws.c.total`。
- 全部命令支持 `--config rockdata.config.yaml`（默认值，通常省略）。**解析输出一律加
  `--json`**，用 JSON 而不是人类可读文本做后续处理。

## 1. 先判断产物是否可用

查询前检查 `rockdata-out/rockdata.db`（产物目录来自配置 `output_dir`，默认 `rockdata-out`）：

- 文件不存在 → 先运行 `rockdata build --json`。
- 源文件（dataworks_dirs / metadata_files）或 `rockdata.config.yaml` 比产物新，或查询
  报 "snapshot not found" → 重新运行 `rockdata build --json`（增量缓存同时校验任务 SQL、
  元数据字段、默认表前缀和 SQL dialect；任一解析输入变化都会自动重解析）。
- 结果看起来陈旧/不一致时可用 `rockdata build --force --json` 全量重建。
- 构建后检查 JSON 的 `warnings`，并在非零时查看 `report.md` 的“构建警告”，不要把缺输入的
  不完整图谱当作完整结果回答。
- 产物已存在且新鲜 → 直接查询，不要重建。
- 指标查询前：若 `rockdata.db` 没有 `metrics` 表数据或 metrics CSV / `mdl/overlay/metrics.yaml`
  更新，运行 `rockdata metric import --json`（专用导入，不跑 build；会自动刷新 report.html）。

## 2. 查询速查表（按六类目标）

| 目标 | 命令 |
| --- | --- |
| 找对象（表/字段/任务/模型） | `rockdata search "关键词" --json`（FTS5 全文 + 名称，短词自动回退名称检索；`--limit N` 控制条数） |
| 表含义与字段清单 | `rockdata table show <表> --json`（描述、列、产出/消费该表的任务） |
| 同步 DLF 表元数据 | `rockdata table sync-metadata <表> --json`（需已配置 aliyun CLI；默认拉取数据地图后增量 build；`--dry-run` 预览，`--no-build` 只写文件） |
| 字段含义、标准字段与冲突 | `rockdata field show <表.字段> --json`（描述、来源、是否 canonical、冲突列表） |
| 字段级血缘（来源+加工口径） | `rockdata lineage field <表.字段> --up 3 --down 0 --json`（上游边含 `expression` 与 `expr_description`）；查下游改 `--down 3 --up 0` |
| 表级血缘 | `rockdata lineage table <表> --up 1 --down 1 --json` |
| 任务来源表/产出表 | `rockdata task show <task_id> --json`（input_slots / output_slots，含上游任务与中间表标记，以及 description/owner/cron/script_id/project_id 等同步展示字段） |
| 同步任务定义 | `rockdata task sync <id> [--down N] [--max-tasks N] [--workers N] [--dry-run] [--no-build] [--project-id ID] [--file-id ID] --json`（id 以 2 开头视为发布后的周期任务 self id，调 `get-task --id`；其余（含 5 开头 node id）调 `get-node --id`；project id 默认取配置 `project.dataworks_project_id`（默认 206597）；默认增量 build，`--no-build` 轻量更新任务/依赖/血缘与报告，`--dry-run` 只预览差异） |
| 任务依赖遍历 | `rockdata task deps <task_id> --up 2 --down 2 --json`（`--direction up|down|both`，边含调度/数据依赖类型） |
| 指标导入与检索 | `rockdata metric import --json`（读 `sources.metrics_files` + overlay，整表重建并刷新报告）；`rockdata metric search "<关键词>" --json`（FTS5 + 短词 LIKE，按指标编码聚合）；`rockdata metric show <指标编码> --json`（全部展开行 + 真实表/模型/字段解析）；`rockdata metric list [--l1] [--l2] [--type] [--source-table] [--limit] [--offset] --json`（展开行） |
| 表模型 MDL 字段语义 | `rockdata mdl show <表\|model> --json`（effective MDL 的字段类型/描述/主键 + 相关 relationships；表无模型时回退 snapshot 列） |
| 两表 join 条件 | `rockdata mdl join <表A> <表B> --json`（Wren MDL relationship：join_type + condition） |
| 语义冲突总览 | `rockdata conflict list --json`（可加 `--kind non_canonical` 等过滤） |
| 只读 SQL 逃生口 | `rockdata sql "SELECT ... FROM v_field_lineage LIMIT 20" --json` |

`--up/--down` 是跳数，控制输出预算：先小（1-3）再按需扩大；`search`/`sql` 用 `--limit`
防止刷屏。

## 3. 各目标怎么查（要点）

- **表/字段含义**：先 `rockdata search` 定位，再 `rockdata table show` /
  `rockdata field show`。字段语义来自三层：生成层（解析产物）→ 人工/LLM 覆盖层
  （overlay）→ effective。`description_source` 标明 `human` / `llm` / 解析来源。
- **字段级血缘与加工逻辑**：`rockdata lineage field <表.字段> --up 3 --down 0 --json`，
  每条上游边有 `expression`（如 `SUM(amt)`）和 `expr_description`（加工说明，若已补），
  以及产出该转换的任务。回答"这个指标怎么算出来的"沿 upstream 递归拼出口径链。
- **任务同步**：任务定义默认来自 DataWorks 导出目录；可用 `rockdata task sync <task_id> --json` 从 DataWorks 拉取完整定义（SQL/名称/描述/owner/cron/依赖等，写入 `out_dir/synced-tasks/`，build 合并覆盖本地）。任务既可用 node id（schedule.json 的 id，走 get-node）也可用发布后的周期任务 self id（以 2 开头，走 get-task，并从任务输出中解析出 node id）；不调用 list-nodes、不使用本地 ID 映射；会按本地依赖图递推同步下游任务，未知节点 ID 自动拉取加入；`--no-build` 只更新受影响任务的血缘/槽位/依赖与报告，MDL/conflicts/search 索引需后续 `rockdata build`。
- **任务来源/产出**：`rockdata task show <task_id> --json` 的 `input_slots` /
  `output_slots` 即输入/输出表（含 `upstream_task_id`）；`is_intermediate` 标记中间表
  （中间表不占槽位）。依赖遍历用 `rockdata task deps`。
- **join**：`rockdata mdl join <表A> <表B> --json` 返回两表对应 MDL model 间的
  relationships（`join_type`、`condition`）。没有结果说明覆盖层还没写这对关系。
- **SQL 逃生口**（只读 SELECT，速查表不够用时）：
  `rockdata sql "SELECT * FROM v_fields WHERE column_name='amt' LIMIT 50" --json`。
  可用视图：`v_tables`、`v_fields`、`v_table_lineage`、`v_field_lineage`、`v_tasks`、
  `v_task_slots`、`v_task_deps`、`v_conflicts`。

## 3.5 指标 → SQL 工作流

用户用业务口径提出统计需求（例：“统计华东区店铺本月的销售额”）时：

1. `rockdata metric search "销售额" --json` —— 模糊匹配指标编码、名称、定义、计算逻辑、
   来源库表/字段；结果按指标编码聚合，含 `metric_code`、`name`、`score`、`matched_fields`、
   `snippet`、`source_tables`、`source_fields`。多候选时向用户确认选哪个指标。
2. `rockdata metric show <metric_code> --json` —— 取指标定义、计算逻辑、取数逻辑、指标类型、
   单位，以及该编码下全部展开行（`rows[].source_table/source_field` + `resolution`：
   `resolved` / `ambiguous` / `unresolved`，候选 4 段 `table_id`、MDL `model_name`、
   `field_exists`）。优先选 `resolved` 行；`ambiguous` 让用户确认候选表；`unresolved`
   继续用 `rockdata search <表名>` 人工定位。
3. `rockdata mdl show <table_id 或 model_name> --json` —— 取该表模型全部字段
   （`name`、`type`、`description`、`is_primary_key`）及相关 relationships（如维度表 join）。
   需要更多字段语义时可再用 `rockdata table show` / `rockdata field show`。
4. 用**字段名 + 类型 + 描述**做语义判断，不要写死字段名：
   - 日期/时间字段：如 `dt`、`stat_date`、`period_sdate`、描述含“日期/时间/账期”；
     根据用户时间表达（“本月”= 当前自然月首日到月末/今日）生成过滤条件；
   - 地区/组织字段：如 `region_name`、`area`、`province`、`org_lno`、描述含“大区/区域/省区/机构”；
     根据用户筛选值生成过滤条件；
   - 找不到对应字段或语义不确定时先向用户确认，不要臆造字段。
5. 聚合/度量表达式由 Agent 根据 `metric_type`（原子/派生/复合指标）、指标定义/计算逻辑、
   来源字段类型与字段描述推导（如 `SUM(sal_amt)`、`COUNT(DISTINCT ...)`、比率等）；
   **口径不明确时必须先问用户**，不要凭空假设。
6. 按 Spark SQL 组织查询：从来源表 `SELECT <聚合表达式> AS <指标名> FROM <表> WHERE <日期/地区过滤>`
   （多维统计加 `GROUP BY`）；拆分/复合指标按计算逻辑逐步组合。引用表使用
   `rockdata table show` / `mdl show` 返回的真实表标识（必要时按 `sql_dialect` 使用
   `schema.table` 形式）。
7. 输出 SQL 时说明：所用指标编码、来源表/字段、聚合口径、日期/地区字段的语义判断依据；
   若用了近似假设（如“本月”按自然月、`period_sdate` 为 `yyyyMMdd` 字符串格式）要明确写出。

示例（仅示意流程，字段名必须以 `mdl show` 的结果为准）：

```text
rockdata metric search "销售额" --json
  -> MM_0303_014 销售额（定义：发货口径的销售额）
rockdata metric show MM_0303_014 --json
  -> rows 中取 resolved 行：dws_pub.dws_fact_day_org_mem_sal / sal_amt
rockdata mdl show dlf.spark_catalog.dws_pub.dws_fact_day_org_mem_sal --json
  -> 字段含 sal_amt(销售额)、region_name(大区)、stat_date(统计日期)
  -> 语义匹配：region_name 过滤 '华东'，stat_date 过滤本月范围
  -> SELECT SUM(sal_amt) AS sales_amt
     FROM dlf.spark_catalog.dws_pub.dws_fact_day_org_mem_sal
     WHERE region_name = '华东'
       AND stat_date BETWEEN '2026-12-01' AND '2026-12-31';
```

## 4. 语义补全工作流（只对用户指定的表）

**重要：语义永不批量生成。** 只有当用户明确指定（"补一下 dws.c 的语义"、"这些表缺描述"）
时，才对指定的表做补全；绝不对全库所有表跑。

1. `rockdata semantic pending --tables <pattern> --json` —— 列出该 pattern（fnmatch，
   可对四段式 id、schema.table、catalog.schema.table 匹配，可重复 `--tables`）下缺
   描述/缺加工说明的表和字段清单。
2. 读 pending 表的相关 SQL 与血缘（`rockdata task show`、`rockdata lineage field`），
   理解口径。
3. 把结论写进覆盖层（只写 overlay，不改 generated）：
   - `rockdata-out/mdl/overlay/semantic.yaml`：表/列描述，来源写 `source: llm`；
   - `rockdata-out/mdl/overlay/canonical.yaml`：标准字段声明（`canonical_fields` +
     aliases + reason）；
   - `rockdata-out/mdl/overlay/relationships.yaml`：表间 join 关系（model 名用
     `schema__table` 形式，condition 用 Wren 语法）。
4. `rockdata build` 重建（增量；人工覆盖层不会被覆盖）。
5. `rockdata conflict list --json` 检查是否产生新的语义冲突（同义不同名、非标准字段等）。

标准字段由人工在 `canonical.yaml` 声明；冲突由规则信号 + 同义发现检出，LLM 只补语义，
不裁决标准。

## 5. 输出预算与习惯

- 每条命令先 `--json` + 小 `--limit` / 小跳数，确认方向后再扩大。
- 一次回答通常 2-4 条命令即可：`search` 定位 → 对应 `show` / `lineage` / `task` /
  `mdl join`。
- 需要给人看图谱时，`rockdata-out/report.html` 是自包含的力导向图报告（任务依赖图 +
  表/字段血缘图两个视图）；导出图库用 `rockdata export --format cypher|json|all`。
