"""Build pipeline: assemble the task graph and lineage graph into a snapshot.

``build`` orchestrates the whole local pipeline: discover DataWorks tasks,
load text metadata, parse each task's SQL (with an incremental parse cache
keyed by source file + content hash), derive task slots and dependencies,
assemble the table/column nodes from parsed lineage plus metadata, and
write everything into one SQLite snapshot. It also loads the semantic
overlay from ``out_dir/mdl/overlay`` (never written by the build), merges
its descriptions (source ``llm``/``human``) into the table/column and
column-lineage rows — overriding metadata-derived descriptions — writes
the generated and effective Wren MDL layers under ``out_dir/mdl``, detects
semantic conflicts and marks canonical fields, and finally builds the FTS5
search documents from the merged rows (plus the closed models) into the
snapshot's ``search_index``. Parsing is deterministic and
fully local: no network or LLM calls happen here.

Three logical stores stay separate in the output database (see
:mod:`rockdata.store`): the task graph, the lineage graph and the parse
cache. Lineage edges default to ``source='parsed'`` and
``verification='unverified'``; intermediate tables never occupy task slots
but do enter the lineage graph; a task with unparsable SQL never aborts
the build — it is recorded in ``unparsed_sql`` instead.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

from rockdata.adapters.dataworks import discover_tasks
from rockdata.adapters.metadata import (
    load_metadata_files,
    load_synced_metadata,
    merge_synced_metadata,
    synced_metadata_dir,
)
from rockdata.config import Config
from rockdata.conflicts import canonical_field_set, detect_conflicts
from rockdata.ids import (
    TableId,
    is_intermediate_table,
    model_name,
    normalize_identifier,
    table_id_from_str,
)
from rockdata.logging import configure_logging, task_location
from rockdata.progress import ProgressDisplay, set_active_progress
from rockdata.mdl import load_overlay, relationships_from_parsed, write_effective_mdl
from rockdata.models import (
    ColumnLineageRow,
    ColumnRow,
    ParsedTask,
    SlotRow,
    TableLineageRow,
    TableMeta,
    TableRow,
    TaskDepRow,
    TaskRecord,
    UnparsedRow,
)
from rockdata.report import write_reports
from rockdata.task_sync import (
    load_synced_task_records,
    merge_synced_tasks,
)
from rockdata.search import build_search_docs
from rockdata.semantic import DESCRIBED_SOURCES, apply_semantic_overlay
from rockdata.sqlparser import parse_task_sql, parsed_from_json, parsed_to_json
from rockdata.store import (
    SCHEMA_VERSION,
    CheckpointStore,
    read_metadata_cache,
    read_source_cache,
    write_metadata_cache,
    write_snapshot,
    write_source_cache,
)

_PARSE_CACHE_VERSION = "4"


def _referenced_table_ids(parsed: ParsedTask) -> set[str]:
    """Table ids a task's parse result depends on (same set as ``_table_ids``)."""
    referenced = {str(table_id) for table_id in parsed.source_tables}
    referenced.update(str(table_id) for table_id in parsed.output_tables)
    for join in parsed.joins:
        referenced.add(str(join.left_table))
        referenced.add(str(join.right_table))
    return referenced


def _schema_name_index(
    table_schemas: dict[str, list[str]],
) -> dict[tuple[str, str], list[str]]:
    """Map ``(schema, table)`` to table ids, mirroring sqlparser's schema map.

    The parser resolves schemas by ``(schema, table)`` only, so every
    metadata entry sharing that pair can influence a referenced table.
    """
    index: dict[tuple[str, str], list[str]] = {}
    for key in sorted(table_schemas):
        parts = key.split(".")
        if len(parts) == 4:
            schema, table = parts[2], parts[3]
        elif len(parts) == 2:
            schema, table = parts[0], parts[1]
        else:
            continue
        index.setdefault((schema, table), []).append(key)
    return index


