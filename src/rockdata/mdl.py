"""Wren MDL generation, overlay loading and effective merging.

Three directories make up the MDL output under ``out_dir/mdl``:

- ``generated``: derived purely from the graph snapshot (tables, columns,
  parsed join relationships). Regenerated on every build.
- ``overlay``: hand-written YAML files (``semantic.yaml``,
  ``canonical.yaml``, ``relationships.yaml``, ``cubes.yaml``) holding the
  human/LLM semantic layer. Never overwritten by the build.
- ``effective``: generated content merged with the overlay, where human
  relationships replace generated relationships between the same
  (unordered) model pair and overlay descriptions win over metadata ones.

All processing is local and deterministic: no network or LLM calls.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from rockdata.config import ProjectDefaults
from rockdata.ids import (
    TableId,
    field_key,
    model_name,
    normalize_identifier,
    normalize_table_id,
    parse_field_ref,
)
from rockdata.models import (
    CanonicalDecl,
    ColumnRow,
    ParsedTask,
    RelationshipDef,
    SynonymGroup,
    TableRow,
    TransformDesc,
)

VALID_SOURCES = ("llm", "human")

_NON_NAME_CHARS = re.compile(r"[^a-z0-9_]")


class OverlayError(ValueError):
    """Raised when an overlay file cannot be parsed or fails validation."""


@dataclass
class MdlOverlay:
    """The loaded semantic overlay layer.

    ``table_descriptions``/``column_descriptions`` map canonical 4-part
    table/field keys to ``(description, source)`` tuples; ``source`` is
    always ``"llm"`` or ``"human"``.
    """

    table_descriptions: dict[str, tuple[str, str]] = field(default_factory=dict)
    column_descriptions: dict[str, tuple[str, str]] = field(default_factory=dict)
    transforms: list[TransformDesc] = field(default_factory=list)
    synonyms: list[SynonymGroup] = field(default_factory=list)
    canonical: list[CanonicalDecl] = field(default_factory=list)
    human_relationships: list[RelationshipDef] = field(default_factory=list)
    cubes: list[dict] = field(default_factory=list)


@dataclass
class EffectiveMdl:
    """Outcome of merging generated MDL with the overlay.

    ``models`` maps the canonical 4-part table id to its Wren model name
    for every table that produced a model.
    """

    relationships: list[RelationshipDef]
    models: dict[str, str]


# --- Overlay loading ----------------------------------------------------------


def _load_yaml(path: Path) -> object:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise OverlayError(f"{path}: YAML syntax error: {exc}") from exc


def _source(value: object, path: Path, where: str) -> str:
    if not isinstance(value, str) or value not in VALID_SOURCES:
        raise OverlayError(
            f"{path}: {where}: source must be one of {VALID_SOURCES}, got {value!r}"
        )
    return value


def _str(value: object, path: Path, where: str, *, default: str = "") -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise OverlayError(f"{path}: {where}: expected a string, got {value!r}")
    return value


def _table_key(raw: object, defaults: ProjectDefaults, path: Path, where: str) -> str:
    if not isinstance(raw, str):
        raise OverlayError(f"{path}: {where}: expected a table key string, got {raw!r}")
    try:
        return str(normalize_table_id(raw, defaults))
    except ValueError as exc:
        raise OverlayError(f"{path}: {where}: {exc}") from exc


def _field_key(raw: object, defaults: ProjectDefaults, path: Path, where: str) -> str:
    if not isinstance(raw, str):
        raise OverlayError(f"{path}: {where}: expected a field ref string, got {raw!r}")
    try:
        table_id, column = parse_field_ref(raw, defaults)
    except ValueError as exc:
        raise OverlayError(f"{path}: {where}: {exc}") from exc
    return field_key(table_id, column)


def _mapping(value: object, path: Path, where: str) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise OverlayError(f"{path}: {where}: expected a mapping, got {value!r}")
    return value


def _load_semantic(
    overlay_dir: Path, defaults: ProjectDefaults, overlay: MdlOverlay
) -> None:
    path = overlay_dir / "semantic.yaml"
    if not path.is_file():
        return
    raw = _load_yaml(path)
    root = _mapping(raw, path, "semantic.yaml")

    for table_ref, entry in _mapping(root.get("tables"), path, "tables").items():
        where = f"tables[{table_ref!r}]"
        entry_map = _mapping(entry, path, where)
        table_id = _table_key(table_ref, defaults, path, where)
        if "description" in entry_map or "source" in entry_map:
            overlay.table_descriptions[table_id] = (
                _str(entry_map.get("description"), path, f"{where}.description"),
                _source(entry_map.get("source"), path, f"{where}.source"),
            )
        columns = _mapping(entry_map.get("columns"), path, f"{where}.columns")
        for column_ref, column_entry in columns.items():
            column_where = f"{where}.columns[{column_ref!r}]"
            column_map = _mapping(column_entry, path, column_where)
            if not isinstance(column_ref, str):
                raise OverlayError(
                    f"{path}: {column_where}: expected a column name, got {column_ref!r}"
                )
            key = field_key(
                normalize_table_id(table_ref, defaults), normalize_identifier(column_ref)
            )
            overlay.column_descriptions[key] = (
                _str(column_map.get("description"), path, f"{column_where}.description"),
                _source(column_map.get("source"), path, f"{column_where}.source"),
            )

    transforms = root.get("transforms")
    if transforms is not None:
        if not isinstance(transforms, list):
            raise OverlayError(f"{path}: transforms: expected a list, got {transforms!r}")
        for i, entry in enumerate(transforms):
            where = f"transforms[{i}]"
            entry_map = _mapping(entry, path, where)
            for required in ("from", "to", "source"):
                if required not in entry_map:
                    raise OverlayError(f"{path}: {where}: missing {required!r}")
            overlay.transforms.append(
                TransformDesc(
                    from_field=_field_key(entry_map["from"], defaults, path, f"{where}.from"),
                    to_field=_field_key(entry_map["to"], defaults, path, f"{where}.to"),
                    description=_str(
                        entry_map.get("description"), path, f"{where}.description"
                    ),
                    source=_source(entry_map["source"], path, f"{where}.source"),
                )
            )

    synonyms = root.get("synonyms")
    if synonyms is not None:
        if not isinstance(synonyms, list):
            raise OverlayError(f"{path}: synonyms: expected a list, got {synonyms!r}")
        for i, entry in enumerate(synonyms):
            where = f"synonyms[{i}]"
            entry_map = _mapping(entry, path, where)
            fields = entry_map.get("fields")
            if not isinstance(fields, list) or not fields:
                raise OverlayError(
                    f"{path}: {where}: fields must be a non-empty list, got {fields!r}"
                )
            overlay.synonyms.append(
                SynonymGroup(
                    fields=[
                        _field_key(f, defaults, path, f"{where}.fields[{j}]")
                        for j, f in enumerate(fields)
                    ],
                    reason=_str(entry_map.get("reason"), path, f"{where}.reason"),
                )
            )


def _load_canonical(
    overlay_dir: Path, defaults: ProjectDefaults, overlay: MdlOverlay
) -> None:
    path = overlay_dir / "canonical.yaml"
    if not path.is_file():
        return
    raw = _load_yaml(path)
    root = _mapping(raw, path, "canonical.yaml")
    canonical = root.get("canonical_fields")
    if canonical is None:
        return
    if not isinstance(canonical, list):
        raise OverlayError(
            f"{path}: canonical_fields: expected a list, got {canonical!r}"
        )
    for i, entry in enumerate(canonical):
        where = f"canonical_fields[{i}]"
        entry_map = _mapping(entry, path, where)
        if "field" not in entry_map:
            raise OverlayError(f"{path}: {where}: missing 'field'")
        aliases = entry_map.get("aliases")
        if aliases is None:
            aliases = []
        if not isinstance(aliases, list):
            raise OverlayError(f"{path}: {where}.aliases: expected a list, got {aliases!r}")
        overlay.canonical.append(
            CanonicalDecl(
                field=_field_key(entry_map["field"], defaults, path, f"{where}.field"),
                aliases=[
                    _field_key(a, defaults, path, f"{where}.aliases[{j}]")
                    for j, a in enumerate(aliases)
                ],
                reason=_str(entry_map.get("reason"), path, f"{where}.reason"),
            )
        )


def _load_relationships(overlay_dir: Path, overlay: MdlOverlay) -> None:
    path = overlay_dir / "relationships.yaml"
    if not path.is_file():
        return
    raw = _load_yaml(path)
    root = _mapping(raw, path, "relationships.yaml")
    relationships = root.get("relationships")
    if relationships is None:
        return
    if not isinstance(relationships, list):
        raise OverlayError(
            f"{path}: relationships: expected a list, got {relationships!r}"
        )
    for i, entry in enumerate(relationships):
        where = f"relationships[{i}]"
        entry_map = _mapping(entry, path, where)
        for required in ("name", "models", "join_type", "condition"):
            if required not in entry_map:
                raise OverlayError(f"{path}: {where}: missing {required!r}")
        models = entry_map["models"]
        if (
            not isinstance(models, list)
            or len(models) != 2
            or not all(isinstance(m, str) for m in models)
        ):
            raise OverlayError(
                f"{path}: {where}.models: expected exactly two model names, "
                f"got {models!r}"
            )
        overlay.human_relationships.append(
            RelationshipDef(
                name=_str(entry_map["name"], path, f"{where}.name"),
                models=list(models),
                join_type=_str(entry_map["join_type"], path, f"{where}.join_type"),
                condition=_str(entry_map["condition"], path, f"{where}.condition"),
                source="human",
            )
        )


def _load_cubes(overlay_dir: Path, overlay: MdlOverlay) -> None:
    path = overlay_dir / "cubes.yaml"
    if not path.is_file():
        return
    raw = _load_yaml(path)
    root = _mapping(raw, path, "cubes.yaml")
    cubes = root.get("cubes")
    if cubes is None:
        return
    if not isinstance(cubes, list) or not all(isinstance(c, dict) for c in cubes):
        raise OverlayError(f"{path}: cubes: expected a list of cube objects, got {cubes!r}")
    overlay.cubes.extend(cubes)


def load_overlay(overlay_dir: Path, defaults: ProjectDefaults) -> MdlOverlay:
    """Load the overlay layer from ``overlay_dir``.

    Every file is optional; missing files contribute nothing. YAML syntax
    errors, structural mistakes, invalid table/field references and
    disallowed ``source`` values raise :class:`OverlayError` carrying the
    offending file path.
    """
    overlay_dir = Path(overlay_dir)
    overlay = MdlOverlay()
    _load_semantic(overlay_dir, defaults, overlay)
    _load_canonical(overlay_dir, defaults, overlay)
    _load_relationships(overlay_dir, overlay)
    _load_cubes(overlay_dir, overlay)
    return overlay


# --- Relationship derivation --------------------------------------------------


def relationships_from_parsed(
    parsed_by_task: dict[str, ParsedTask], models_by_table: dict[str, str]
) -> list[RelationshipDef]:
    """Derive Wren relationships from parsed joins.

    A join only produces a relationship when both sides have a Wren model
    (i.e. appear in ``models_by_table``). Relationships with identical
    ``(name, condition)`` are merged, unioning their ``task_ids``; the
    result is sorted by ``(name, condition)``.
    """
    merged: dict[tuple[str, str], RelationshipDef] = {}
    for task_id in sorted(parsed_by_task):
        parsed = parsed_by_task[task_id]
        for join in parsed.joins:
            left_key, right_key = str(join.left_table), str(join.right_table)
            if left_key not in models_by_table or right_key not in models_by_table:
                continue
            left_model = models_by_table[left_key]
            right_model = models_by_table[right_key]
            raw_name = (
                f"rel_{left_model}_{'_'.join(join.left_columns)}"
                f"_to_{right_model}_{'_'.join(join.right_columns)}"
            )
            name = _NON_NAME_CHARS.sub("_", raw_name.lower())
            condition = " AND ".join(
                f"{left_model}.{left_column} = {right_model}.{right_column}"
                for left_column, right_column in zip(
                    join.left_columns, join.right_columns
                )
            )
            key = (name, condition)
            existing = merged.get(key)
            if existing is None:
                merged[key] = RelationshipDef(
                    name=name,
                    models=[left_model, right_model],
                    join_type="MANY_TO_ONE",
                    condition=condition,
                    source="parsed",
                    task_ids=[task_id],
                )
            elif task_id not in existing.task_ids:
                existing.task_ids.append(task_id)
    return [merged[key] for key in sorted(merged)]


# --- MDL writing --------------------------------------------------------------


def _typed_columns(columns: list[ColumnRow], table_id: str) -> list[ColumnRow]:
    return sorted(
        (c for c in columns if c.table_id == table_id and c.data_type != ""),
        key=lambda c: (c.ordinal, c.column_name),
    )


def _column_entry(
    column: ColumnRow,
    *,
    description: str,
    is_canonical: bool,
) -> dict:
    properties: dict = {}
    if description:
        properties["description"] = description
    if is_canonical:
        properties["rockdata_canonical"] = True
    return {
        "name": column.column_name,
        "type": column.data_type,
        "is_calculated": False,
        "not_null": False,
        "is_primary_key": False,
        "properties": properties,
    }


def _model_entry(
    table_id: str,
    datasource: str,
    catalog: str,
    schema_name: str,
    name: str,
    description: str,
    columns: list[dict],
) -> dict:
    return {
        "name": model_name(TableId(datasource, catalog, schema_name, name)),
        "properties": {
            "description": description,
            "rockdata_table_id": table_id,
        },
        "table_reference": {"catalog": catalog, "schema": schema_name, "table": name},
        "columns": columns,
        "cached": False,
    }


def _write_yaml(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def _write_models(
    out: Path,
    tables: list[TableRow],
    columns: list[ColumnRow],
    *,
    table_descriptions: dict[str, tuple[str, str]] | None = None,
    column_descriptions: dict[str, tuple[str, str]] | None = None,
    canonical_fields: set[str] | None = None,
) -> dict[str, str]:
    """Write ``models/`` for tables having at least one typed column.

    Returns the ``table_id -> model_name`` mapping for the written models.
    Overlay descriptions (when given) override the snapshot descriptions.
    """
    table_descriptions = table_descriptions or {}
    column_descriptions = column_descriptions or {}
    canonical_fields = canonical_fields or set()
    models_by_table: dict[str, str] = {}
    typed_rows: list[tuple[TableRow, list[ColumnRow]]] = []
    model_owners: dict[str, str] = {}
    for row in sorted(tables, key=lambda t: t.table_id):
        typed = _typed_columns(columns, row.table_id)
        if not typed:
            continue
        name = model_name(
            TableId(row.datasource, row.catalog, row.schema_name, row.name)
        )
        owner = model_owners.get(name)
        if owner is not None and owner != row.table_id:
            raise ValueError(
                f"Wren model name collision for {name!r}: "
                f"{owner} and {row.table_id}; use distinct schema/table names"
            )
        model_owners[name] = row.table_id
        typed_rows.append((row, typed))

    for row, typed in typed_rows:
        column_entries = []
        for column in typed:
            key = f"{row.table_id}.{column.column_name}".lower()
            description = column.description
            overlay_desc = column_descriptions.get(key)
            if overlay_desc is not None:
                description = overlay_desc[0]
            column_entries.append(
                _column_entry(
                    column,
                    description=description,
                    is_canonical=column.is_canonical or key in canonical_fields,
                )
            )
        description = row.description
        overlay_table_desc = table_descriptions.get(row.table_id)
        if overlay_table_desc is not None:
            description = overlay_table_desc[0]
        entry = _model_entry(
            row.table_id,
            row.datasource,
            row.catalog,
            row.schema_name,
            row.name,
            description,
            column_entries,
        )
        _write_yaml(out / "models" / entry["name"] / "metadata.yml", entry)
        models_by_table[row.table_id] = entry["name"]
    return models_by_table


def _write_relationships(out: Path, relationships: list[RelationshipDef]) -> None:
    payload = {
        "relationships": [
            {
                "name": rel.name,
                "models": list(rel.models),
                "join_type": rel.join_type,
                "condition": rel.condition,
            }
            for rel in relationships
        ]
    }
    _write_yaml(out / "relationships.yml", payload)


def _write_cubes(out: Path, cubes: list[dict]) -> None:
    for cube in cubes:
        name = cube.get("name")
        if not isinstance(name, str) or not name:
            continue
        _write_yaml(out / "cubes" / name / "metadata.yml", cube)


def _write_project(out: Path, config) -> None:
    _write_yaml(
        out / "wren_project.yml",
        {
            "schema_version": 5,
            "name": config.name,
            "catalog": config.defaults.catalog,
            "schema": config.defaults.schema,
            "data_source": config.wren_data_source,
        },
    )


def _reset_generated_dir(out: Path) -> None:
    """Remove one generated/effective tree, never the semantic overlay."""
    if out.name == "overlay":
        raise ValueError(f"refusing to clean semantic overlay directory: {out}")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)


def write_generated_mdl(
    generated_dir: Path,
    *,
    config,
    tables: list[TableRow],
    columns: list[ColumnRow],
    relationships: list[RelationshipDef],
    cubes: list[dict] | None = None,
) -> None:
    """Write the generated Wren MDL project into ``generated_dir``.

    Only tables with at least one column carrying a non-empty
    ``data_type`` become Wren models. Relationships are written in Wren
    format (name/models/join_type/condition); cubes, when provided, are
    written verbatim under ``cubes/<name>/metadata.yml``.
    """
    out = Path(generated_dir)
    _reset_generated_dir(out)
    _write_project(out, config)
    _write_models(out, tables, columns)
    _write_relationships(out, relationships)
    if cubes:
        _write_cubes(out, cubes)


def write_effective_mdl(
    out_dir: Path,
    *,
    config,
    tables: list[TableRow],
    columns: list[ColumnRow],
    relationships: list[RelationshipDef],
    overlay,
) -> EffectiveMdl:
    """Write the generated and effective MDL layers under ``out_dir/mdl``.

    The generated layer is (re)written first from the snapshot. The
    effective layer then merges the overlay in: a human relationship
    replaces every generated relationship between the same unordered
    model pair, overlay table/column descriptions override snapshot ones,
    and declared canonical fields are marked on their model columns.
    """
    out_dir = Path(out_dir)
    generated_dir = out_dir / "mdl" / "generated"
    write_generated_mdl(
        generated_dir, config=config, tables=tables, columns=columns,
        relationships=relationships,
    )

    human_relationships = list(overlay.human_relationships)
    human_pairs = {frozenset(rel.models) for rel in human_relationships}
    effective_relationships = [
        rel for rel in relationships if frozenset(rel.models) not in human_pairs
    ] + human_relationships

    effective_dir = out_dir / "mdl" / "effective"
    _reset_generated_dir(effective_dir)
    _write_project(effective_dir, config)
    canonical_fields = {decl.field.lower() for decl in overlay.canonical}
    models_by_table = _write_models(
        effective_dir,
        tables,
        columns,
        table_descriptions=overlay.table_descriptions,
        column_descriptions=overlay.column_descriptions,
        canonical_fields=canonical_fields,
    )
    _write_relationships(effective_dir, effective_relationships)
    if overlay.cubes:
        _write_cubes(effective_dir, overlay.cubes)

    return EffectiveMdl(
        relationships=effective_relationships,
        models=models_by_table,
    )
