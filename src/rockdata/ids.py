"""Table and field identity helpers.

Tables are identified by a lowercase 4-part identifier
``datasource.catalog.schema.table``. Abbreviated forms (2-part =
``schema.table``, 3-part = ``catalog.schema.table``) are completed with the
project defaults.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from rockdata.config import ProjectDefaults


class InvalidTableId(ValueError):
    """Raised when a table identifier is not 2, 3 or 4 dot-separated parts."""


# Catalog aliases treated as the same logical catalog (part 2 of the 4-part id).
_CATALOG_ALIASES = {
    "hive": "spark_catalog",
    "spark_catalog": "spark_catalog",
    "ts_bigdata_dlf": "spark_catalog",
}


def canonical_catalog(catalog: str) -> str:
    """Map known equivalent catalog names to their canonical name."""
    return _CATALOG_ALIASES.get(catalog.lower(), catalog)


@dataclass(frozen=True)
class TableId:
    datasource: str
    catalog: str
    schema: str
    table: str

    def __post_init__(self) -> None:  # noqa: D105
        canonical = canonical_catalog(self.catalog)
        if canonical != self.catalog:
            object.__setattr__(self, "catalog", canonical)

    def __str__(self) -> str:  # noqa: D105
        return f"{self.datasource}.{self.catalog}.{self.schema}.{self.table}"


def normalize_table_id(raw: str, defaults: ProjectDefaults) -> TableId:
    """Normalize an abbreviated table reference to a full 4-part ``TableId``.

    2-part is ``schema.table``, 3-part is ``catalog.schema.table`` and
    4-part is ``datasource.catalog.schema.table``. All parts are
    lowercased. 1-part or >4-part references raise ``InvalidTableId``.
    """
    parts = [p.strip() for p in raw.split(".")]
    if len(parts) == 2:
        schema, table = parts
        datasource, catalog = defaults.datasource, defaults.catalog
    elif len(parts) == 3:
        catalog, schema, table = parts
        datasource = defaults.datasource
    elif len(parts) == 4:
        datasource, catalog, schema, table = parts
    else:
        raise InvalidTableId(
            f"table id must have 2-4 dot-separated parts, got {len(parts)}: {raw!r}"
        )
    if not all(parts):
        raise InvalidTableId(f"table id has empty part(s): {raw!r}")
    return TableId(
        datasource=datasource.lower(),
        catalog=catalog.lower(),
        schema=schema.lower(),
        table=table.lower(),
    )


def table_id_from_str(raw: str) -> TableId:
    """Parse a canonical 4-part table id (no default completion)."""
    parts = raw.split(".")
    if len(parts) != 4 or not all(p.strip() for p in parts):
        raise InvalidTableId(
            f"table id must have exactly 4 dot-separated parts: {raw!r}"
        )
    datasource, catalog, schema, table = (p.strip().lower() for p in parts)
    return TableId(datasource, catalog, schema, table)


def normalize_identifier(raw: str) -> str:
    """Normalize a SQL column identifier for storage and semantic lookups.

    Surrounding matching double quotes/backticks are removed and doubled
    quote characters inside them are unescaped. SQL identifiers are stored
    lowercase so parsed endpoints and text metadata share one identity.
    """
    name = (raw or "").strip()
    if len(name) >= 2 and name[0] == name[-1] and name[0] in ('"', "`"):
        quote = name[0]
        name = name[1:-1].replace(quote * 2, quote)
    return name.lower()


def parse_field_ref(raw: str, defaults: ProjectDefaults) -> tuple[TableId, str]:
    """Parse a field reference into ``(TableId, column)``.

    The column is the segment after the last ``.``; the remaining segments
    are normalized as a (possibly abbreviated) table id.
    """
    table_part, _, column = raw.rpartition(".")
    if not table_part or not column:
        raise InvalidTableId(f"field ref must be <table>.<column>: {raw!r}")
    return normalize_table_id(table_part, defaults), normalize_identifier(column)


def field_key(table_id: TableId, column: str) -> str:
    """Stable string key for a field (table id plus normalized column)."""
    return f"{table_id}.{normalize_identifier(column)}"


_INTERMEDIATE_RE = re.compile(r"^(tmp|temp)(_|$)|(_(tmp|temp))$")


def is_intermediate_table(table_id: TableId) -> bool:
    """True when the schema or table name marks a tmp/temp intermediate table."""
    return bool(
        _INTERMEDIATE_RE.search(table_id.schema)
        or _INTERMEDIATE_RE.search(table_id.table)
    )


_NON_MODEL_CHARS = re.compile(r"[^a-z0-9_]")


def model_name(table_id: TableId) -> str:
    """Wren model name for a table: ``<schema>__<table>`` sanitized."""
    sanitized_schema = _NON_MODEL_CHARS.sub("_", table_id.schema)
    sanitized_table = _NON_MODEL_CHARS.sub("_", table_id.table)
    return f"{sanitized_schema}__{sanitized_table}"