def _task_fingerprint(
    *,
    source_hash: str,
    parsed: ParsedTask,
    config: Config,
    table_schemas: dict[str, list[str]],
    schema_index: dict[tuple[str, str], list[str]],
) -> str:
    """Per-task parse fingerprint: only this task's own inputs.

    Hashes the task source content, parser/config context and the schemas
    of the tables this task references (nothing global).
    """
    keys: set[str] = set()
    for table_id in _referenced_table_ids(parsed):
        parts = table_id.split(".")
        if len(parts) == 4:
            schema, table = parts[2], parts[3]
        elif len(parts) == 2:
            schema, table = parts[0], parts[1]
        else:
            continue
        keys.update(schema_index.get((schema, table), ()))
    payload = {
        "parser_version": _PARSE_CACHE_VERSION,
        "source_hash": source_hash,
        "defaults": {
            "datasource": config.defaults.datasource,
            "catalog": config.defaults.catalog,
            "schema": config.defaults.schema,
        },
        "dialect": config.sql_dialect,
        "table_schemas": {key: table_schemas[key] for key in sorted(keys)},
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass
class BuildResult:
    """Counters and output location of one build run."""

    tasks: int
    tasks_parsed: int
    tasks_reused: int
    tables: int
    columns: int
    table_edges: int
    column_edges: int
    task_deps: int
    conflicts: int
    unparsed: int
    models: int
    out_dir: Path
    warnings: list[str] = field(default_factory=list)


def build(
    config: Config,
    *,
    force: bool = False,
    workers: int = 10,
    log_level: str | None = None,
    log_file: Path | str | None = None,
) -> BuildResult:
    """Run the full pipeline and write the graph snapshot.

    With ``force=False``, tasks whose source hash, parser/config fingerprint
    and the schemas of the tables they reference match the parse cache are
    reused instead of re-parsed.  Pending tasks are parsed by ``workers``
    threads; each completed task is checkpointed immediately so an
    interrupted build resumes where it left off.
    """
    if workers < 1:
        raise ValueError("workers must be at least 1")
    # Concurrent parsing renders a live progress block on the console; keep
    # log records in the log file only so they cannot disturb that display.
    configure_logging(
        config,
        level=log_level,
        log_file=log_file,
        console=False if workers > 1 else None,
    )
    logger = logging.getLogger("rockdata.build")
    logger.info(
        "starting build project=%s output=%s", config.name, config.output_dir
    )
    logger.debug(
        "build options force=%s dialect=%s", force, config.sql_dialect
    )
    db_path = config.output_dir / "rockdata.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)

    metadata_cache = read_metadata_cache(db_path)
    fresh_metadata_cache: dict[str, str] = {}
    metadata = load_metadata_files(
        config.metadata_files,
        config.defaults,
        cache=metadata_cache,
        fresh_cache=fresh_metadata_cache,
    )
    synced = load_synced_metadata(
        synced_metadata_dir(config.output_dir),
        config.defaults,
        cache=metadata_cache,
        fresh_cache=fresh_metadata_cache,
    )
    synced_tables = merge_synced_metadata(metadata, synced)
    write_metadata_cache(db_path, fresh_metadata_cache)
    logger.info(
        "metadata loaded tables=%d files=%d errors=%d synced_tables=%d"
        " cache_entries=%d",
        len(metadata.tables),
        len(config.metadata_files),
        len(metadata.errors),
        len(synced_tables),
        len(fresh_metadata_cache),
    )
    schedule_errors: list[str] = []
    tasks = discover_tasks(
        config.dataworks_dirs,
        skip_path_parts=config.skip_path_parts,
        default_datasource=config.defaults.datasource,
        errors=schedule_errors,
    )
    logger.info("tasks discovered count=%d", len(tasks))
    synced_task_records, task_sync_warnings = load_synced_task_records(
        config.output_dir
    )
    if synced_task_records:
        tasks = merge_synced_tasks(tasks, synced_task_records)
        logger.info(
            "synced tasks merged count=%d total_tasks=%d",
            len(synced_task_records),
            len(tasks),
        )
    warnings = [*metadata.errors, *schedule_errors, *task_sync_warnings]
    for warning in warnings:
        logger.warning("build warning: %s", warning)
    table_schemas = {
        key: [column.name for column in meta.columns]
        for key, meta in metadata.tables.items()
    }

    # --- parse (incremental) -------------------------------------------------
    cache: dict[str, tuple[str, str]] = {} if force else read_source_cache(db_path)
    parsed_by_task: dict[str, ParsedTask] = {}
    fresh_cache: dict[str, tuple[str, str]] = {}
    schema_index = _schema_name_index(table_schemas)
    logger.debug(
        "parse cache tables=%d cached_files=%d",
        len(table_schemas),
        len(cache),
    )
    tasks_parsed = 0
    tasks_reused = 0
    pending: list[tuple[int, TaskRecord]] = []
    for index, task in enumerate(tasks, start=1):
        cached = cache.get(task.source_file)
        if cached is not None:
            cached_parsed = parsed_from_json(cached[1])
            cache_hash = _task_fingerprint(
                source_hash=task.source_hash,
                parsed=cached_parsed,
                config=config,
                table_schemas=table_schemas,
                schema_index=schema_index,
            )
            if cached[0] == cache_hash:
                parsed_by_task[task.task_id] = cached_parsed
                fresh_cache[task.source_file] = cached
                tasks_reused += 1
                workflow, directory = task_location(task)
                logger.info(
                    "processing task task=%s id=%s type=%s workflow=%s dir=%s"
                    " mode=reused",
                    task.name,
                    task.task_id,
                    task.language or "unknown",
                    workflow or "-",
                    directory,
                )
                continue
        pending.append((index, task))

    checkpoint = CheckpointStore(db_path)
    try:
        checkpoint.clear_progress()
        if pending:
            worker_count = min(workers, len(pending))
            progress = ProgressDisplay(
                total=len(tasks),
                enabled=config.logging.console and sys.stderr.isatty(),
            )
            activated = False
            previous_progress = None
            if progress.enabled:
                previous_progress = set_active_progress(progress)
                activated = True

            stop_event = threading.Event()

            def _parse_chunk(
                worker_id: int,
                chunk: list[tuple[int, TaskRecord]],
            ) -> list[tuple[TaskRecord, str, ParsedTask, str]]:
                worker = f"T{worker_id}"
                chunk_total = len(chunk)
                results: list[tuple[TaskRecord, str, ParsedTask, str]] = []
                for local_index, (_global_index, task) in enumerate(
                    chunk, start=1
                ):
                    if stop_event.is_set():
                        break
                    progress.update(
                        worker_id, local_index, chunk_total, task.name
                    )
                    workflow, directory = task_location(task)
                    logger.info(
                        "processing task task=%s id=%s type=%s workflow=%s"
                        " dir=%s mode=parsed worker=%s",
                        task.name,
                        task.task_id,
                        task.language or "unknown",
                        workflow or "-",
                        directory,
                        worker,
                    )
                    parsed = parse_task_sql(
                        task.sql,
                        config.defaults,
                        table_schemas=table_schemas,
                        dialect=config.sql_dialect,
                    )
                    parsed_json = parsed_to_json(parsed)
                    cache_hash = _task_fingerprint(
                        source_hash=task.source_hash,
                        parsed=parsed,
                        config=config,
                        table_schemas=table_schemas,
                        schema_index=schema_index,
                    )
                    checkpoint.record(
                        source_file=task.source_file,
                        content_hash=cache_hash,
                        parsed_json=parsed_json,
                        worker=worker,
                        task_index=local_index,
                        total_tasks=chunk_total,
                        task_id=task.task_id,
                        task_name=task.name,
                    )
                    results.append((task, cache_hash, parsed, parsed_json))
                return results

            # Split pending tasks into contiguous chunks of (near-)equal size,
            # one chunk per worker, so every thread only handles its own share.
            base_size, extra = divmod(len(pending), worker_count)
            chunks: list[tuple[int, list[tuple[int, TaskRecord]]]] = []
            start = 0
            for chunk_number in range(worker_count):
                size = base_size + (1 if chunk_number < extra else 0)
                chunks.append(
                    (chunk_number + 1, pending[start : start + size])
                )
                start += size

            executor = ThreadPoolExecutor(
                max_workers=worker_count, thread_name_prefix="rockdata-parse"
            )
            futures: dict = {}
            try:
                for worker_id, chunk in chunks:
                    futures[executor.submit(_parse_chunk, worker_id, chunk)] = (
                        worker_id
                    )
                for future in as_completed(futures):
                    for task, cache_hash, parsed, parsed_json in future.result():
                        parsed_by_task[task.task_id] = parsed
                        fresh_cache[task.source_file] = (cache_hash, parsed_json)
                        tasks_parsed += 1
            except BaseException:
                stop_event.set()
                for future in futures:
                    future.cancel()
                raise
            finally:
                executor.shutdown(wait=True, cancel_futures=True)
                progress.close()
                if activated:
                    set_active_progress(previous_progress)
    finally:
        checkpoint.close()
    logger.info(
        "tasks parsed total=%d parsed=%d reused=%d",
        len(tasks),
        tasks_parsed,
        tasks_reused,
    )

    # --- assemble graphs -----------------------------------------------------
    slots = _assemble_slots(tasks, parsed_by_task)
    task_deps = _assemble_deps(tasks, parsed_by_task)
    tables, columns = _assemble_tables_columns(
        parsed_by_task, metadata.tables, synced_tables=synced_tables
    )
    table_lineage, column_lineage = _assemble_lineage(tasks, parsed_by_task)
    unparsed = [
        UnparsedRow(
            task_id=task.task_id,
            source_file=task.source_file,
            reason=parsed_by_task[task.task_id].unparsed_reason or "",
        )
        for task in tasks
        if parsed_by_task[task.task_id].unparsed_reason
    ]
    logger.info(
        "graphs assembled slots=%d task_deps=%d tables=%d columns=%d"
        " table_edges=%d column_edges=%d unparsed=%d",
        len(slots),
        len(task_deps),
        len(tables),
        len(columns),
        len(table_lineage),
        len(column_lineage),
        len(unparsed),
    )

    # --- semantic overlay, MDL layers and conflicts --------------------------
    overlay = load_overlay(config.output_dir / "mdl" / "overlay", config.defaults)
    # Merge overlay descriptions (source llm/human) into the assembled rows
    # before MDL generation, effective merge, conflicts and the snapshot.
    tables, columns, column_lineage = apply_semantic_overlay(
        tables=tables, columns=columns, column_lineage=column_lineage, overlay=overlay
    )
    typed_tables = {column.table_id for column in columns if column.data_type}
    models_by_table = {
        table.table_id: model_name(table_id_from_str(table.table_id))
        for table in tables
        if table.table_id in typed_tables
    }
    parsed_relationships = relationships_from_parsed(parsed_by_task, models_by_table)
    effective = write_effective_mdl(
        config.output_dir,
        config=config,
        tables=tables,
        columns=columns,
        relationships=parsed_relationships,
        overlay=overlay,
    )
    logger.info(
        "mdl written models=%d relationships=%d",
        len(models_by_table),
        len(parsed_relationships),
    )

    # Closed models: models whose table description carries human/LLM
    # semantics; they get an extra FTS "model" document.
    closed_models = {
        effective.models[table.table_id]: table.description
        for table in tables
        if table.table_id in effective.models
        and table.description_source in DESCRIBED_SOURCES
    }

    column_expressions: dict[str, list[str]] = {}
    for edge in column_lineage:
        if not edge.expression:
            continue
        column_expressions.setdefault(
            f"{edge.to_table_id}.{edge.to_column}", []
        ).append(edge.expression)
    conflicts = detect_conflicts(
        parsed_relationships=parsed_relationships,
        human_relationships=overlay.human_relationships,
        canonical_decls=overlay.canonical,
        synonym_groups=overlay.synonyms,
        column_expressions=column_expressions,
    )

    canonical_fields = {
        field.lower()
        for field in canonical_field_set(overlay.canonical, overlay.synonyms)
    }
    for column in columns:
        if f"{column.table_id}.{column.column_name}".lower() in canonical_fields:
            column.is_canonical = True
    logger.info("conflicts detected count=%d", len(conflicts))

    write_snapshot(
        db_path,
        tasks=tasks,
        slots=slots,
        task_deps=task_deps,
        tables=tables,
        columns=columns,
        table_lineage=table_lineage,
        column_lineage=column_lineage,
        conflicts=conflicts,
        unparsed=unparsed,
        search_docs=build_search_docs(
            tasks=tasks,
            tables=tables,
            columns=columns,
            closed_models=closed_models,
        ),
        meta={
            "schema_version": SCHEMA_VERSION,
            "build_warnings": json.dumps(warnings, ensure_ascii=False),
            "default_datasource": config.defaults.datasource,
            "default_catalog": config.defaults.catalog,
            "default_schema": config.defaults.schema,
            "config_path": str(config.config_path) if config.config_path else "",
        },
    )
    write_source_cache(db_path, fresh_cache)
    logger.info("snapshot written path=%s", db_path)
    # Offline reports (self-contained HTML force-directed views + markdown)
    # are written last, after the snapshot is complete.
    write_reports(config.output_dir)
    logger.info("reports written output=%s", config.output_dir)
    logger.info(
        "build complete tasks=%d tables=%d columns=%d conflicts=%d warnings=%d",
        len(tasks),
        len(tables),
        len(columns),
        len(conflicts),
        len(warnings),
    )

    return BuildResult(
        tasks=len(tasks),
        tasks_parsed=tasks_parsed,
        tasks_reused=tasks_reused,
        tables=len(tables),
        columns=len(columns),
        table_edges=len(table_lineage),
        column_edges=len(column_lineage),
        task_deps=len(task_deps),
        conflicts=len(conflicts),
        unparsed=len(unparsed),
        models=len(models_by_table),
        out_dir=config.output_dir,
        warnings=warnings,
    )


def _table_ids(parsed_by_task: dict[str, ParsedTask]) -> dict[str, TableId]:
    """All physical tables referenced by any parsed task, keyed by 4-part id."""
    seen: dict[str, TableId] = {}
    for parsed in parsed_by_task.values():
        referenced = [*parsed.source_tables, *parsed.output_tables]
        for join in parsed.joins:
            referenced.append(join.left_table)
            referenced.append(join.right_table)
        for table_id in referenced:
            seen.setdefault(str(table_id), table_id)
    return seen


def _assemble_slots(
    tasks: list[TaskRecord], parsed_by_task: dict[str, ParsedTask]
) -> list[SlotRow]:
    """Task input/output slots: non-intermediate tables only.

    ``upstream_task_id`` is filled only when exactly one other task outputs
    the slotted table; zero or several producers leave it ``None``.
    """
    producers: dict[str, list[str]] = {}
    for task in tasks:
        for table_id in parsed_by_task[task.task_id].output_tables:
            producers.setdefault(str(table_id), []).append(task.task_id)

    slots: list[SlotRow] = []
    for task in sorted(tasks, key=lambda t: t.task_id):
        parsed = parsed_by_task[task.task_id]
        for slot_type, table_ids in (
            ("input", parsed.source_tables),
            ("output", parsed.output_tables),
        ):
            seen: set[str] = set()
            ordered: list[TableId] = []
            for table_id in table_ids:
                if is_intermediate_table(table_id):
                    continue
                key = str(table_id)
                if key in seen:
                    continue
                seen.add(key)
                ordered.append(table_id)
            for ordinal, table_id in enumerate(ordered):
                table_key = str(table_id)
                candidates = [p for p in producers.get(table_key, []) if p != task.task_id]
                slots.append(
                    SlotRow(
                        task_id=task.task_id,
                        slot_type=slot_type,
                        table_id=table_key,
                        upstream_task_id=candidates[0] if len(candidates) == 1 else None,
                        is_intermediate=False,
                        ordinal=ordinal,
                    )
                )
    slots.sort(key=lambda s: (s.task_id, s.slot_type, s.table_id, s.ordinal))
    return slots


def _assemble_deps(
    tasks: list[TaskRecord], parsed_by_task: dict[str, ParsedTask]
) -> list[TaskDepRow]:
    """Derive scheduled and data dependency edges between tasks.

    Scheduled edges follow the DataWorks artifact wiring (node outputs
    consumed as node inputs); data edges connect every producer of a
    non-intermediate table to each of its consumers. A pair that carries
    both is merged into ``both``.
    """
    deps: dict[tuple[str, str], str] = {}

    def _add(producer: str, consumer: str, dep_type: str) -> None:
        if producer == consumer:
            return
        key = (producer, consumer)
        existing = deps.get(key)
        if existing is None:
            deps[key] = dep_type
        elif existing != dep_type:
            deps[key] = "both"

    by_id = {task.task_id: task for task in tasks}
    ordered_tasks = [by_id[tid] for tid in sorted(by_id)]

    # Scheduled edges: artifact -> producer tasks.
    artifact_producers: dict[str, list[str]] = {}
    for task in ordered_tasks:
        for artifact in task.scheduled_outputs:
            artifact_producers.setdefault(artifact, []).append(task.task_id)
    for task in ordered_tasks:
        for artifact in task.scheduled_inputs:
            for producer in artifact_producers.get(artifact, []):
                _add(producer, task.task_id, "scheduled")

    # Data edges: non-intermediate table producers -> consumers.
    producers: dict[str, list[str]] = {}
    consumers: dict[str, list[str]] = {}
    for task in ordered_tasks:
        parsed = parsed_by_task[task.task_id]
        for table_id in parsed.output_tables:
            if not is_intermediate_table(table_id):
                producers.setdefault(str(table_id), []).append(task.task_id)
        for table_id in parsed.source_tables:
            if not is_intermediate_table(table_id):
                consumers.setdefault(str(table_id), []).append(task.task_id)
    for table_key in sorted(set(producers) & set(consumers)):
        for producer in producers[table_key]:
            for consumer in consumers[table_key]:
                _add(producer, consumer, "data")

    return [
        TaskDepRow(from_task_id=frm, to_task_id=to, dep_type=dep_type)
        for (frm, to), dep_type in sorted(deps.items())
    ]


def _assemble_tables_columns(
    parsed_by_task: dict[str, ParsedTask],
    metadata_tables: dict[str, TableMeta],
    synced_tables: set[str] | None = None,
) -> tuple[list[TableRow], list[ColumnRow]]:
    """Assemble lineage-graph nodes from parsed tasks plus text metadata.

    Metadata columns keep their declared type/comment (description source
    ``metadata``); columns that only appear as column-lineage endpoints are
    appended with empty type/description, ordered by name.
    """
    table_ids = _table_ids(parsed_by_task)
    for key, meta in metadata_tables.items():
        table_ids.setdefault(key, meta.table_id)

    tables: list[TableRow] = []
    columns: list[ColumnRow] = []
    for key in sorted(table_ids):
        table_id = table_ids[key]
        meta = metadata_tables.get(key)
        description = meta.description if meta is not None else ""
        tables.append(
            TableRow(
                table_id=key,
                datasource=table_id.datasource,
                catalog=table_id.catalog,
                schema_name=table_id.schema,
                name=table_id.table,
                is_intermediate=is_intermediate_table(table_id),
                description=description,
                description_source="metadata" if description else "",
            )
        )
        known: set[str] = set()
        ordinal = 0
        if meta is not None:
            for column in meta.columns:
                normalized_name = normalize_identifier(column.name)
                if normalized_name in known:
                    continue
                known.add(normalized_name)
                columns.append(
                    ColumnRow(
                        table_id=key,
                        column_name=normalized_name,
                        data_type=column.type,
                        ordinal=ordinal,
                        description=column.comment,
                        description_source="metadata" if column.comment else "",
                    )
                )
                ordinal += 1

    # Inferred columns from column-lineage endpoints.
    inferred: dict[str, set[str]] = {}
    for parsed in parsed_by_task.values():
        for edge in parsed.column_lineage:
            inferred.setdefault(str(edge.from_table), set()).add(edge.from_column)
            inferred.setdefault(str(edge.to_table), set()).add(edge.to_column)
    column_counts: dict[str, int] = {}
    for column in columns:
        column_counts[column.table_id] = column_counts.get(column.table_id, 0) + 1
    for key in sorted(inferred):
        if synced_tables and key in synced_tables:
            # Tables synced from Data Map use exactly the Data Map column
            # list; inferred columns not present there are not appended.
            continue
        meta = metadata_tables.get(key)
        known = (
            {normalize_identifier(c.name) for c in meta.columns}
            if meta is not None
            else set()
        )
        appended = sorted(
            name for name in inferred[key] if normalize_identifier(name) not in known
        )
        if not appended:
            continue
        ordinal = column_counts.get(key, 0)
        for name in appended:
            normalized_name = normalize_identifier(name)
            columns.append(
                ColumnRow(
                    table_id=key,
                    column_name=normalized_name,
                    data_type="",
                    ordinal=ordinal,
                    description="",
                    description_source="",
                )
            )
            ordinal += 1

    columns.sort(key=lambda c: (c.table_id, c.ordinal, c.column_name))
    return tables, columns


def _assemble_lineage(
    tasks: list[TaskRecord], parsed_by_task: dict[str, ParsedTask]
) -> tuple[list[TableLineageRow], list[ColumnLineageRow]]:
    """Flatten parsed table/column lineage into snapshot rows."""
    table_lineage: list[TableLineageRow] = []
    # The SQLite identity is endpoint + task + source. Multiple statements can
    # legitimately transform the same endpoint in different ways, so retain
    # their distinct expressions on one row instead of violating uniqueness.
    expressions: dict[tuple[str, str, str, str, str, str], list[str]] = {}
    for task in sorted(tasks, key=lambda t: t.task_id):
        parsed = parsed_by_task[task.task_id]
        for source, target in parsed.table_lineage:
            table_lineage.append(
                TableLineageRow(
                    from_table_id=str(source),
                    to_table_id=str(target),
                    task_id=task.task_id,
                    source="parsed",
                    verification="unverified",
                )
            )
        for edge in parsed.column_lineage:
            key = (
                str(edge.from_table),
                edge.from_column,
                str(edge.to_table),
                edge.to_column,
                task.task_id,
                "parsed",
            )
            bucket = expressions.setdefault(key, [])
            if edge.expression not in bucket:
                bucket.append(edge.expression)
    column_lineage = [
        ColumnLineageRow(
            from_table_id=key[0],
            from_column=key[1],
            to_table_id=key[2],
            to_column=key[3],
            task_id=key[4],
            expression=";\n".join(expressions[key]),
            source=key[5],
            verification="unverified",
        )
        for key in sorted(expressions)
    ]
    table_lineage = list(
        {
            (
                row.from_table_id,
                row.to_table_id,
                row.task_id,
                row.source,
            ): row
            for row in table_lineage
        }.values()
    )
    table_lineage.sort(
        key=lambda l: (l.from_table_id, l.to_table_id, l.task_id, l.source)
    )
    return table_lineage, column_lineage
