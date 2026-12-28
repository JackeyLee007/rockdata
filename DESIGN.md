# rockdata-v2 设计共识

> 2026-12-28 经 grilling 确认的共享理解。实现前如需修改请更新本文档。

## 定位

本地、离线的数仓语义知识图谱工具 + 单个 Claude Skill，供 Vibe Coding 的 Agent 用少量领域查询代替 grep / 读大量 SQL 搜索数仓知识库。首个里程碑把五个目标一起做成最小闭环：

1. 任务依赖图 + 表/字段血缘图两个图谱。
2. 参考 Wren MDL 构建表语义网络（字段含义、表间 join）。
3. 字段语义冲突时标明哪个是标准字段。
4. 沿血缘查询字段来源与加工逻辑。
5. 查询表的加工任务，以及任务的来源表 / 产出表。

## 与 rockdata v1 的关系

沿用（未在下方“改动”列出的 v1 概念继续有效）：
- 三存储逻辑分离：任务依赖图、表/字段血缘图、Wren MDL 文件；不混边，靠四段式表标识 `datasource.catalog.schema.table`（省略前缀按项目默认补齐）关联。
- 输入/输出槽位是任务属性而非独立图节点；tmp/temp 中间表只进血缘图、不占槽位。
- 任务依赖边类型：调度依赖 / 数据依赖 / 调度+数据依赖；同一对任务只有一条边。
- 血缘以解析血缘为主；边保留来源（解析 / 实际）与印证四态模型，但 MVP 只产出解析血缘，实际血缘 adapter 与按表印证命令后置。
- join 只写入 MDL `relationships`，不是血缘图的边；指标 cube 建在 ref_sql model 上。
- 表定义/字段语义以 Wren model description 为准，缺失时以字段定义兜底。

重新审视后的改动：
- **存储**：本地 SQLite 单库 + MDL 文件；可选导出 Neo4j Cypher 与通用 JSON（MVP 不做 FalkorDB / GraphML）。
- **形态**：本地 CLI + Skill，无服务端。
- **版本**：去掉快照版本系统，靠 Git 管理 + 生成层/覆盖层分离保护人工语义。
- **查询接口**：领域子命令为主，另开 `rockdata sql` 查询 SQLite 视图作逃生口。
- **搜索**：SQLite FTS5 全文 + 名称检索，不做向量检索。
- **LLM 补语义**：构建命令纯确定性；语义补全不要求覆盖所有表，只针对用户指定的表（表名 / 列表 / 通配模式）按需进行。当前 Agent 读取指定表的待补清单后，把字段描述、加工逻辑说明、同义判断写入 overlay，再重建生效；每条内容带来源标记（parsed / llm / human）。未指定语义的表不生成 LLM 描述，语义缺失时回退到字段定义。结构化的 MDL 骨架（models / relationships / cubes）仍由元数据与解析结果对全量对象生成。
- **标准字段与冲突**：标准字段由人工 / MDL 声明，系统不自动裁决；冲突靠规则信号（解析 join vs 人工 join 不一致、同名指标/字段表达式不同、join 字段不唯一）+ LLM 读描述与加工逻辑发现同义字段竞争；输出冲突列表与证据。
- **SQL 方言**：主线 Spark SQL / Hive SQL；其他方言标“未解析”不崩溃。

## 实现约定

- **语言**：Python 3.11+，uv / pip 安装；sqlglot（Spark/Hive 方言、列级血缘）、sqlite3、PyYAML。
- **输入源 MVP**：DataWorks 导出目录（`.schedule.json` + `.sql` 等，all-dw-tasks 风格）+ 通用文本元数据（DDL / information_schema 导出 JSON、CSV）；调度平台 API、库元数据直连、实际血缘 API 作为后续 adapter，入口接口先定。
- **构建**：默认增量（按文件内容哈希缓存，类似 graphify `--update`），`--force` 全量。调度依赖取自 `schedule.json` 的 inputs / nodeOutputs（已核实 6035 个节点有非空 inputs）；数据依赖由血缘的产出 / 消费关系推导。
- **MDL**：遵循开源 Wren MDL 格式，需通过 `wren context validate`；不要求能被 wren 直接执行查询。
- **默认产物路径**：`rockdata-out/rockdata.db`（含 FTS5 及两图逻辑分表）、`mdl/generated` + `mdl/overlay` 合并的生效 MDL、`report.html`（任务依赖图 / 表字段血缘图两个独立力导向视图 tab + 统计 / 冲突 / 未解析报告 tab，自包含离线）、Markdown 报告、Cypher 与 JSON 导出、增量缓存。
- **CLI 示例**：`build`、`table`、`field`、`lineage table/field`、`task show/deps`、`mdl join`、`conflict list`、`semantic pending --tables <pattern>`、`search`、`sql`、`export`。
- **Skill**：单一 `rockdata` skill —— 检测 `rockdata-out` 存在且新鲜则直接查；未建 / 过期先引导 build；包含语义补全流程与 CLI 速查表。

## 默认约定（未单独确认，有异议再改）

- 项目配置文件 `rockdata.config.yaml`：项目名、默认 datasource / catalog、输入源与输出目录；单项目对应单一调度平台。
- DataWorks 导出中的“作废流程”默认不进入活跃图谱。
- HTML 内嵌 JS 自包含、离线可打开。
