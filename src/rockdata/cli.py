"""rockdata command-line interface.

All commands take ``--config PATH`` (default ``rockdata.config.yaml``) so
they operate on the same project; every command is fully local.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from pathlib import Path

import click

from rockdata.build import build as build_project
from rockdata.config import load_config
from rockdata.export import export_cypher, export_json
from rockdata.metadata_sync import (
    SyncMetadataError,
    apply_synced_metadata_to_snapshot,
    sync_table_metadata,
)
from rockdata.metrics import (
    MetricError,
    import_metrics,
    metric_list,
    metric_search,
    metric_show,
)
from rockdata.query import (
    QueryError,
    lineage_field,
    lineage_table,
    mdl_joins,
    mdl_show,
    show_field,
    show_table,
    show_task,
    sql_query,
    task_deps,
)
from rockdata.search import search as run_search
from rockdata.task_sync import (
    SyncTaskError,
    lightweight_update_tasks,
    sync_task_definition,
)
from rockdata.semantic import pending_semantics

_CONFLICT_FIELDS = (
    "id",
    "kind",
    "table_id",
    "column_name",
    "related_table_id",
    "related_column",
    "summary",
    "evidence",
    "canonical_field",
)


def _print_json(payload: object) -> None:
    click.echo(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _query_config(config_path: Path):
    """Load the project config and verify the snapshot exists."""
    config = load_config(config_path)
    db_path = config.output_dir / "rockdata.db"
    if not db_path.is_file():
        raise click.ClickException(
            f"snapshot not found: {db_path} (run 'rockdata build' first)"
        )
    return config


@click.group()
def main() -> None:
    """rockdata: build and query a local data-warehouse knowledge graph."""


@main.command()
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option("--force", is_flag=True, help="Ignore the parse cache and re-parse everything.")
@click.option(
    "--workers",
    "--concurrency",
    "workers",
    type=click.IntRange(min=1),
    default=10,
    show_default=True,
    help="Number of threads used to parse tasks concurrently.",
)
@click.option(
    "--log-level",
    type=click.Choice(
        ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"], case_sensitive=False
    ),
    default=None,
    help="Override the configured log level.",
)
@click.option(
    "--log-file",
    type=click.Path(path_type=Path),
    default=None,
    help="Override the configured log file path.",
)
@click.option("--json", "as_json", is_flag=True, help="Print build results as JSON.")
def build(
    config_path: Path,
    force: bool,
    workers: int,
    log_level: str | None,
    log_file: Path | None,
    as_json: bool,
) -> None:
    """Build the graph snapshot (out_dir/rockdata.db)."""
    config = load_config(config_path)
    result = build_project(
        config,
        force=force,
        workers=workers,
        log_level=log_level,
        log_file=log_file,
    )
    db_path = config.output_dir / "rockdata.db"
    if as_json:
        payload = asdict(result)
        payload["project"] = config.name
        payload["outputs"] = {
            "snapshot": str(db_path),
            "report_html": str(config.output_dir / "report.html"),
            "report_md": str(config.output_dir / "report.md"),
            "mdl_generated": str(config.output_dir / "mdl" / "generated"),
            "mdl_effective": str(config.output_dir / "mdl" / "effective"),
        }
        _print_json(payload)
        return
    click.echo(f"project: {config.name}")
    click.echo(
        f"tasks: {result.tasks} (parsed {result.tasks_parsed},"
        f" reused {result.tasks_reused}, unparsed {result.unparsed})"
    )
    click.echo(
        f"tables: {result.tables}, columns: {result.columns},"
        f" table edges: {result.table_edges}, column edges: {result.column_edges}"
    )
    click.echo(f"task deps: {result.task_deps}, conflicts: {result.conflicts}")
    click.echo(f"models: {result.models}")
    click.echo(f"warnings: {len(result.warnings)}")
    for warning in result.warnings:
        click.echo(f"  warning: {warning}")
    click.echo(f"snapshot written: {db_path}")


@main.command()
@click.argument("query")
@click.option(
    "--limit",
    type=int,
    default=20,
    show_default=True,
    help="Maximum number of results.",
)
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option("--json", "as_json", is_flag=True, help="Print results as JSON.")
def search(query: str, limit: int, config_path: Path, as_json: bool) -> None:
    """Search tasks, tables, columns and models by name or full text."""
    config = load_config(config_path)
    db_path = config.output_dir / "rockdata.db"
    if not db_path.is_file():
        raise click.ClickException(
            f"snapshot not found: {db_path} (run 'rockdata build' first)"
        )
    results = run_search(config.output_dir, query, limit)
    if as_json:
        click.echo(json.dumps(results, ensure_ascii=False, indent=2))
        return
    if not results:
        click.echo("no matches")
        return
    for row in results:
        click.echo(f"[{row['kind']}] {row['key']}")
        if row["name"] and row["name"] != row["key"]:
            click.echo(f"    name: {row['name']}")
        click.echo(f"    {row['snippet']}")


@main.group()
def semantic() -> None:
    """Semantic completion helpers (overlay pending items)."""


@semantic.command("pending")
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option(
    "--tables",
    "table_patterns",
    multiple=True,
    required=True,
    help="fnmatch pattern of tables to inspect (repeatable); matched against"
    " the 4-part table id, schema.table and catalog.schema.table.",
)
@click.option("--json", "as_json", is_flag=True, help="Print as JSON (default).")
def semantic_pending(
    config_path: Path, table_patterns: tuple[str, ...], as_json: bool
) -> None:
    """List missing semantics (descriptions/transform notes) for given tables."""
    config = load_config(config_path)
    db_path = config.output_dir / "rockdata.db"
    if not db_path.is_file():
        raise click.ClickException(
            f"snapshot not found: {db_path} (run 'rockdata build' first)"
        )
    result = pending_semantics(config.output_dir, config.defaults, list(table_patterns))
    click.echo(json.dumps(result, ensure_ascii=False, indent=2))


@main.group()
def conflict() -> None:
    """Inspect semantic conflicts recorded in the snapshot."""


@conflict.command("list")
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option("--kind", default=None, help="Only show conflicts of this kind.")
@click.option("--json", "as_json", is_flag=True, help="Print conflicts as JSON.")
def conflict_list(config_path: Path, kind: str | None, as_json: bool) -> None:
    """List conflicts from the snapshot (out_dir/rockdata.db)."""
    config = load_config(config_path)
    db_path = config.output_dir / "rockdata.db"
    if not db_path.is_file():
        raise click.ClickException(
            f"snapshot not found: {db_path} (run 'rockdata build' first)"
        )
    query = (
        "SELECT id, kind, table_id, column_name, related_table_id, related_column,"
        " summary, evidence, canonical_field FROM conflicts"
    )
    params: list[str] = []
    if kind:
        query += " WHERE kind = ?"
        params.append(kind)
    query += " ORDER BY id"
    conn = sqlite3.connect(db_path)
    try:
        rows = [
            dict(zip(_CONFLICT_FIELDS, row))
            for row in conn.execute(query, params).fetchall()
        ]
    finally:
        conn.close()

    if as_json:
        click.echo(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    if not rows:
        click.echo("no conflicts found")
        return
    for row in rows:
        click.echo(f"[{row['id']}] {row['kind']}")
        if row["table_id"] or row["column_name"]:
            click.echo(f"    field: {row['table_id']}.{row['column_name']}")
        click.echo(f"    summary: {row['summary']}")
        if row["evidence"]:
            click.echo(f"    evidence: {row['evidence']}")
        if row["canonical_field"]:
            click.echo(f"    canonical: {row['canonical_field']}")


@main.group()
def table() -> None:
    """Inspect tables and their columns."""


@table.command("show")
@click.argument("table_ref")
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
def table_show(table_ref: str, config_path: Path, as_json: bool) -> None:
    """Show a table with its columns, producing and consuming tasks."""
    config = _query_config(config_path)
    try:
        result = show_table(config.output_dir, table_ref, config.defaults)
    except QueryError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        _print_json(result)
        return
    t = result["table"]
    click.echo(f"table: {t['table_id']}")
    if t["description"]:
        click.echo(f"  description: {t['description']}")
    click.echo(f"  columns ({len(result['columns'])}):")
    for col in result["columns"]:
        suffix = " (canonical)" if col["is_canonical"] else ""
        click.echo(f"    - {col['column_name']} {col['data_type']}{suffix}")
    for label, key in (
        ("producing tasks", "producing_tasks"),
        ("consuming tasks", "consuming_tasks"),
    ):
        tasks = result[key]
        if tasks:
            names = ", ".join(f"{t['task_id']} ({t['task_name']})" for t in tasks)
            click.echo(f"  {label}: {names}")
        else:
            click.echo(f"  {label}: none")


@table.command("sync-metadata")
@click.argument("table_ref")
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Fetch metadata and print the change summary without writing or building.",
)
@click.option(
    "--no-build",
    is_flag=True,
    help="Write the synced metadata file but skip the incremental build.",
)
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
def table_sync_metadata(
    table_ref: str,
    config_path: Path,
    dry_run: bool,
    no_build: bool,
    as_json: bool,
) -> None:
    """Fetch one DLF table's metadata from Data Map via the aliyun CLI."""
    config = _query_config(config_path)
    try:
        result = sync_table_metadata(config, table_ref, dry_run=dry_run)
    except SyncMetadataError as exc:
        raise click.ClickException(str(exc)) from exc

    if not dry_run:
        if no_build:
            try:
                report = apply_synced_metadata_to_snapshot(
                    config, result["table_id"]
                )
            except SyncMetadataError as exc:
                raise click.ClickException(str(exc)) from exc
            result["snapshot_updated"] = bool(report["snapshot_updated"])
            result["report_updated"] = bool(report["report_updated"])
            result["report"] = report
        elif result["written"]:
            build_result = build_project(config)
            result["built"] = True
            result["build"] = {
                "tasks": build_result.tasks,
                "tasks_parsed": build_result.tasks_parsed,
                "tasks_reused": build_result.tasks_reused,
                "tables": build_result.tables,
                "columns": build_result.columns,
                "warnings": build_result.warnings,
            }

    if as_json:
        _print_json(result)
        return

    changes = result["changes"]
    prefix = "[dry-run] " if dry_run else ""
    if dry_run:
        click.echo(f"{prefix}table: {result['table_id']}")
        click.echo(
            f"{prefix}description changed: "
            f"{'yes' if changes['table_description_changed'] else 'no'}"
        )
        click.echo(
            f"{prefix}columns added={len(changes['columns_added'])} "
            f"updated={len(changes['columns_updated'])} "
            f"removed={len(changes['columns_removed'])} "
            f"unchanged={changes['columns_unchanged']} "
            f"reordered={'yes' if changes['columns_reordered'] else 'no'}"
        )
        click.echo(f"{prefix}no files written and build skipped")
        return

    if not result["written"]:
        click.echo(
            f"no metadata changes for {result['table_id']}; "
            "synced file unchanged"
        )
        if result.get("snapshot_updated"):
            click.echo(f"updated snapshot metadata for {result['table_id']}")
        if result.get("report_updated"):
            click.echo(
                f"updated report for this table: {result['report']['report_html']}"
            )
        if result.get("snapshot_updated") or result.get("report_updated"):
            click.echo(
                "run 'rockdata build' to refresh lineage, MDL and search index"
            )
        else:
            click.echo("build skipped")
        return
    click.echo(f"wrote synced metadata: {result['synced_file']}")
    click.echo(
        f"table {result['table_id']}: description "
        f"{'updated' if changes['table_description_changed'] else 'unchanged'}, "
        f"columns added={len(changes['columns_added'])} "
        f"updated={len(changes['columns_updated'])} "
        f"removed={len(changes['columns_removed'])} "
        f"unchanged={changes['columns_unchanged']}"
    )
    masked = result["overlay_masked"]
    if masked["tables"] or masked["columns"]:
        click.echo(
            f"overlay overrides: table descriptions={masked['tables']}, "
            f"columns={masked['columns']} (report keeps overlay values)"
        )
    if result["built"]:
        click.echo("incremental build complete; refresh report.html to view changes")
    elif result.get("snapshot_updated") or result.get("report_updated"):
        if result.get("snapshot_updated"):
            click.echo(f"updated snapshot metadata for {result['table_id']}")
        if result.get("report_updated"):
            click.echo(
                f"updated report for this table: {result['report']['report_html']}"
            )
        click.echo(
            "run 'rockdata build' to refresh lineage, MDL and search index"
        )
    else:
        click.echo("run 'rockdata build' to apply changes")


