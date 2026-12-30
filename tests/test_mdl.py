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

def test_overlay_table_columns_without_table_description(tmp_path):
    ov = tmp_path / "overlay"
    ov.mkdir()
    (ov / "semantic.yaml").write_text(
        "tables:\n"
        "  dwd.orders:\n"
        "    columns:\n"
        "      id: {description: 主键, source: human}\n",
        encoding="utf-8",
    )
    o = load_overlay(ov, D)
    assert o.table_descriptions == {}
    assert o.column_descriptions["ds1.cat1.dwd.orders.id"] == ("主键", "human")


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


def _config():
    return type("C", (), {"name": "demo", "defaults": D, "wren_data_source": "spark"})()


def _overlay(cubes=None):
    return type("O", (), {
        "human_relationships": [], "cubes": cubes or [], "table_descriptions": {},
        "column_descriptions": {}, "canonical": []})()


def test_regeneration_removes_deleted_models_and_cubes_but_not_overlay(tmp_path):
    tables, cols = _rows()
    write_effective_mdl(
        tmp_path, config=_config(), tables=tables, columns=cols,
        relationships=[], overlay=_overlay([{"name": "old_cube", "sql": "SELECT 1"}]),
    )
    for layer in ("generated", "effective"):
        assert (tmp_path / "mdl" / layer / "models" / "dwd__customers").is_dir()
    assert (tmp_path / "mdl" / "effective" / "cubes" / "old_cube").is_dir()
    overlay_file = tmp_path / "mdl" / "overlay" / "semantic.yaml"
    overlay_file.parent.mkdir(parents=True)
    overlay_file.write_text("human input\n", encoding="utf-8")

    write_effective_mdl(
        tmp_path, config=_config(), tables=tables[:1], columns=cols[:2],
        relationships=[], overlay=_overlay(),
    )
    for layer in ("generated", "effective"):
        assert (tmp_path / "mdl" / layer / "models" / "dwd__orders").is_dir()
        assert not (tmp_path / "mdl" / layer / "models" / "dwd__customers").exists()
    assert not (tmp_path / "mdl" / "effective" / "cubes" / "old_cube").exists()
    assert overlay_file.read_text(encoding="utf-8") == "human input\n"


def test_cross_catalog_model_name_collision_fails_clearly(tmp_path):
    first = TableRow("ds1.cat1.dwd.orders", "ds1", "cat1", "dwd", "orders")
    second = TableRow("ds1.cat2.dwd.orders", "ds1", "cat2", "dwd", "orders")
    columns = [
        ColumnRow(first.table_id, "id", "BIGINT"),
        ColumnRow(second.table_id, "id", "BIGINT"),
    ]
    with pytest.raises(ValueError, match="model name collision.*dwd__orders") as exc:
        write_generated_mdl(
            tmp_path / "generated", config=_config(), tables=[first, second],
            columns=columns, relationships=[],
        )
    message = str(exc.value)
    assert first.table_id in message and second.table_id in message
    assert not (tmp_path / "generated" / "models" / "dwd__orders").exists()
