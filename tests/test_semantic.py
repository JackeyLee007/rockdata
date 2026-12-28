import json
import sqlite3

from click.testing import CliRunner

from rockdata.build import build
from rockdata.cli import main
from rockdata.config import load_config
from rockdata.mdl import MdlOverlay
from rockdata.models import ColumnLineageRow, ColumnRow, TableRow, TransformDesc
from rockdata.semantic import apply_semantic_overlay, pending_semantics
from tests.test_build import _make_project

T_A = "spark_catalog.spark_catalog.dwd.a"
T_B = "spark_catalog.spark_catalog.ods.b"
T_C = "spark_catalog.spark_catalog.dws.c"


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
    assert [t["table_id"] for t in pend["tables"]] == [T_C]
    assert all(t["table_id"] != T_A for t in pend["tables"])
    pend2 = pending_semantics(out, cfg.defaults, ["dwd.a"])
    assert pend2["tables"] == [] and pend2["transforms"] == []


def test_semantic_pending_shape_and_transforms(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    out = cfg.output_dir
    pend = pending_semantics(out, cfg.defaults, ["dws.c", "dwd.a"])
    # neither table has an overlay yet on a fresh build
    assert [t["table_id"] for t in pend["tables"]] == [T_A, T_C]
    dws = pend["tables"][1]
    assert dws["description"] == ""
    assert [col["name"] for col in dws["columns"]] == ["id", "total"]
    assert all(col["type"] and col["description"] == "" for col in dws["columns"])
    # transforms into the matched tables only, full (unquoted) field keys,
    # deduplicated and sorted; expressions are reported verbatim
    assert pend["transforms"] == [
        {
            "from_field": f"{T_A}.amt",
            "to_field": f"{T_C}.total",
            "expression": "SUM(`a`.`amt`)",
            "description": "",
        },
        {
            "from_field": f"{T_A}.id",
            "to_field": f"{T_C}.id",
            "expression": "`a`.`id`",
            "description": "",
        },
        {
            "from_field": f"{T_B}.amt",
            "to_field": f"{T_A}.amt",
            "expression": "amt",
            "description": "",
        },
        {
            "from_field": f"{T_B}.id",
            "to_field": f"{T_A}.id",
            "expression": "id",
            "description": "",
        },
    ]


def test_semantic_pending_pattern_matching_forms(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    out = cfg.output_dir
    for pattern in ("dws.c", "DWS.C", "spark_catalog.dws.c", "*.dws.c", "dws.*"):
        pend = pending_semantics(out, cfg.defaults, [pattern])
        assert [t["table_id"] for t in pend["tables"]] == [T_C], pattern
    pend = pending_semantics(out, cfg.defaults, ["nope.*"])
    assert pend == {"tables": [], "transforms": []}


def test_semantic_pending_cli(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    out = cfg.output_dir
    ov = out / "mdl" / "overlay"; ov.mkdir(parents=True, exist_ok=True)
    (ov / "semantic.yaml").write_text(
        "tables:\n"
        "  dws.c:\n"
        "    description: C 汇总表\n"
        "    source: human\n"
        "    columns:\n"
        "      id: {description: 主键, source: human}\n"
        "      total: {description: 总额, source: human}\n"
        "transforms:\n"
        "  - from: dwd.a.id\n"
        "    to: dws.c.id\n"
        "    description: 主键直通\n"
        "    source: human\n"
        "  - from: dwd.a.amt\n"
        "    to: dws.c.total\n"
        "    description: 金额汇总\n"
        "    source: human\n",
        encoding="utf-8",
    )
    build(cfg)
    runner = CliRunner()
    result = runner.invoke(
        main,
        [
            "semantic",
            "pending",
            "--tables",
            "dws.c",
            "--config",
            str(tmp_path / "rockdata.config.yaml"),
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["tables"] == [] and payload["transforms"] == []

    result2 = runner.invoke(
        main,
        [
            "semantic",
            "pending",
            "--tables",
            "dws.c",
            "--tables",
            "dwd.a",
            "--config",
            str(tmp_path / "rockdata.config.yaml"),
            "--json",
        ],
    )
    assert result2.exit_code == 0, result2.output
    payload2 = json.loads(result2.output)
    assert [t["table_id"] for t in payload2["tables"]] == [T_A]

    # --tables is required
    result3 = runner.invoke(
        main,
        ["semantic", "pending", "--config", str(tmp_path / "rockdata.config.yaml")],
    )
    assert result3.exit_code != 0


def test_semantic_pending_cli_requires_snapshot(tmp_path):
    _make_project(tmp_path)  # config exists, no build run
    runner = CliRunner()
    result = runner.invoke(
        main,
        [
            "semantic",
            "pending",
            "--tables",
            "*",
            "--config",
            str(tmp_path / "rockdata.config.yaml"),
        ],
    )
    assert result.exit_code != 0
    assert "snapshot not found" in result.output


def _tables() -> list[TableRow]:
    return [
        TableRow(
            table_id=T_A,
            datasource="spark_catalog",
            catalog="spark_catalog",
            schema_name="dwd",
            name="a",
            description="from meta",
            description_source="metadata",
        ),
        TableRow(
            table_id=T_C,
            datasource="spark_catalog",
            catalog="spark_catalog",
            schema_name="dws",
            name="c",
            description="",
            description_source="",
        ),
    ]


def _columns() -> list[ColumnRow]:
    return [
        ColumnRow(table_id=T_A, column_name="id", data_type="BIGINT", ordinal=0,
                  description="主键", description_source="metadata"),
        ColumnRow(table_id=T_A, column_name="amt", data_type="DECIMAL", ordinal=1,
                  description="", description_source=""),
        ColumnRow(table_id=T_C, column_name="total", data_type="DECIMAL", ordinal=0,
                  description="来自元数据", description_source="metadata"),
    ]


def _lineage() -> list[ColumnLineageRow]:
    return [
        ColumnLineageRow(
            from_table_id=T_B,
            from_column="id",
            to_table_id=T_A,
            to_column="id",
            task_id="t1",
            expression="id",
        ),
        ColumnLineageRow(
            from_table_id=T_B,
            from_column="amt",
            to_table_id=T_A,
            to_column='"amt"',  # sqlglot may emit quoted identifiers
            task_id="t1",
            expression="amt",
        ),
    ]


def _overlay() -> MdlOverlay:
    return MdlOverlay(
        table_descriptions={T_A: ("A 订单表", "llm")},
        column_descriptions={
            f"{T_A}.amt": ("金额", "llm"),
            f"{T_A}.note": ("备注", "human"),
        },
        transforms=[
            # superseded by the later match below (last one wins)
            TransformDesc(
                from_field=f"{T_B}.id", to_field=f"{T_A}.id",
                description="old", source="human",
            ),
            TransformDesc(
                from_field=f"{T_B}.id", to_field=f"{T_A}.id",
                description="主键直通", source="llm",
            ),
            TransformDesc(
                from_field=f"{T_B}.amt", to_field=f"{T_A}.amt",
                description="金额直通", source="llm",
            ),
        ],
    )


def test_apply_semantic_overlay_overrides_and_preserves():
    new_tables, new_columns, new_lineage = apply_semantic_overlay(
        tables=_tables(), columns=_columns(), column_lineage=_lineage(),
        overlay=_overlay(),
    )
    assert new_tables[0].description == "A 订单表"
    assert new_tables[0].description_source == "llm"
    # metadata descriptions survive without an overlay entry
    assert new_tables[1].description == "" and new_tables[1].description_source == ""
    by_name = {c.column_name: c for c in new_columns if c.table_id == T_A}
    assert by_name["id"].description == "主键"
    assert by_name["id"].description_source == "metadata"
    assert by_name["amt"].description == "金额"
    assert by_name["amt"].description_source == "llm"
    assert (
        new_columns[2].description == "来自元数据"
        and new_columns[2].description_source == "metadata"
    )
    # last matching transform wins; quoted to_column normalized
    assert new_lineage[0].expr_description == "主键直通"
    assert new_lineage[0].expr_description_source == "llm"
    assert new_lineage[1].expr_description == "金额直通"
    assert new_lineage[1].expr_description_source == "llm"
    # inputs are not mutated
    assert _tables()[0].description == "from meta"
    assert _columns()[1].description == ""
    assert _lineage()[0].expr_description == ""
    # a column overlay for an absent column has no effect
    assert all(c.column_name != "note" for c in new_columns)


def test_apply_semantic_overlay_empty_overlay_is_noop():
    overlay = MdlOverlay()
    tables, columns, lineage = _tables(), _columns(), _lineage()
    new_tables, new_columns, new_lineage = apply_semantic_overlay(
        tables=tables, columns=columns, column_lineage=lineage, overlay=overlay
    )
    assert new_tables == tables and new_columns == columns
    assert new_lineage == lineage
    assert new_tables[0].description_source == "metadata"
    assert new_lineage[0].expr_description == ""
