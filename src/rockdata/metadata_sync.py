"""Sync table metadata from DataWorks Data Map through the aliyun CLI.

Only DLF datasource tables are supported. Their Data Map entity ID uses
``dlf-table::ts_bigdata_dlf:<database>::<table>`` (the database is the
table's schema and the table part is its name). Fetched metadata is stored
as one JSON file per table under ``<output_dir>/synced-metadata/`` in the
regular metadata-adapter format; ``rockdata build`` loads those files after
the configured metadata sources and treats their column lists as the full
replacement set for the table.

The module never stores or prints AK/SK values: it shells out to the user's
already configured ``aliyun`` CLI using the current profile/region.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
from dataclasses import dataclass
from pathlib import Path

from rockdata.adapters.metadata import (
    load_metadata_files,
    load_synced_metadata,
    merge_synced_metadata,
    synced_metadata_dir,
)
from rockdata.config import Config
from rockdata.conflicts import canonical_field_set
from rockdata.ids import normalize_identifier
from rockdata.mdl import MdlOverlay, OverlayError, load_overlay
from rockdata.models import ColumnRow, TableRow
from rockdata.query import QueryError, show_table
from rockdata.report import write_reports
from rockdata.semantic import apply_semantic_overlay
from rockdata.store import read_metadata_cache

DLF_CATALOG = "ts_bigdata_dlf"
_COLUMN_PAGE_SIZE = 100
_CLI_TIMEOUT_FLAGS = ["--read-timeout", "60", "--connect-timeout", "10"]
_SUBPROCESS_TIMEOUT_SECONDS = 75


class SyncMetadataError(RuntimeError):
    """Raised when metadata sync cannot fetch or validate Data Map data."""


@dataclass(frozen=True)
class DataMapColumn:
    """One column returned by Data Map ``list-columns``."""

    name: str
    type: str = ""
    comment: str = ""
    position: int | None = None


@dataclass(frozen=True)
class FetchedTableMetadata:
    """Mapped table metadata fetched from Data Map."""

    description: str
    columns: list[DataMapColumn]


def dlf_entity_id(table: dict) -> str:
    """Build the Data Map entity ID for a DLF table row."""
    schema = str(table["schema_name"])
    name = str(table["name"])
    return f"dlf-table::{DLF_CATALOG}:{schema}::{name}"


def _run_aliyun(args: list[str], runner=None) -> dict:
    """Run one ``aliyun dataworks-public ...`` call and parse JSON output."""
    if runner is not None:
        payload = runner(args)
        if isinstance(payload, str):
            payload = json.loads(payload)
        if not isinstance(payload, dict):
            raise SyncMetadataError("data map returned a non-object JSON payload")
        return payload

    aliyun = shutil.which("aliyun")
    if not aliyun:
        raise SyncMetadataError(
            "aliyun CLI not found in PATH; install and configure it first."
        )
    command = [aliyun, *args, *_CLI_TIMEOUT_FLAGS]
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=_SUBPROCESS_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise SyncMetadataError(
            "aliyun CLI timed out while calling Data Map"
        ) from exc
    except OSError as exc:
        raise SyncMetadataError(f"failed to start aliyun CLI: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        command_name = " ".join(args[:2])
        raise SyncMetadataError(
            f"data map request failed ({command_name}): {detail}"
        )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise SyncMetadataError(
            f"data map returned invalid JSON (aliyun {' '.join(args[:2])})"
        ) from exc
    if not isinstance(payload, dict):
        raise SyncMetadataError("data map returned a non-object JSON payload")
    return payload


def _fetch_table_description(entity_id: str, runner=None) -> str:
    payload = _run_aliyun(
        ["dataworks-public", "get-table", "--id", entity_id], runner
    )
    if payload.get("Success") is False:
        raise SyncMetadataError(
            f"data map get-table failed for {entity_id}: "
            f"{payload.get('Message') or 'Success=false'}"
        )
    table = payload.get("Table")
    if not isinstance(table, dict):
        raise SyncMetadataError(f"data map table not found: {entity_id}")
    return str(table.get("Comment") or "")


def _fetch_columns(entity_id: str, runner=None) -> list[DataMapColumn]:
    columns: list[DataMapColumn] = []
    page = 1
    while True:
        payload = _run_aliyun(
            [
                "dataworks-public",
                "list-columns",
                "--table-id",
                entity_id,
                "--page-size",
                str(_COLUMN_PAGE_SIZE),
                "--page-number",
                str(page),
            ],
            runner,
        )
        if payload.get("Success") is False:
            raise SyncMetadataError(
                f"data map list-columns failed for {entity_id}: "
                f"{payload.get('Message') or 'Success=false'}"
            )
        paging = payload.get("PagingInfo")
        if not isinstance(paging, dict):
            paging = {}
        raw_columns = paging.get("Columns")
        if raw_columns is None:
            raw_columns = payload.get("Columns") or []
        if not isinstance(raw_columns, list):
            raise SyncMetadataError(
                f"data map list-columns returned malformed columns for {entity_id}"
            )
        for raw in raw_columns:
            if not isinstance(raw, dict):
                continue
            name = normalize_identifier(str(raw.get("Name") or ""))
            if not name:
                continue
            position_raw = raw.get("Position")
            try:
                position = int(position_raw) if position_raw is not None else None
            except (TypeError, ValueError):
                position = None
            columns.append(
                DataMapColumn(
                    name=name,
                    type=str(raw.get("Type") or ""),
                    comment=str(raw.get("Comment") or ""),
                    position=position,
                )
            )
        total_raw = paging.get("TotalCount")
        try:
            total = int(total_raw) if total_raw is not None else 0
        except (TypeError, ValueError):
            total = 0
        if not raw_columns:
            break
        if total:
            if len(columns) >= total:
                break
        elif len(raw_columns) < _COLUMN_PAGE_SIZE:
            break
        page += 1
        if page > 1000:
            break
    return columns


def fetch_data_map_metadata(entity_id: str, runner=None) -> FetchedTableMetadata:
    """Fetch and map table description + columns from Data Map."""
    description = _fetch_table_description(entity_id, runner)
    raw_columns = _fetch_columns(entity_id, runner)
    if not raw_columns:
        raise SyncMetadataError(
            f"data map returned no columns for table {entity_id}; "
            "existing metadata left unchanged"
        )
    # Stable sort by Position; columns without a Position keep API order.
    indexed = list(enumerate(raw_columns))
    indexed.sort(
        key=lambda item: (
            item[1].position is None,
            item[1].position if item[1].position is not None else 0,
            item[0],
        )
    )
    deduped: list[DataMapColumn] = []
    seen: set[str] = set()
    for _, column in indexed:
        if column.name in seen:
            continue
        seen.add(column.name)
        deduped.append(column)
    return FetchedTableMetadata(description=description, columns=deduped)


def _current_metadata_table(config: Config, table_id: str):
    """Metadata-layer table (configured metadata + existing synced file)."""
    cache = read_metadata_cache(config.output_dir / "rockdata.db")
    base = load_metadata_files(
        config.metadata_files, config.defaults, cache=cache
    )
    synced = load_synced_metadata(
        synced_metadata_dir(config.output_dir), config.defaults, cache=cache
    )
    merge_synced_metadata(base, synced)
    return base.tables.get(table_id)


def _build_synced_payload(
    table_id: str,
    fetched: FetchedTableMetadata,
    old_columns: list[tuple[str, str, str]],
    old_description: str,
) -> dict:
    """Combine fetched values with old metadata fallbacks into adapter JSON."""
    old_by_name = {name: (type_, comment) for name, type_, comment in old_columns}
    columns: list[dict] = []
    for column in fetched.columns:
        old_type, old_comment = old_by_name.get(column.name, ("", ""))
        columns.append(
            {
                "name": column.name,
                "type": column.type or old_type,
                "comment": column.comment or old_comment,
            }
        )
    return {
        "tables": [
            {
                "table": table_id,
                "description": fetched.description or old_description,
                "columns": columns,
            }
        ]
    }


def _diff_metadata(
    old_description: str,
    old_columns: list[tuple[str, str, str]],
    new_description: str,
    new_columns: list[dict],
) -> dict:
    old_map = {name: (type_, comment) for name, type_, comment in old_columns}
    old_order = [name for name, _, _ in old_columns]
    new_order = [str(col["name"]) for col in new_columns]
    added = [name for name in new_order if name not in old_map]
    removed = [name for name in old_order if name not in set(new_order)]
    updated: list[str] = []
    unchanged = 0
    for column in new_columns:
        name = str(column["name"])
        if name not in old_map:
            continue
        old_type, old_comment = old_map[name]
        if old_type != column["type"] or old_comment != column["comment"]:
            updated.append(name)
        else:
            unchanged += 1
    common_old = [name for name in old_order if name in set(new_order)]
    common_new = [name for name in new_order if name in old_map]
    reordered = common_old != common_new
    description_changed = old_description != new_description
    changed = bool(
        description_changed or added or removed or updated or reordered
    )
    return {
        "table_description_changed": description_changed,
        "columns_added": added,
        "columns_removed": removed,
        "columns_updated": updated,
        "columns_unchanged": unchanged,
        "columns_reordered": reordered,
        "changed": changed,
    }


def _overlay_masked(config: Config, table_id: str, description: str, columns: list[dict]) -> dict:
    try:
        overlay = load_overlay(config.output_dir / "mdl" / "overlay", config.defaults)
    except OverlayError:
        overlay = MdlOverlay()
    # Keys in overlay are normalized 4-part table ids, matching snapshot ids.
    canonical_table = table_id.lower()
    tables = 0
    if (
        description
        and canonical_table in overlay.table_descriptions
        and overlay.table_descriptions[canonical_table][0]
    ):
        tables = 1
    column_count = 0
    for column in columns:
        if not column.get("comment"):
            continue
        field = f"{canonical_table}.{column['name']}".lower()
        entry = overlay.column_descriptions.get(field)
        if entry and entry[0]:
            column_count += 1
    return {"tables": tables, "columns": column_count}


def _existing_synced_payload(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _write_synced_payload(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    tmp_path.replace(path)


def sync_table_metadata(
    config: Config,
    table_ref: str,
    *,
    dry_run: bool = False,
    runner=None,
) -> dict:
    """Fetch Data Map metadata for one snapshot table and persist it.

    Returns a JSON-serialisable summary. The caller (CLI) decides whether
    to run an incremental build when ``written`` is true.
    """
    try:
        result = show_table(config.output_dir, table_ref, config.defaults)
    except QueryError as exc:
        raise SyncMetadataError(str(exc)) from exc
    table = result["table"]
    table_id = str(table["table_id"])
    datasource = str(table.get("datasource") or "").lower()
    if datasource != "dlf":
        raise SyncMetadataError(
            "sync-metadata only supports DLF datasource tables: "
            f"{table_id} (datasource={datasource})"
        )

    entity_id = dlf_entity_id(table)
    fetched = fetch_data_map_metadata(entity_id, runner)

    old_meta = _current_metadata_table(config, table_id)
    old_description = old_meta.description if old_meta is not None else ""
    old_columns = (
        [
            (normalize_identifier(column.name), column.type, column.comment)
            for column in old_meta.columns
        ]
        if old_meta is not None
        else []
    )
    payload = _build_synced_payload(
        table_id, fetched, old_columns, old_description
    )
    entry = payload["tables"][0]
    new_description = str(entry["description"])
    new_columns = list(entry["columns"])
    changes = _diff_metadata(
        old_description, old_columns, new_description, new_columns
    )
    masked = _overlay_masked(config, table_id, new_description, new_columns)

    synced_path = synced_metadata_dir(config.output_dir) / f"{table_id}.json"
    existing = _existing_synced_payload(synced_path)
    file_changed = existing != payload
    written = False
    if not dry_run and file_changed:
        _write_synced_payload(synced_path, payload)
        written = True

    return {
        "table_id": table_id,
        "entity_id": entity_id,
        "dry_run": dry_run,
        "changed": changes["changed"],
        "file_changed": file_changed,
        "written": written,
        "built": False,
        "report_updated": False,
        "synced_file": str(synced_path),
        "changes": changes,
        "overlay_masked": masked,
    }


def apply_synced_metadata_to_snapshot(config: Config, table_id: str) -> dict:
    """Apply one synced table's metadata to the snapshot and refresh reports.

    Lightweight single-table update for ``--no-build``: replaces only the
    target table's ``tables``/``columns`` rows (metadata description and
    full column replacement plus semantic overlay and canonical flags,
    mirroring build semantics), then re-renders ``report.html`` and
    ``report.md``. Task parsing and derived stores (MDL, conflicts, search
    index) are left untouched.
    """
    meta = _current_metadata_table(config, table_id)
    if meta is None:
        raise SyncMetadataError(f"synced metadata not found for {table_id}")
    db_path = config.output_dir / "rockdata.db"
    if not db_path.is_file():
        raise SyncMetadataError(f"snapshot not found: {db_path}")
    conn = sqlite3.connect(db_path)
    try:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT table_id, datasource, catalog, schema_name, name,"
            " is_intermediate, description, description_source FROM tables"
            " WHERE table_id = ?",
            (table_id,),
        ).fetchone()
        if row is None:
            raise SyncMetadataError(f"table not found in snapshot: {table_id}")
        table_row = TableRow(
            table_id=row["table_id"],
            datasource=row["datasource"],
            catalog=row["catalog"],
            schema_name=row["schema_name"],
            name=row["name"],
            is_intermediate=bool(row["is_intermediate"]),
            description=meta.description,
            description_source="metadata" if meta.description else "",
        )
        columns: list[ColumnRow] = []
        seen: set[str] = set()
        ordinal = 0
        for column in meta.columns:
            name = normalize_identifier(column.name)
            if name in seen:
                continue
            seen.add(name)
            columns.append(
                ColumnRow(
                    table_id=table_id,
                    column_name=name,
                    data_type=column.type,
                    ordinal=ordinal,
                    description=column.comment,
                    description_source="metadata" if column.comment else "",
                )
            )
            ordinal += 1
        try:
            overlay = load_overlay(
                config.output_dir / "mdl" / "overlay", config.defaults
            )
        except OverlayError:
            overlay = MdlOverlay()
        tables, columns, _ = apply_semantic_overlay(
            tables=[table_row],
            columns=columns,
            column_lineage=[],
            overlay=overlay,
        )
        updated_table = tables[0]
        canonical_fields = {
            field.lower()
            for field in canonical_field_set(overlay.canonical, overlay.synonyms)
        }
        for column in columns:
            if (
                f"{column.table_id}.{column.column_name}".lower()
                in canonical_fields
            ):
                column.is_canonical = True
        existing_cols = [
            (
                c["column_name"],
                c["data_type"],
                c["ordinal"],
                c["description"],
                c["description_source"],
                c["is_canonical"],
            )
            for c in conn.execute(
                "SELECT column_name, data_type, ordinal, description,"
                " description_source, is_canonical FROM columns"
                " WHERE table_id = ? ORDER BY ordinal, column_name",
                (table_id,),
            )
        ]
        target_cols = [
            (
                c.column_name,
                c.data_type,
                c.ordinal,
                c.description,
                c.description_source,
                int(c.is_canonical),
            )
            for c in columns
        ]
        snapshot_updated = (
            existing_cols != target_cols
            or row["description"] != updated_table.description
            or row["description_source"] != updated_table.description_source
        )
        if snapshot_updated:
            with conn:
                conn.execute(
                    "UPDATE tables SET description = ?, description_source = ?"
                    " WHERE table_id = ?",
                    (
                        updated_table.description,
                        updated_table.description_source,
                        table_id,
                    ),
                )
                conn.execute("DELETE FROM columns WHERE table_id = ?", (table_id,))
                conn.executemany(
                    "INSERT INTO columns(table_id, column_name, data_type, ordinal,"
                    " description, description_source, is_canonical)"
                    " VALUES (?,?,?,?,?,?,?)",
                    [(table_id, *values) for values in target_cols],
                )
    finally:
        conn.close()
    html_path = config.output_dir / "report.html"
    md_path = config.output_dir / "report.md"
    report_updated = False
    if snapshot_updated or not html_path.is_file() or not md_path.is_file():
        html_path, md_path = write_reports(config.output_dir)
        report_updated = True
    return {
        "snapshot_updated": snapshot_updated,
        "report_updated": report_updated,
        "report_html": str(html_path),
        "report_md": str(md_path),
        "columns": len(columns),
    }