@main.group()
def field() -> None:
    """Inspect fields (columns) and their semantics."""


@field.command("show")
@click.argument("field_ref")
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
def field_show(field_ref: str, config_path: Path, as_json: bool) -> None:
    """Show a field (table.column) with description and conflicts."""
    config = _query_config(config_path)
    try:
        result = show_field(config.output_dir, field_ref, config.defaults)
    except QueryError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        _print_json(result)
        return
    f = result["field"]
    click.echo(f"field: {f['field']}")
    click.echo(f"  type: {f['data_type'] or 'unknown'}")
    if f["description"]:
        click.echo(f"  description: {f['description']} [{f['description_source']}]")
    if f["is_canonical"]:
        click.echo("  canonical: yes")
    conflicts = result["conflicts"]
    if conflicts:
        click.echo(f"  conflicts ({len(conflicts)}):")
        for cf in conflicts:
            click.echo(f"    - [{cf['kind']}] {cf['summary']}")
    else:
        click.echo("  conflicts: none")


@main.group()
def lineage() -> None:
    """Traverse table- and field-level lineage."""


def _echo_lineage(result: dict, *, is_field: bool) -> None:
    click.echo(f"root: {result['root']}")
    for label in ("upstream", "downstream"):
        edges = result[label]
        if not edges:
            click.echo(f"{label}: none")
            continue
        click.echo(f"{label} ({len(edges)}):")
        for e in edges:
            if is_field:
                click.echo(
                    f"  [hop {e['hop']}] {e['from_field']} -> {e['to_field']}"
                    f" (task {e['task_id']} {e['task_name'] or ''})"
                )
                if e["expression"]:
                    click.echo(f"      expression: {e['expression']}")
            else:
                click.echo(
                    f"  [hop {e['hop']}] {e['from_table_id']} -> {e['to_table_id']}"
                    f" (task {e['task_id']} {e['task_name'] or ''})"
                )


