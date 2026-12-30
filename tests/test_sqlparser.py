import pytest

from rockdata.config import ProjectDefaults
from rockdata.sqlparser import parse_task_sql, parsed_from_json, parsed_to_json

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

def test_insert_with_target_column_list_keeps_write_target():
    sql = """INSERT OVERWRITE TABLE dwd.t (c1, c2, c3)
SELECT s.a AS x1, s.b + 1 AS x2, s.c AS x3
FROM ods.s s"""
    p = parse_task_sql(sql, D)
    assert p.statements_failed == 0 and p.unparsed_reason is None
    assert [str(t) for t in p.output_tables] == ["ds1.cat1.dwd.t"]
    assert [str(t) for t in p.source_tables] == ["ds1.cat1.ods.s"]
    assert [(str(a), str(b)) for a, b in p.table_lineage] == [
        ("ds1.cat1.ods.s", "ds1.cat1.dwd.t")
    ]
    edges = {(e.to_column, str(e.from_table), e.from_column) for e in p.column_lineage}
    assert ("c1", "ds1.cat1.ods.s", "a") in edges
    assert ("c2", "ds1.cat1.ods.s", "b") in edges
    assert ("c3", "ds1.cat1.ods.s", "c") in edges


def test_serialization_roundtrip():
    p = parse_task_sql("INSERT OVERWRITE TABLE dwd.a SELECT id FROM ods.b", D)
    assert parsed_from_json(parsed_to_json(p)) == p


def test_empty_sql_is_recorded_as_unresolved():
    p = parse_task_sql("  \n ; ", D)
    assert p.statements_failed == 1
    assert p.unparsed_reason is not None
    assert "empty SQL" in p.unparsed_reason
    assert p.source_tables == [] and p.output_tables == []


@pytest.mark.parametrize(
    ("sql", "expect_unresolved"),
    [
        (
            (
                "MERGE INTO dwd.t AS t USING ods.s AS s ON t.id = s.id "
                "WHEN MATCHED THEN UPDATE SET t.total = s.amt "
                "WHEN NOT MATCHED THEN INSERT (id, total) VALUES (s.id, s.amt)"
            ),
            True,
        ),
        (
            "UPDATE dwd.t SET total = s.amt FROM ods.s AS s WHERE t.id = s.id",
            True,
        ),
        (
            (
                "DELETE FROM dwd.t WHERE EXISTS "
                "(SELECT 1 FROM ods.s WHERE ods.s.id = dwd.t.id)"
            ),
            False,
        ),
    ],
)
def test_dml_write_target_and_table_lineage(sql, expect_unresolved):
    p = parse_task_sql(sql, D)
    assert [str(t) for t in p.output_tables] == ["ds1.cat1.dwd.t"]
    assert [str(t) for t in p.source_tables] == ["ds1.cat1.ods.s"]
    assert [(str(a), str(b)) for a, b in p.table_lineage] == [
        ("ds1.cat1.ods.s", "ds1.cat1.dwd.t")
    ]
    assert all(str(edge.from_table) != "ds1.cat1.dwd.t" for edge in p.column_lineage)
    assert (p.statements_failed == 1) is expect_unresolved
    assert (p.unparsed_reason is not None) is expect_unresolved
