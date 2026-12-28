"""rockdata command-line interface.

All commands take ``--config PATH`` (default ``rockdata.config.yaml``) so
they operate on the same project; every command is fully local.
"""

from __future__ import annotations

from pathlib import Path

import click

from rockdata.build import build as build_project
from rockdata.config import load_config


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
    click.echo(f"snapshot written: {db_path}")
