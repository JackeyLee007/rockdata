"""rockdata command-line interface.

All commands take ``--config PATH`` (default ``rockdata.config.yaml``) so
they operate on the same project; every command is fully local.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import click

from rockdata.build import build as build_project
from rockdata.config import load_config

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
def build(config_path: Path, force: bool) -> None:
    """Build the graph snapshot (out_dir/rockdata.db)."""
    config = load_config(config_path)
    result = build_project(config, force=force)
    db_path = config.output_dir / "rockdata.db"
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
    click.echo(f"snapshot written: {db_path}")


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
