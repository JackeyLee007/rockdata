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


def test_malformed_ddl_statement_does_not_discard_other_tables(tmp_path):
    ddl = tmp_path / "mixed.sql"
    ddl.write_text(
        "CREATE TABLE dwd.a (id BIGINT);\n"
        "CREATE TABLE dwd.b (\n"
        "  id BIGINT,\n"
        "  broken STRING\n"
        "  next_col STRING)\n"
        "CREATE TABLE dwd.c (id BIGINT)\n",
        encoding="utf-8",
    )
    res = load_metadata_files([ddl], D)
    assert "ds1.cat1.dwd.a" in res.tables
    assert "ds1.cat1.dwd.c" in res.tables
    assert "ds1.cat1.dwd.b" not in res.tables
    assert len(res.errors) == 1
    assert "SQL parse error" in res.errors[0]
    # The error should point into the malformed statement, not line 1.
    assert str(ddl) in res.errors[0]


def test_create_without_semicolon_and_semicolon_in_comment(tmp_path):
    ddl = tmp_path / "nosemi.sql"
    ddl.write_text(
        "CREATE TABLE dwd.a (id BIGINT COMMENT 'semi; colon')\n"
        "CREATE TABLE dwd.b (id BIGINT)\n"
        "CREATE TABLE dwd.c (id BIGINT);\n",
        encoding="utf-8",
    )
    res = load_metadata_files([ddl], D)
    assert res.errors == []
    assert {
        "ds1.cat1.dwd.a",
        "ds1.cat1.dwd.b",
        "ds1.cat1.dwd.c",
    } <= set(res.tables)
