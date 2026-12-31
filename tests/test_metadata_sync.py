"""Tests for Data Map metadata sync (`rockdata table sync-metadata`)."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

from click.testing import CliRunner

from rockdata.build import build
from rockdata.cli import main
from rockdata.config import load_config
from tests.test_build import _make_project


def _make_dlf_project(tmp_path):
    src = tmp_path / "dw"
    p = src / "a.schedule.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(
            {
                "spec": {
                    "nodes": [
                        {
                            "id": "t1",
                            "name": "a",
                            "script": {
                                "language": "spark-sql",
                                "content": (
                                    "INSERT OVERWRITE TABLE dwd.a "
                                    "SELECT id, amt, extra FROM ods.b"
                                ),
                            },
                            "inputs": {"nodeOutputs": []},
                            "outputs": {"nodeOutputs": [{"data": "p.a_out"}]},
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "meta.sql").write_text(
        "CREATE TABLE dwd.a (id BIGINT COMMENT '旧ID', amt DECIMAL(18,2)) "
        "COMMENT '旧表描述';"
        " CREATE TABLE ods.b (id BIGINT, amt DECIMAL(18,2), extra STRING);",
        encoding="utf-8",
    )
    (tmp_path / "rockdata.config.yaml").write_text(
        "project:\n"
        "  name: demo\n"
        "  default_datasource: dlf\n"
        "  default_catalog: ts_bigdata_dlf\n"
        "  default_schema: default\n"
        "sources:\n"
        "  dataworks_dirs: [dw]\n"
        "  metadata_files: [meta.sql]\n"
        "output_dir: out\n"
        "logging:\n"
        "  console: false\n",
        encoding="utf-8",
    )
    return load_config(tmp_path / "rockdata.config.yaml")


FAKE_ALIYUN = """#!{python}
import json, os, sys

args = sys.argv[1:]
log_path = os.environ.get("FAKE_ALIYUN_LOG")
if log_path:
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(args) + "\\n")

with open(os.environ["FAKE_ALIYUN_FIXTURE"], encoding="utf-8") as fh:
    data = json.load(fh)

cmd = "get-table" if "get-table" in args else "list-columns"
if data.get("fail_command") == cmd:
    sys.stderr.write(data.get("fail_stderr", "fake aliyun failure\\n"))
    sys.exit(int(data.get("fail_code", 1)))

if cmd == "get-table":
    print(json.dumps(data.get("get_table", {{"Success": True, "Table": {{}}}})))
else:
    pages = data.get("list_columns_pages", [])
    page = 1
    if "--page-number" in args:
        page = int(args[args.index("--page-number") + 1])
    if 0 < page <= len(pages):
        print(json.dumps(pages[page - 1]))
    else:
        print(json.dumps({{
            "Success": True,
            "PagingInfo": {{
                "Columns": [],
                "PageNumber": page,
                "PageSize": 100,
                "TotalCount": 0,
            }},
        }}))