@lineage.command("table")
@click.argument("table_ref")
@click.option("--up", type=int, default=1, show_default=True, help="Upstream hops.")
@click.option("--down", type=int, default=1, show_default=True, help="Downstream hops.")
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
def lineage_table_cmd(
    table_ref: str, up: int, down: int, config_path: Path, as_json: bool
) -> None:
    """Show table-level lineage around TABLE_REF."""
    config = _query_config(config_path)
    try:
        result = lineage_table(config.output_dir, table_ref, config.defaults, up=up, down=down)
    except QueryError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        _print_json(result)
        return
    _echo_lineage(result, is_field=False)


@lineage.command("field")
@click.argument("field_ref")
@click.option("--up", type=int, default=1, show_default=True, help="Upstream hops.")
@click.option("--down", type=int, default=1, show_default=True, help="Downstream hops.")
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
def lineage_field_cmd(
    field_ref: str, up: int, down: int, config_path: Path, as_json: bool
) -> None:
    """Show field-level lineage around FIELD_REF (table.column)."""
    config = _query_config(config_path)
    try:
        result = lineage_field(config.output_dir, field_ref, config.defaults, up=up, down=down)
    except QueryError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        _print_json(result)
        return
    _echo_lineage(result, is_field=True)


@main.group()
def task() -> None:
    """Inspect tasks, their slots and dependencies."""


