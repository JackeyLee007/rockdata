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


def test_catalog_aliases_collapse_to_spark_catalog():
    for raw in (
        "ds1.hive.ods.orders",
        "ds1.spark_catalog.ods.orders",
        "ds1.ts_bigdata_dlf.ods.orders",
    ):
        assert str(normalize_table_id(raw, D)) == "ds1.spark_catalog.ods.orders"
    assert (
        table_id_from_str("dlf.hive.ads_pub.t")
        == table_id_from_str("dlf.ts_bigdata_dlf.ads_pub.t")
        == table_id_from_str("dlf.spark_catalog.ads_pub.t")
    )
    # unrelated catalogs stay unchanged
    assert str(normalize_table_id("ds1.paimon.ods.orders", D)) == "ds1.paimon.ods.orders"

def test_intermediate_detection():
    for raw in ["ds1.cat1.ods.tmp_orders", "ds1.cat1.ods.orders_tmp", "ds1.cat1.temp_x.orders"]:
        assert is_intermediate_table(normalize_table_id(raw, D))
    for raw in ["ds1.cat1.ods.attempt", "ds1.cat1.ods.optimize"]:
        assert not is_intermediate_table(normalize_table_id(raw, D))

def test_model_name():
    assert model_name(normalize_table_id("dws.fact-order", D)) == "dws__fact_order"
