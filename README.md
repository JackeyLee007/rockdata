# rockdata-v2

本地数仓知识图谱：把 DataWorks 调度导出与文本元数据解析成 **任务图 / 血缘图 / 语义层（Wren MDL）**
三份逻辑分离的存储，装进一个本地 SQLite 快照 + MDL 文件目录，让 Vibe Coding 的 Agent 用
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

sources:
  dataworks_dirs: [./all-dw-tasks]      # DataWorks 导出目录（.schedule.json 等）
  metadata_files: [./metadata/ddl.sql]  # 文本元数据（DDL / information_schema 导出）
  skip_path_parts: ["作废流程"]

output_dir: rockdata-out
sql_dialect: spark                      # spark / hive
wren_data_source: spark
```

相对路径均相对配置文件所在目录解析。

## 构建

```bash
uv run rockdata build            # 增量：任务 SQL + 元数据 schema + 解析配置未变时复用缓存
uv run rockdata build --force    # 全量重建
uv run rockdata build --json     # 机器可读计数、警告与产物路径
```

元数据字段、默认表前缀或 `sql_dialect` 变化会自动使相关解析缓存失效。元数据/调度文件缺失或损坏时，
构建结果会包含警告，CLI 会逐条显示，HTML / Markdown 报告的“构建警告”章节也会记录。
`MERGE` / `UPDATE` / `DELETE` 会生成正确的目标表与表级血缘；当前 `MERGE` / `UPDATE` 的字段级转换
会明确标为未解析，而不会产生反向或不完整的字段血缘。

## 命令列表

所有命令接受 `--config rockdata.config.yaml`（默认值）与 `--json`（机器可读输出，
建议 Agent 一律加 `--json`）。

| 命令 | 用途 |
| --- | --- |
| `rockdata build [--force]` | 构建快照 |
| `rockdata search QUERY [--limit N]` | 全文/名称搜索表、字段、任务、模型 |
| `rockdata table show TABLE` | 表详情：描述、列、产出/消费任务 |
| `rockdata field show TABLE.COLUMN` | 字段详情：描述、来源、canonical、冲突 |
| `rockdata lineage table TABLE [--up N] [--down N]` | 表级血缘 |
| `rockdata lineage field TABLE.COLUMN [--up N] [--down N]` | 字段级血缘（表达式 + 口径说明） |
| `rockdata task show TASK_ID` | 任务输入/输出槽位与依赖 |
| `rockdata task deps TASK_ID [--up N] [--down N] [--direction both\|up\|down]` | 任务依赖遍历 |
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
│   ├── overlay/             # 人工/LLM 覆盖层：semantic.yaml、canonical.yaml、relationships.yaml
│   └── effective/           # 合并后的有效 MDL（生成层 + 覆盖层）
├── report.html              # 自包含 HTML 力导向图报告（任务依赖图 + 表/字段血缘图）
├── report.md                # Markdown 报告
└── exports/                 # Neo4j Cypher / JSON 图导出
```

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