@task.command("show")
@click.argument("task_id")
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
def task_show(task_id: str, config_path: Path, as_json: bool) -> None:
    """Show a task with its input/output slots and dependencies."""
    config = _query_config(config_path)
    try:
        result = show_task(config.output_dir, task_id)
    except QueryError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        _print_json(result)
        return
    t = result["task"]
    click.echo(f"task: {t['task_id']} ({t['name']})")
    for label, key in (
        ("description", "description"),
        ("owner", "owner"),
        ("cron", "cron"),
        ("project_id", "project_id"),
        ("self_task_id", "self_task_id"),
        ("script_id", "script_id"),
        ("path", "path"),
        ("datasource", "datasource"),
        ("language", "language"),
    ):
        if t.get(key):
            click.echo(f"  {label}: {t[key]}")
    for label, key in (("inputs", "input_slots"), ("outputs", "output_slots")):
        slots = result[key]
        if slots:
            click.echo(f"  {label} ({len(slots)}):")
            for s in slots:
                upstream = f" <- {s['upstream_task_id']}" if s["upstream_task_id"] else ""
                click.echo(f"    - {s['table_id']}{upstream}")
        else:
            click.echo(f"  {label}: none")
    deps = result["deps"]
    for label in ("upstream", "downstream"):
        edges = deps[label]
        if edges:
            names = ", ".join(
                f"{e['from_task_id']} -> {e['to_task_id']} ({e['dep_type']})" for e in edges
            )
            click.echo(f"  deps {label}: {names}")
        else:
            click.echo(f"  deps {label}: none")