"""


def _install_fake_aliyun(tmp_path, monkeypatch, fixture: dict) -> tuple[Path, Path]:
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir(exist_ok=True)
    script = bin_dir / "aliyun"
    script.write_text(FAKE_ALIYUN.format(python=sys.executable), encoding="utf-8")
    script.chmod(0o755)
    fixture_path = tmp_path / "aliyun-fixture.json"
    fixture_path.write_text(json.dumps(fixture), encoding="utf-8")
    log_path = tmp_path / "aliyun-calls.jsonl"
    monkeypatch.setenv("PATH", str(bin_dir) + ":" + os.environ.get("PATH", ""))
    monkeypatch.setenv("FAKE_ALIYUN_FIXTURE", str(fixture_path))
    monkeypatch.setenv("FAKE_ALIYUN_LOG", str(log_path))
    return fixture_path, log_path


def _fixture(columns=None, comment="新描述", pages=None):
    if pages is None:
        cols = columns if columns is not None else [
            {"Name": "id", "Type": "BIGINT", "Comment": "", "Position": 1},
            {"Name": "new_col", "Type": "STRING", "Comment": "新增", "Position": 2},
            {"Name": "amt", "Type": "DECIMAL(18,2)", "Comment": "金额", "Position": 3},
        ]
        pages = [
            {
                "Success": True,
                "PagingInfo": {
                    "Columns": cols,
                    "PageNumber": 1,
                    "PageSize": 100,
                    "TotalCount": len(cols),
                },
            }
        ]
    return {
        "get_table": {
            "Success": True,
            "Table": {"Comment": comment, "Name": "a"},
        },
        "list_columns_pages": pages,
    }


def _built_dlf_project(tmp_path, monkeypatch):
    cfg = _make_dlf_project(tmp_path)
    build(cfg)
    monkeypatch.chdir(tmp_path)
    return cfg


def test_sync_metadata_calls_datamap_and_applies_full_replacement(tmp_path, monkeypatch):
    cfg = _built_dlf_project(tmp_path, monkeypatch)
    _, log_path = _install_fake_aliyun(tmp_path, monkeypatch, _fixture())

    result = CliRunner().invoke(
        main,
        [
            "table",
            "sync-metadata",
            "dlf.spark_catalog.dwd.a",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["table_id"] == "dlf.spark_catalog.dwd.a"
    assert payload["written"] is True
    assert payload["built"] is True

    calls = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    get_call = next(c for c in calls if "get-table" in c)
    cols_call = next(c for c in calls if "list-columns" in c)
    entity_id = "dlf-table::ts_bigdata_dlf:dwd::a"
    assert get_call[get_call.index("--id") + 1] == entity_id
    assert cols_call[cols_call.index("--table-id") + 1] == entity_id
    assert "--read-timeout" in get_call and "60" in get_call
    assert "--connect-timeout" in get_call and "10" in get_call
    assert cols_call[cols_call.index("--page-size") + 1] == "100"

    synced_path = cfg.output_dir / "synced-metadata" / "dlf.spark_catalog.dwd.a.json"
    assert synced_path.is_file()
    synced = json.loads(synced_path.read_text(encoding="utf-8"))
    entry = synced["tables"][0]
    assert entry["table"] == "dlf.spark_catalog.dwd.a"
    assert entry["description"] == "新描述"
    assert [c["name"] for c in entry["columns"]] == ["id", "new_col", "amt"]
    # Data Map empty Comment falls back to the old metadata comment.
    assert entry["columns"][0] == {
        "name": "id",
        "type": "BIGINT",
        "comment": "旧ID",
    }
    assert entry["columns"][1]["comment"] == "新增"
    assert entry["columns"][2]["comment"] == "金额"

    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    conn.row_factory = sqlite3.Row
    table = conn.execute(
        "SELECT description, description_source FROM tables WHERE table_id = ?",
        ("dlf.spark_catalog.dwd.a",),
    ).fetchone()
    assert table["description"] == "新描述"
    assert table["description_source"] == "metadata"
    rows = conn.execute(
        "SELECT column_name, data_type, description, description_source, ordinal"
        " FROM columns WHERE table_id = ? ORDER BY ordinal",
        ("dlf.spark_catalog.dwd.a",),
    ).fetchall()
    assert [r["column_name"] for r in rows] == ["id", "new_col", "amt"]
    assert [r["ordinal"] for r in rows] == [0, 1, 2]
    assert rows[0]["description"] == "旧ID"
    assert rows[0]["description_source"] == "metadata"
    # Lineage-inferred column `extra` is suppressed from columns...
    assert "extra" not in [r["column_name"] for r in rows]
    # ...but its parsed column-lineage edge stays in SQLite.
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM column_lineage"
            " WHERE from_table_id = 'dlf.spark_catalog.ods.b'"
            " AND from_column = 'extra' AND to_table_id = 'dlf.spark_catalog.dwd.a'"
            " AND to_column = 'extra'"
        ).fetchone()[0]
        == 1
    )


def test_sync_metadata_paginates_columns_and_orders_by_position(tmp_path, monkeypatch):
    cfg = _built_dlf_project(tmp_path, monkeypatch)
    pages = [
        {
            "Success": True,
            "PagingInfo": {
                "Columns": [
                    {"Name": "amt", "Type": "DECIMAL(18,2)", "Comment": "金额", "Position": 2},
                    {"Name": "id", "Type": "BIGINT", "Comment": "ID", "Position": 1},
                ],
                "PageNumber": 1,
                "PageSize": 100,
                "TotalCount": 3,
            },
        },
        {
            "Success": True,
            "PagingInfo": {
                "Columns": [
                    {"Name": "tail", "Type": "STRING", "Comment": "尾列", "Position": 3},
                ],
                "PageNumber": 2,
                "PageSize": 100,
                "TotalCount": 3,
            },
        },
    ]
    _, log_path = _install_fake_aliyun(tmp_path, monkeypatch, _fixture(pages=pages))

    result = CliRunner().invoke(
        main, ["table", "sync-metadata", "dwd.a", "--no-build", "--json"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["written"] is True and payload["built"] is False
    assert payload["report_updated"] is True
    assert Path(payload["report"]["report_html"]).is_file()
    calls = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    col_pages = [
        c[c.index("--page-number") + 1] for c in calls if "list-columns" in c
    ]
    assert col_pages == ["1", "2"]
    synced = json.loads(
        (cfg.output_dir / "synced-metadata" / "dlf.spark_catalog.dwd.a.json").read_text(
            encoding="utf-8"
        )
    )
    assert [c["name"] for c in synced["tables"][0]["columns"]] == ["id", "amt", "tail"]
    # --no-build updates only this table's snapshot rows and the report.
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    names = [
        r[0]
        for r in conn.execute(
            "SELECT column_name FROM columns WHERE table_id = ? ORDER BY ordinal",
            ("dlf.spark_catalog.dwd.a",),
        )
    ]
    assert names == ["id", "amt", "tail"]
    from tests.test_report import _extract_rockdata

    data, _ = _extract_rockdata(
        (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    )
    report_cols = [
        c["column_name"]
        for c in data["columns"]
        if c["table_id"] == "dlf.spark_catalog.dwd.a"
    ]
    assert report_cols == ["id", "amt", "tail"]
    report_table = next(
        t for t in data["tables"] if t["table_id"] == "dlf.spark_catalog.dwd.a"
    )
    assert report_table["description"] == "新描述"


def test_sync_metadata_rejects_non_dlf_and_missing_tables(tmp_path, monkeypatch):
    cfg = _make_project(tmp_path)
    build(cfg)
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(
        main, ["table", "sync-metadata", "dwd.a", "--json"]
    )
    assert result.exit_code != 0
    assert "DLF" in result.output or "dlf" in result.output
    assert "Traceback" not in result.output

    dlf_cfg = _make_dlf_project(tmp_path / "dlf")
    build(dlf_cfg)
    monkeypatch.chdir(tmp_path / "dlf")
    result = CliRunner().invoke(
        main, ["table", "sync-metadata", "nope.missing", "--json"]
    )
    assert result.exit_code != 0
    assert "not found" in result.output
    assert "Traceback" not in result.output


def test_sync_metadata_reports_missing_aliyun_and_relays_errors(tmp_path, monkeypatch):
    cfg = _built_dlf_project(tmp_path, monkeypatch)
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    result = CliRunner().invoke(main, ["table", "sync-metadata", "dwd.a"])
    assert result.exit_code != 0
    assert "aliyun" in result.output.lower()
    assert "Traceback" not in result.output

    fixture = _fixture()
    fixture["fail_command"] = "list-columns"
    fixture["fail_stderr"] = "permission denied on data map\n"
    _install_fake_aliyun(tmp_path, monkeypatch, fixture)
    result = CliRunner().invoke(main, ["table", "sync-metadata", "dwd.a"])
    assert result.exit_code != 0
    assert "permission denied" in result.output
    assert not (cfg.output_dir / "synced-metadata" / "dlf.spark_catalog.dwd.a.json").exists()


def test_sync_metadata_zero_columns_is_error_and_leaves_old_metadata(tmp_path, monkeypatch):
    cfg = _built_dlf_project(tmp_path, monkeypatch)
    _install_fake_aliyun(
        tmp_path,
        monkeypatch,
        _fixture(
            pages=[
                {
                    "Success": True,
                    "PagingInfo": {
                        "Columns": [],
                        "PageNumber": 1,
                        "PageSize": 100,
                        "TotalCount": 0,
                    },
                }
            ]
        ),
    )
    result = CliRunner().invoke(main, ["table", "sync-metadata", "dwd.a"])
    assert result.exit_code != 0
    assert "no columns" in result.output.lower()
    assert not (cfg.output_dir / "synced-metadata" / "dlf.spark_catalog.dwd.a.json").exists()
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    names = [
        r[0]
        for r in conn.execute(
            "SELECT column_name FROM columns WHERE table_id = ? ORDER BY ordinal",
            ("dlf.spark_catalog.dwd.a",),
        )
    ]
    assert names == ["id", "amt", "extra"]


def test_sync_metadata_dry_run_no_changes_and_no_build(tmp_path, monkeypatch):
    cfg = _built_dlf_project(tmp_path, monkeypatch)
    _install_fake_aliyun(tmp_path, monkeypatch, _fixture())
    synced_path = cfg.output_dir / "synced-metadata" / "dlf.spark_catalog.dwd.a.json"

    dry = CliRunner().invoke(
        main, ["table", "sync-metadata", "dwd.a", "--dry-run", "--json"]
    )
    assert dry.exit_code == 0, dry.output
    dry_payload = json.loads(dry.output)
    assert dry_payload["dry_run"] is True
    assert dry_payload["written"] is False and dry_payload["built"] is False
    assert not synced_path.exists()

    first = CliRunner().invoke(main, ["table", "sync-metadata", "dwd.a", "--json"])
    assert first.exit_code == 0, first.output
    content = synced_path.read_text(encoding="utf-8")

    second = CliRunner().invoke(main, ["table", "sync-metadata", "dwd.a", "--json"])
    assert second.exit_code == 0, second.output
    payload = json.loads(second.output)
    assert payload["written"] is False
    assert payload["built"] is False
    assert payload["changed"] is False
    assert synced_path.read_text(encoding="utf-8") == content


def test_sync_metadata_reports_overlay_masked_descriptions(tmp_path, monkeypatch):
    cfg = _built_dlf_project(tmp_path, monkeypatch)
    overlay_dir = cfg.output_dir / "mdl" / "overlay"
    overlay_dir.mkdir(parents=True, exist_ok=True)
    (overlay_dir / "semantic.yaml").write_text(
        "tables:\n"
        "  dwd.a:\n"
        "    description: 手工表描述\n"
        "    source: human\n"
        "    columns:\n"
        "      id: {description: 人工ID, source: llm}\n",
        encoding="utf-8",
    )
    _install_fake_aliyun(tmp_path, monkeypatch, _fixture())
    result = CliRunner().invoke(main, ["table", "sync-metadata", "dwd.a", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["overlay_masked"] == {"tables": 1, "columns": 1}
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    conn.row_factory = sqlite3.Row
    table = conn.execute(
        "SELECT description, description_source FROM tables WHERE table_id = ?",
        ("dlf.spark_catalog.dwd.a",),
    ).fetchone()
    assert table["description"] == "手工表描述"
    assert table["description_source"] == "human"
    col = conn.execute(
        "SELECT description, description_source FROM columns"
        " WHERE table_id = ? AND column_name = 'id'",
        ("dlf.spark_catalog.dwd.a",),
    ).fetchone()
    assert col["description"] == "人工ID"
    assert col["description_source"] == "llm"


def test_sync_metadata_no_build_updates_only_target_table_and_report(
    tmp_path, monkeypatch
):
    cfg = _built_dlf_project(tmp_path, monkeypatch)
    _install_fake_aliyun(tmp_path, monkeypatch, _fixture())
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    before_ods = conn.execute(
        "SELECT column_name, data_type, description FROM columns"
        " WHERE table_id = 'dlf.spark_catalog.ods.b' ORDER BY ordinal"
    ).fetchall()
    before_tasks = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
    before_lineage = conn.execute(
        "SELECT COUNT(*) FROM column_lineage"
    ).fetchone()[0]
    conn.close()

    result = CliRunner().invoke(
        main, ["table", "sync-metadata", "dwd.a", "--no-build", "--json"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["built"] is False
    assert payload["report_updated"] is True

    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    assert (
        conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == before_tasks
    )
    assert (
        conn.execute("SELECT COUNT(*) FROM column_lineage").fetchone()[0]
        == before_lineage
    )
    assert (
        conn.execute(
            "SELECT column_name, data_type, description FROM columns"
            " WHERE table_id = 'dlf.spark_catalog.ods.b' ORDER BY ordinal"
        ).fetchall()
        == before_ods
    )
    conn.close()

    from tests.test_report import _extract_rockdata

    data, _ = _extract_rockdata(
        (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    )
    dwd_cols = [
        c
        for c in data["columns"]
        if c["table_id"] == "dlf.spark_catalog.dwd.a"
    ]
    assert [c["column_name"] for c in dwd_cols] == ["id", "new_col", "amt"]
    assert dwd_cols[0]["description"] == "旧ID"
    assert all(c["description_source"] == "metadata" for c in dwd_cols)
    table = next(
        t for t in data["tables"] if t["table_id"] == "dlf.spark_catalog.dwd.a"
    )
    assert table["description"] == "新描述"
    assert table["description_source"] == "metadata"


def test_sync_metadata_no_build_repairs_stale_snapshot_when_file_unchanged(
    tmp_path, monkeypatch
):
    cfg = _built_dlf_project(tmp_path, monkeypatch)
    _install_fake_aliyun(tmp_path, monkeypatch, _fixture())
    first = CliRunner().invoke(
        main, ["table", "sync-metadata", "dwd.a", "--no-build", "--json"]
    )
    assert first.exit_code == 0, first.output

    # Simulate a synced file written before its snapshot/report were applied.
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    with conn:
        conn.execute(
            "DELETE FROM columns WHERE table_id = 'dlf.spark_catalog.dwd.a'"
        )
        conn.executemany(
            "INSERT INTO columns(table_id, column_name, data_type, ordinal,"
            " description, description_source, is_canonical)"
            " VALUES (?,?,?,?,?,?,?)",
            [
                ("dlf.spark_catalog.dwd.a", "id", "BIGINT", 0, "旧ID", "metadata", 0),
                ("dlf.spark_catalog.dwd.a", "amt", "DECIMAL(18,2)", 1, "金额", "metadata", 0),
                ("dlf.spark_catalog.dwd.a", "extra", "", 2, "", "", 0),
            ],
        )
        conn.execute(
            "UPDATE tables SET description = '旧表描述', description_source = 'metadata'"
            " WHERE table_id = 'dlf.spark_catalog.dwd.a'"
        )
    conn.close()
    (cfg.output_dir / "report.html").unlink()

    second = CliRunner().invoke(
        main, ["table", "sync-metadata", "dwd.a", "--no-build", "--json"]
    )
    assert second.exit_code == 0, second.output
    payload = json.loads(second.output)
    assert payload["written"] is False
    assert payload["built"] is False
    assert payload["snapshot_updated"] is True
    assert payload["report_updated"] is True
    assert (cfg.output_dir / "report.html").is_file()

    from tests.test_report import _extract_rockdata

    data, _ = _extract_rockdata(
        (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    )
    table = next(
        t for t in data["tables"] if t["table_id"] == "dlf.spark_catalog.dwd.a"
    )
    assert table["description"] == "新描述"
    assert [
        c["column_name"]
        for c in data["columns"]
        if c["table_id"] == "dlf.spark_catalog.dwd.a"
    ] == ["id", "new_col", "amt"]

    # Already consistent: nothing is rewritten.
    third = CliRunner().invoke(
        main, ["table", "sync-metadata", "dwd.a", "--no-build", "--json"]
    )
    assert third.exit_code == 0, third.output
    third_payload = json.loads(third.output)
    assert third_payload["written"] is False
    assert third_payload["snapshot_updated"] is False
    assert third_payload["report_updated"] is False
