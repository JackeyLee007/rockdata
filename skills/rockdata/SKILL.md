---
name: rockdata
description: >-
  本地数仓知识图谱查询工具（rockdata CLI）。当用户问及数仓/数据仓库相关问题时使用：
  表的含义与字段含义、字段标准/标准字段、字段同义与冲突、血缘（字段级/表级、来源表、
  加工逻辑/加工口径）、任务依赖（调度依赖、数据依赖、任务的输入输出表）、join 条件与
  Wren MDL、搜索数仓对象，或提到 rockdata、rockdata-out、语义补全/语义覆盖层时触发。
  只读查询优先，语义补全仅针对用户指定的表。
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

## 2. 查询速查表（按五类目标）

| 目标 | 命令 |
| --- | --- |
| 找对象（表/字段/任务/模型） | `rockdata search "关键词" --json`（FTS5 全文 + 名称，短词自动回退名称检索；`--limit N` 控制条数） |
| 表含义与字段清单 | `rockdata table show <表> --json`（描述、列、产出/消费该表的任务） |
| 同步 DLF 表元数据 | `rockdata table sync-metadata <表> --json`（需已配置 aliyun CLI；默认拉取数据地图后增量 build；`--dry-run` 预览，`--no-build` 只写文件） |
| 字段含义、标准字段与冲突 | `rockdata field show <表.字段> --json`（描述、来源、是否 canonical、冲突列表） |
| 字段级血缘（来源+加工口径） | `rockdata lineage field <表.字段> --up 3 --down 0 --json`（上游边含 `expression` 与 `expr_description`）；查下游改 `--down 3 --up 0` |
| 表级血缘 | `rockdata lineage table <表> --up 1 --down 1 --json` |
| 任务来源表/产出表 | `rockdata task show <task_id> --json`（input_slots / output_slots，含上游任务与中间表标记） |
| 任务依赖遍历 | `rockdata task deps <task_id> --up 2 --down 2 --json`（`--direction up|down|both`，边含调度/数据依赖类型） |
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
- **任务来源/产出**：`rockdata task show <task_id> --json` 的 `input_slots` /
  `output_slots` 即输入/输出表（含 `upstream_task_id`）；`is_intermediate` 标记中间表
  （中间表不占槽位）。依赖遍历用 `rockdata task deps`。
- **join**：`rockdata mdl join <表A> <表B> --json` 返回两表对应 MDL model 间的
  relationships（`join_type`、`condition`）。没有结果说明覆盖层还没写这对关系。
- **SQL 逃生口**（只读 SELECT，速查表不够用时）：
  `rockdata sql "SELECT * FROM v_fields WHERE column_name='amt' LIMIT 50" --json`。
  可用视图：`v_tables`、`v_fields`、`v_table_lineage`、`v_field_lineage`、`v_tasks`、
  `v_task_slots`、`v_task_deps`、`v_conflicts`。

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