@task.command("deps")
@click.argument("task_id")
@click.option("--up", type=int, default=1, show_default=True, help="Upstream hops.")
@click.option("--down", type=int, default=1, show_default=True, help="Downstream hops.")
@click.option(
    "--direction",
    type=click.Choice(["both", "up", "down"]),
    default="both",
    show_default=True,
    help="Traversal direction.",
)
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
def task_deps_cmd(
    task_id: str, up: int, down: int, direction: str, config_path: Path, as_json: bool
) -> None:
    """Show task dependency edges around TASK_ID up/down N hops."""
    config = _query_config(config_path)
    try:
        result = task_deps(
            config.output_dir, task_id, up=up, down=down, direction=direction
        )
    except QueryError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        _print_json(result)
        return
    click.echo(f"root: {result['root']}")
    for label in ("upstream", "downstream"):
        edges = result[label]
        if not edges:
            click.echo(f"{label}: none")
            continue
        click.echo(f"{label} ({len(edges)}):")
        for e in edges:
            click.echo(
                f"  [hop {e['hop']}] {e['from_task_id']} -> {e['to_task_id']}"
                f" ({e['dep_type']})"
            )


@task.command("sync")
@click.argument("task_id")
@click.option(
    "--down",
    type=int,
    default=None,
    help="Max downstream hops to sync recursively (default: all; 0 = only this task).",
)
@click.option(
    "--max-tasks",
    type=int,
    default=None,
    help="Maximum number of tasks to fetch (default: unlimited).",
)
@click.option(
    "--workers",
    type=int,
    default=4,
    show_default=True,
    help="Concurrent DataWorks API workers.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Fetch definitions and print per-task diffs without writing or building.",
)
@click.option(
    "--no-build",
    is_flag=True,
    help="Apply synced tasks to snapshot/report lightly without a full build.",
)
@click.option("--project-id", default=None, help="DataWorks project id override.")
@click.option("--file-id", default=None, help="DataWorks file id override.")
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
def task_sync_cmd(
    task_id: str,
    down: int | None,
    max_tasks: int | None,
    workers: int,
    dry_run: bool,
    no_build: bool,
    project_id: str | None,
    file_id: str | None,
    config_path: Path,
    as_json: bool,
) -> None:
    """Sync one DataWorks task definition (and its downstream tasks)."""
    config = load_config(config_path)
    try:
        result = sync_task_definition(
            config,
            task_id,
            down=down,
            max_tasks=max_tasks,
            workers=workers,
            project_id=project_id,
            file_id=file_id,
            dry_run=dry_run,
        )
    except SyncTaskError as exc:
        raise click.ClickException(str(exc)) from exc

    if not dry_run and result["written"]:
        if no_build:
            try:
                light = lightweight_update_tasks(
                    config, result["written_task_ids"]
                )
            except SyncTaskError as exc:
                raise click.ClickException(str(exc)) from exc
            result["lightweight_updated"] = True
            result["lightweight"] = light
            result["report_updated"] = True
        else:
            build_result = build_project(config)
            result["built"] = True
            result["build"] = {
                "tasks": build_result.tasks,
                "tasks_parsed": build_result.tasks_parsed,
                "tasks_reused": build_result.tasks_reused,
                "tables": build_result.tables,
                "columns": build_result.columns,
                "warnings": build_result.warnings,
            }

    if as_json:
        _print_json(result)
        return

    prefix = "[dry-run] " if dry_run else ""
    for entry in result["tasks"]:
        changes = entry["changes"]
        fields = ",".join(changes.get("fields_changed") or []) or "-"
        tags = []
        if changes.get("sql_changed"):
            tags.append("sql")
        if changes.get("scheduled_inputs_changed"):
            tags.append("inputs")
        if changes.get("scheduled_outputs_changed"):
            tags.append("outputs")
        if fields != "-":
            tags.append("fields=" + fields)
        click.echo(
            f"{prefix}{entry['task_id']} {entry['name']} [{entry['status']}]"
            f" {' '.join(tags) if tags else 'no field changes'}"
        )
    click.echo(
        f"tasks fetched={result['fetched']} written={result['written']}"
        f" new={len(result['new_task_ids'])}"
        f" unknown={len(result['unknown_task_ids'])}"
        f" warnings={len(result['warnings'])}"
    )
    for warning in result["warnings"]:
        click.echo(f"warning: {warning}", err=True)
    if result.get("built"):
        click.echo("incremental build complete; refresh report.html to view changes")
    elif result.get("lightweight_updated"):
        click.echo(
            "updated snapshot tasks/lineage and report; run 'rockdata build'"
            " to refresh MDL, conflicts and search index"
        )
    elif not dry_run and not result["written"]:
        click.echo("no task changes; build skipped")


