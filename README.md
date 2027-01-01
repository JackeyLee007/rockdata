# rockdata-v2

本地数仓知识图谱：把 DataWorks 调度导出与文本元数据解析成 **任务图 / 血缘图 / 语义层（Wren MDL）/ 指标知识库**
四份逻辑分离的存储，装进一个本地 SQLite 快照 + MDL 文件目录，让 Vibe Coding 的 Agent 用
少量结构化查询（单一 `rockdata` CLI + 单一 Skill）代替大量 grep / 读 SQL。

定位与五个目标：

1. 快速搜索数仓对象（FTS5 全文 + 名称检索）
2. 生成 Wren MDL 兼容语义层（generated / overlay / effective 三层，人工与 LLM 语义可保护）
3. 字段标准（canonical）声明与语义冲突检测
4. 字段级血缘：来源表 + 加工表达式与口径说明
5. 任务依赖与任务的来源表/产出表（输入/输出槽位、中间表、调度+数据双依赖）

## 安装

要求 Python >= 3.11，使用 [uv](https://docs.astral.sh/uv/) 管理，全程本地、无网络调用：

```bash
uv sync          # 安装依赖与 dev 依赖（sqlglot / PyYAML / click / pytest）
uv run rockdata --help
```

## 配置

复制 `rockdata.config.example.yaml` 为 `rockdata.config.yaml` 并按项目修改：

```yaml
project:
  name: demo
  default_datasource: spark_catalog
  default_catalog: spark_catalog
  default_schema: default
  dataworks_project_id: 206597          # task sync 调 DataWorks API 的默认工作空间 ID

sources:
  dataworks_dirs: [./all-dw-tasks]      # DataWorks 导出目录（.schedule.json 等）
  metadata_files: [./metadata/ddl.sql]  # 文本元数据（DDL / information_schema 导出）
  metrics_files: [./metrics/指标清单.csv]  # 指标清单 CSV（可多个，可选）
  skip_path_parts: ["作废流程"]

output_dir: rockdata-out
sql_dialect: spark                      # spark / hive
wren_data_source: spark
logging:                                # 可选；以下为默认值
  level: INFO
  file: logs/rockdata.log               # 相对 output_dir
  console: true                         # 输出到 stderr
  # format: "%(asctime)s [%(levelname)s] %(name)s.%(funcName)s (%(filename)s:%(lineno)d) - %(message)s"
```

相对路径均相对配置文件所在目录解析。

日志默认写 stderr 与 `output_dir/logs/rockdata.log`，包含时间、级别、logger 名、
方法名与文件名行号；`build` 会逐任务记录任务名、任务 id、任务类型、工作流、
所在目录与解析/复用模式。可用 `build --log-level DEBUG`、`build --log-file PATH`
临时覆盖配置。并发解析日志会同时带上 `worker=T<n>` 线程标识。
多线程并发解析（`--workers > 1`，默认）时 console 只显示进度条，日志仅写入日志文件，
避免干扰进度原地刷新；`--workers 1` 时日志仍同时输出到 console。

## 构建

```bash
uv run rockdata build            # 增量：任务 SQL + 解析配置 + 任务所引用表的 schema 未变时复用缓存
uv run rockdata build --force    # 全量重建
uv run rockdata build --workers 10  # 并发解析线程数（默认 10，别名 --concurrency）
uv run rockdata build --json     # 机器可读计数、警告与产物路径
```

任务 SQL 默认用 10 个线程并发解析：待解析任务按连续分片尽量均分给各线程，
每个线程只处理自己分到的那部分；在 TTY console 上会原地动态刷新每个线程的进度
（`T1 [本线程当前序号/本线程分到的任务数] task=任务名`）。每完成一个任务都会立即
写入解析缓存与 `parse_progress` 检查点：构建中断后再次运行 `rockdata build` 会跳过
已完成任务，把剩余任务重新均分并从未完成的任务继续解析（`--force` 时忽略检查点全量重解析）。

元数据字段、默认表前缀或 `sql_dialect` 变化会自动使相关解析缓存失效。元数据/调度文件缺失或损坏时，
构建结果会包含警告，CLI 会逐条显示，HTML / Markdown 报告的“构建警告”章节也会记录。
DDL 元数据按语句拆分解析（兼容缺分号、字符串/注释内分号）：单条坏语句只跳过该表并以
`文件:行号: SQL parse error` 警告，不会丢弃同文件其他合法 CREATE TABLE。
`MERGE` / `UPDATE` / `DELETE` 会生成正确的目标表与表级血缘；当前 `MERGE` / `UPDATE` 的字段级转换
会明确标为未解析，而不会产生反向或不完整的字段血缘。

## 命令列表

所有命令接受 `--config rockdata.config.yaml`（默认值）与 `--json`（机器可读输出，
建议 Agent 一律加 `--json`）。

| 命令 | 用途 |
| --- | --- |
| `rockdata build [--force] [--workers N] [--log-level LEVEL] [--log-file PATH]` | 构建快照 |
| `rockdata search QUERY [--limit N]` | 全文/名称搜索表、字段、任务、模型 |
| `rockdata table show TABLE` | 表详情：描述、列、产出/消费任务 |
| `rockdata table sync-metadata TABLE [--dry-run] [--no-build]` | 通过 aliyun CLI 从数据地图同步单个 DLF 表元数据（默认增量重建） |
| `rockdata field show TABLE.COLUMN` | 字段详情：描述、来源、canonical、冲突 |
| `rockdata lineage table TABLE [--up N] [--down N]` | 表级血缘 |
| `rockdata lineage field TABLE.COLUMN [--up N] [--down N]` | 字段级血缘（表达式 + 口径说明） |
| `rockdata task show TASK_ID` | 任务输入/输出槽位、依赖与同步展示字段（description/owner/cron/script_id/project_id） |
| `rockdata task sync TASK_ID [--down N] [--max-tasks N] [--workers N] [--dry-run] [--no-build] [--project-id ID] [--file-id ID]` | 通过 aliyun CLI 从 DataWorks 拉取任务完整定义并递推同步下游任务（默认增量 build） |
| `rockdata task deps TASK_ID [--up N] [--down N] [--direction both\|up\|down]` | 任务依赖遍历 |
| `rockdata metric import [FILES...]` | 解析指标 CSV + `mdl/overlay/metrics.yaml`，整表重建 metrics/metrics_fts 并刷新报告 |
| `rockdata metric search QUERY [--limit N]` | 模糊检索指标（编码/名称/定义/计算逻辑/来源表字段，按编码聚合） |
| `rockdata metric show CODE` | 指标详情 + 全部来源表/字段展开行及真实表/MDL 模型解析 |
| `rockdata metric list [--l1] [--l2] [--type] [--source-table] [--limit] [--offset]` | 展开行列表（指标 × 表 × 字段） |
| `rockdata mdl show TABLE\|MODEL` | effective MDL 模型字段/描述/主键与相关 relationships |
| `rockdata mdl join TABLE_A TABLE_B` | 两表间的 Wren join 关系 |
| `rockdata conflict list [--kind KIND]` | 语义冲突列表 |
| `rockdata semantic pending --tables PATTERN [--tables ...]` | 指定表的缺失语义清单 |
| `rockdata sql "SELECT ..."` | 只读 SQL 逃生口（视图见下） |
| `rockdata export [--format cypher\|json\|all]` | 导出 Neo4j Cypher / 通用 JSON |

`rockdata sql` 可查询的只读视图：`v_tables`、`v_fields`、`v_table_lineage`、
`v_field_lineage`、`v_tasks`、`v_task_slots`、`v_task_deps`、`v_conflicts`。

表标识为四段式 `datasource.catalog.schema.table`（小写）；命令中可缩写为
`schema.table` 或 `catalog.schema.table`，缺省用配置默认补齐。

## 输出目录（`rockdata-out/`）

```
rockdata-out/
├── rockdata.db              # SQLite 快照：任务/血缘/冲突 + FTS5
├── mdl/
│   ├── generated/           # 生成的 Wren MDL（wren_project.yml、models、relationships）
│   ├── overlay/             # 覆盖层：semantic.yaml、canonical.yaml、relationships.yaml、metrics.yaml
│   └── effective/           # 合并后的有效 MDL（生成层 + 覆盖层）
├── report.html              # 自包含 HTML 报告（任务图 / 血缘图 / 指标 / 报告；打开即见预计算稳定布局）
├── report.md                # Markdown 报告
├── synced-metadata/         # 从数据地图同步的每表元数据 JSON（build 自动加载）
├── synced-tasks/            # 从 DataWorks 同步的每任务完整定义 JSON（build 自动合并）
├── logs/rockdata.log        # 运行日志（时间/级别/类或模块/方法/文件名行号）
└── exports/                 # Neo4j Cypher / JSON 图导出
```

## 指标知识库

- `sources.metrics_files` 配置指标清单 CSV（UTF-8，可多个）。`rockdata metric import` 解析 CSV：
  `指标编码` 为主键，指标级字段 + 来源数据库/库表/字段（按换行/逗号/分号拆分去重）展开成
  **一行 = 指标 × 来源表 × 来源字段** 写入 `rockdata.db` 的 `metrics` 表，并重建 `metrics_fts`
  (FTS5 trigram) 索引；`rockdata build` 不会清除指标表。导入后自动刷新 `report.html`/`report.md`。
- 人工增删改保存在 `rockdata-out/mdl/overlay/metrics.yaml`（`added` / `overrides` / `deleted`，
  `overrides` 只需写与 CSV 不同的字段），下次 `rockdata metric import` 时合并生效。
- `report.html`「指标」tab：一行一个（指标 × 来源表 × 字段），支持搜索/L1/类型/映射状态筛选、
  分页；点击行右侧查看指标详情与真实表/MDL 模型解析结果，可编辑常用字段、新增/删除指标，
  草稿存 localStorage，导出/复制 `metrics.yaml` 放到 overlay 目录后执行 `rockdata metric import`。
- CLI：`rockdata metric search/show/list`；`rockdata mdl show <表|模型>` 读取 effective MDL
  字段语义（类型/描述/主键/relationships），供 Agent 结合指标口径拼装 SQL（见 `skills/rockdata/SKILL.md`）。

## 同步 DataWorks 任务定义

```bash
rockdata task sync <task_id> [--down N] [--max-tasks N] [--workers N] [--dry-run] [--no-build] [--project-id ID] [--file-id ID] [--json]
```

- 按 ID 前缀选择接口：以 `2` 开头视为发布后的周期任务 self id，调用 `aliyun dataworks-public get-task --id <id>`（从 `Outputs.TaskOutputs[].Output` 中的数字节点 ID 解析 node id）；其余（含 `5` 开头的 schedule.json node id）调用 `aliyun dataworks-public get-node --id <id>`。不调用 list-nodes、不使用本地 ID 映射。project id 默认取配置 `project.dataworks_project_id`（默认 `206597`）。通过本机 aliyun CLI 调用
  `dataworks-public get-node` 拉取 FlowSpec 完整定义（SQL/名称/描述/owner/cron/依赖/输入输出等），
  缺少 SQL/关键字段时再用 `get-file` 补充；根任务不在本地时用 `--project-id` 指定。
- 按同步前本地快照 `task_deps` 递推同步全部下游任务（`--down N` 限制跳数，默认不限，0 仅当前任务；
  `--max-tasks N` 限制总数；`--workers` 默认 4 并发）。完整定义中引用的未知节点 ID 会自动拉取加入。
- 结果按任务写入 `rockdata-out/synced-tasks/<task_id>.json`；`rockdata build` 在 discover_tasks
  之后按 task_id 合并覆盖本地任务（非空字段覆盖、缺失字段回退本地；新任务追加），快照 tasks 表与
  `v_tasks` 视图新增 `description/owner/cron/script_id/project_id/self_task_id/definition_json` 字段。
- 默认写文件后执行增量 build（仅变化任务重新解析）；`--no-build` 对本次同步任务做轻量更新：
  只重解析受影响任务并更新 tasks/slots/deps/lineage/tables+columns 与 report.html/report.md，
  MDL/conflicts/search_index 需完整 `rockdata build` 才刷新；`--dry-run` 拉取全部范围并逐任务预览差异，
  不写文件不改库不 build。
- `report.html` 任务节点详情展示同步字段并提供「同步任务」按钮（弹窗复制/下载 `.sh` 命令）。

## 从数据地图同步表元数据（DLF）

前提：本机已安装 `aliyun` CLI 并配置好 AK（沿用 aliyun CLI 当前 profile/region，
rockdata 不保存凭据、不新增 aliyun 配置）。

在 `report.html` 的血缘图中点击 `datasource=dlf` 的表节点，详情面板会显示「同步元数据」
按钮：弹窗展示命令并支持复制/下载 `.sh` 脚本（脚本内嵌当前 `rockdata.config.yaml` 绝对路径），
在终端执行后刷新报告即可看到结果。命令本身：

```bash
rockdata table sync-metadata 'dlf.spark_catalog.ads_pub.ads_fact_day_org_kpi' [--dry-run] [--no-build] [--json]
```

- 表必须已存在于 `rockdata.db`（支持 2-4 段缩写）；仅支持 `datasource=dlf`。
- 数据地图实体 ID 按 `dlf-table::ts_bigdata_dlf:<schema>::<table>` 构造，调用
  `aliyun dataworks-public get-table` 与分页的 `list-columns`。
- 映射：`Table.Comment` → 表描述；`Name/Type/Comment/Position` → 字段名、类型、注释与顺序。
  字段列表整表替换（移除旧 metadata 中未返回的列，且不追加字段血缘推断列；字段血缘边保留）。
  同名已有字段的 Type/Comment 在 Data Map 为空时沿用旧 metadata 值；表描述非空覆盖、空值保留旧值。
- 结果按表写入 `rockdata-out/synced-metadata/<table_id>.json`；`rockdata build` 自动加载并在
  配置的 `metadata_files` 之后合并。`description_source` 仍为 `metadata`，overlay 人工/LLM 语义优先。
- 默认拉取后自动执行增量 `rockdata build`；`--dry-run` 只打印变更摘要，无变化时跳过写入与构建；
  `--no-build` 只写文件。数据地图返回 0 个字段视为异常并保留旧元数据。

重新 `rockdata build` 不会覆盖 overlay 中的人工语义（标准字段声明、手写 join、
LLM 补的描述）；generated / effective 会整体清理重建，已删除的模型或 cube 不会残留。版本管理交给 Git。

## 语义补全（只对指定表）

语义**从不**对全库批量生成。对用户指定的表：

```bash
rockdata semantic pending --tables 'dws.*' --json   # 1. 看缺什么
# 2. 读懂相关 SQL/血缘后，写 rockdata-out/mdl/overlay/{semantic,canonical,relationships}.yaml
rockdata build                                       # 3. 重建合并
rockdata conflict list --json                        # 4. 检查冲突
```

## 安装 Claude Skill

把本仓库的 `skills/rockdata` 安装为 Agent Skill（复制或软链皆可）：

```bash
ln -s "$(pwd)/skills/rockdata" ~/.claude/skills/rockdata
# 或 cp -r skills/rockdata ~/.claude/skills/rockdata
```

之后 Agent 在数仓、血缘、字段标准、任务依赖、join、Wren MDL 等问题上会按
`skills/rockdata/SKILL.md` 的工作流调用 `rockdata` CLI。

## 测试

```bash
uv run pytest            # 全量测试（含端到端验收 tests/test_e2e.py）
uv run pytest tests/test_e2e.py -q
```