@main.group()
def mdl() -> None:
    """Inspect the effective Wren MDL layer."""


@mdl.command("join")
@click.argument("table_a")
@click.argument("table_b")
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
def mdl_join(table_a: str, table_b: str, config_path: Path, as_json: bool) -> None:
    """Show Wren relationships between the models of TABLE_A and TABLE_B."""
    config = _query_config(config_path)
    try:
        result = mdl_joins(config.output_dir, table_a, table_b, config.defaults)
    except QueryError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        _print_json(result)
        return
    click.echo(f"models: {' <-> '.join(result['models'])}")
    relationships = result["relationships"]
    if not relationships:
        click.echo("relationships: none")
        return
    click.echo(f"relationships ({len(relationships)}):")
    for rel in relationships:
        click.echo(
            f"  - {rel['name']} [{rel['join_type']}] {rel['condition']}"
        )


@mdl.command("show")
@click.argument("ref")
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option("--json", "as_json", is_flag=True, help="Print the model as JSON.")
def mdl_show_cmd(ref: str, config_path: Path, as_json: bool) -> None:
    """Show an effective MDL model (fields, descriptions, relationships)."""
    config = _query_config(config_path)
    try:
        result = mdl_show(config.output_dir, ref, config.defaults)
    except QueryError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        _print_json(result)
        return
    click.echo(f"model: {result['model_name']} (exists={result['model_exists']})")
    if result["table_id"]:
        click.echo(f"  table: {result['table_id']}")
    if result.get("note"):
        click.echo(f"  note: {result['note']}")
    if result["primary_key"]:
        click.echo(f"  primary key: {', '.join(result['primary_key'])}")
    click.echo(f"  columns ({len(result['columns'])}):")
    for column in result["columns"]:
        flags = []
        if column.get("is_primary_key"):
            flags.append("PK")
        if column.get("is_calculated"):
            flags.append("calculated")
        suffix = f" [{'/'.join(flags)}]" if flags else ""
        desc = f" - {column['description']}" if column["description"] else ""
        click.echo(f"    - {column['name']} {column['type']}{suffix}{desc}")
    rels = result["relationships"]
    click.echo(f"  relationships ({len(rels)}):")
    for rel in rels:
        click.echo(f"    - {rel['name']} [{rel['join_type']}] {rel['condition']}")


@main.group()
def metric() -> None:
    """Import and query the metric knowledge base (CSV + overlay)."""


@metric.command("import")
@click.argument(
    "files", nargs=-1, type=click.Path(path_type=Path, exists=False)
)
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
def metric_import_cmd(
    files: tuple[Path, ...], config_path: Path, as_json: bool
) -> None:
    """Parse metrics CSV files (+ overlay), replace metrics tables, refresh report."""
    config = load_config(config_path)
    try:
        result = import_metrics(config, list(files) or None)
    except MetricError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        _print_json(result)
        return
    click.echo(
        f"imported metrics={result['metrics']} records={result['records']}"
        f" rows={result['rows']} files={len(result['files'])}"
    )
    for warning in result["warnings"]:
        click.echo(f"warning: {warning}", err=True)
    click.echo(f"report updated: {result['report_html']}")


@metric.command("search")
@click.argument("query")
@click.option("--limit", type=int, default=20, show_default=True)
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option("--json", "as_json", is_flag=True, help="Print results as JSON.")
def metric_search_cmd(
    query: str, limit: int, config_path: Path, as_json: bool
) -> None:
    """Fuzzy-search metrics by code, name, definition, logic or source."""
    config = load_config(config_path)
    try:
        results = metric_search(config.output_dir, query, limit=limit)
    except MetricError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        _print_json(results)
        return
    if not results:
        click.echo("no metrics found")
        return
    for item in results:
        tables = ",".join(item["source_tables"][:3])
        click.echo(
            f"{item['metric_code']}\t{item['name']}\t{item['metric_type']}"
            f"\t[{tables}]\tscore={item['score']}"
        )
        if item["snippet"]:
            click.echo(f"    {item['snippet']}")


@metric.command("show")
@click.argument("code")
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option("--json", "as_json", is_flag=True, help="Print the metric as JSON.")
def metric_show_cmd(code: str, config_path: Path, as_json: bool) -> None:
    """Show one metric code with all expanded source table/field rows."""
    config = load_config(config_path)
    try:
        result = metric_show(config.output_dir, code, config.defaults)
    except MetricError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        _print_json(result)
        return
    click.echo(f"metric: {result['metric_code']} {result['name']}")
    for label, key in (
        ("L1", "l1"),
        ("L2", "l2"),
        ("类型", "metric_type"),
        ("单位", "unit"),
        ("精度", "precision"),
        ("定义", "definition"),
        ("计算逻辑", "calculation"),
        ("取数逻辑", "fetch_logic"),
    ):
        if result.get(key):
            click.echo(f"  {label}: {result[key]}")
    click.echo(f"  rows ({result['row_count']}):")
    for row in result["rows"]:
        resolution = row["resolution"]
        detail = f" [{resolution['status']}]"
        if resolution["candidates"]:
            cand = resolution["candidates"][0]
            detail += f" -> {cand['table_id']} / {cand['model_name']}"
            if not cand["field_exists"]:
                detail += " (field missing)"
        click.echo(
            f"    - {row['source_table']}.{row['source_field']}{detail}"
        )


@metric.command("list")
@click.option("--l1", default=None, help="Filter by L1 business domain.")
@click.option("--l2", default=None, help="Filter by L2 analysis topic.")
@click.option("--type", "metric_type", default=None, help="Filter by 指标类型.")
@click.option("--source-table", default=None, help="Filter by source table name.")
@click.option("--limit", type=int, default=100, show_default=True)
@click.option("--offset", type=int, default=0, show_default=True)
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option("--json", "as_json", is_flag=True, help="Print rows as JSON.")
def metric_list_cmd(
    l1: str | None,
    l2: str | None,
    metric_type: str | None,
    source_table: str | None,
    limit: int,
    offset: int,
    config_path: Path,
    as_json: bool,
) -> None:
    """List expanded metric rows (metric x source table x source field)."""
    config = load_config(config_path)
    try:
        result = metric_list(
            config.output_dir,
            l1=l1,
            l2=l2,
            metric_type=metric_type,
            source_table=source_table,
            limit=limit,
            offset=offset,
        )
    except MetricError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        _print_json(result)
        return
    click.echo(
        f"metrics rows total={result['total']} limit={result['limit']}"
        f" offset={result['offset']}"
    )
    for row in result["rows"]:
        click.echo(
            f"{row['metric_code']}\t{row['name']}\t{row['source_table']}"
            f".{row['source_field']}\t{row['metric_type']}"
        )


@main.command()
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["cypher", "json", "all"]),
    default="all",
    show_default=True,
    help="Export target format.",
)
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option("--json", "as_json", is_flag=True, help="Print exported paths as JSON.")
def export(fmt: str, config_path: Path, as_json: bool) -> None:
    """Export the graph snapshot to Neo4j Cypher and/or JSON files."""
    config = _query_config(config_path)
    paths: list[Path] = []
    if fmt in ("json", "all"):
        paths.append(export_json(config.output_dir))
    if fmt in ("cypher", "all"):
        paths.extend(export_cypher(config.output_dir))
    if as_json:
        click.echo(json.dumps([str(p) for p in paths], ensure_ascii=False, indent=2))
        return
    for p in paths:
        click.echo(f"export written: {p}")


@main.command()
@click.argument("sql")
@click.option(
    "--limit",
    type=int,
    default=1000,
    show_default=True,
    help="Maximum number of rows returned.",
)
@click.option(
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=Path("rockdata.config.yaml"),
    show_default=True,
    help="Project configuration file.",
)
@click.option("--json", "as_json", is_flag=True, help="Print rows as JSON.")
def sql(sql: str, limit: int, config_path: Path, as_json: bool) -> None:
    """Run a single read-only SELECT against the graph snapshot."""
    config = _query_config(config_path)
    try:
        rows = sql_query(config.output_dir, sql, limit=limit)
    except QueryError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        _print_json(rows)
        return
    if not rows:
        click.echo("no rows")
        return
    headers = list(rows[0].keys())
    click.echo("\t".join(headers))
    for row in rows:
        click.echo("\t".join(str(row[h]) for h in headers))


if __name__ == "__main__":  # pragma: no cover - enables `python -m rockdata.cli`
    main()
