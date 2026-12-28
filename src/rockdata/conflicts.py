"""Semantic conflict detection over parsed facts and overlay declarations.

Three kinds of signals are compared:

* parsed join relationships (derived from task SQL) vs hand-written overlay
  relationships — ``join_mismatch`` when both sides disagree on the
  condition of the same (unordered) model pair, ``join_ambiguous`` when one
  side alone carries several distinct conditions;
* declared canonical fields vs the field groups formed by canonical
  declarations and synonym groups — ``missing_canonical`` when a group has
  no canonical member, ``non_canonical`` for every non-standard member;
* the SQL expressions producing the fields of one group —
  ``definition_mismatch`` when a group's normalized expressions disagree.

Detected rows are plain data written into the lineage-graph store by the
build pipeline. Everything here is local and deterministic: no network or
LLM calls.
"""

from __future__ import annotations

import re

from rockdata.models import (
    CanonicalDecl,
    ConflictRow,
    RelationshipDef,
    SynonymGroup,
)

_AND_SPLIT = re.compile(r"\s+and\s+")


def normalize_condition(condition: str) -> frozenset:
    """Canonical form of a join condition.

    The text is lowercased and split on ``AND``; each equality clause is
    split on ``=`` and its two sides sorted, so ``m2.b = m1.a`` and
    ``m1.a = m2.b`` normalize to the same frozenset of frozensets. Clauses
    that are not simple equalities are kept verbatim (lowercased) as
    single-element frozensets.
    """
    text = condition.strip().lower()
    if not text:
        return frozenset()
    pairs: list[frozenset[str]] = []
    for clause in _AND_SPLIT.split(text):
        clause = clause.strip()
        if not clause:
            continue
        sides = [side.strip() for side in clause.split("=", 1)]
        if len(sides) == 2 and sides[0] and sides[1]:
            pairs.append(frozenset(sides))
        else:
            pairs.append(frozenset({clause}))
    return frozenset(pairs)


def canonical_field_set(
    canonical_decls: list[CanonicalDecl], synonym_groups: list[SynonymGroup]
) -> set[str]:
    """Fields to mark ``is_canonical``: declared fields plus each group's chosen standard field."""
    canonical_set = {decl.field.lower() for decl in canonical_decls}
    marked = {decl.field for decl in canonical_decls}
    for members in _field_groups(canonical_decls, synonym_groups):
        canon = _group_canon(members, canonical_set)
        if canon is not None:
            marked.add(canon)
    return marked


def detect_conflicts(
    *,
    parsed_relationships: list[RelationshipDef],
    human_relationships: list[RelationshipDef],
    canonical_decls: list[CanonicalDecl],
    synonym_groups: list[SynonymGroup],
    column_expressions: dict[str, list[str]],
) -> list[ConflictRow]:
    """Detect conflicts between parsed facts and overlay declarations.

    Join conflicts come first (ordered by model pair), then field-group
    conflicts (canonical declaration groups followed by synonym groups).
    """
    rows: list[ConflictRow] = []

    parsed_by_pair: dict[frozenset[str], list[RelationshipDef]] = {}
    for rel in parsed_relationships:
        parsed_by_pair.setdefault(frozenset(rel.models), []).append(rel)
    human_by_pair: dict[frozenset[str], list[RelationshipDef]] = {}
    for rel in human_relationships:
        human_by_pair.setdefault(frozenset(rel.models), []).append(rel)

    for pair in sorted(parsed_by_pair.keys() | human_by_pair.keys(), key=sorted):
        parsed_rels = parsed_by_pair.get(pair, [])
        human_rels = human_by_pair.get(pair, [])
        parsed_norm = {normalize_condition(rel.condition) for rel in parsed_rels}
        human_norm = {normalize_condition(rel.condition) for rel in human_rels}
        pair_label = ", ".join(sorted(pair))
        if parsed_rels and human_rels and parsed_norm != human_norm:
            rows.append(
                ConflictRow(
                    kind="join_mismatch",
                    summary=f"解析 join 与人工声明不一致: {pair_label}",
                    evidence=(
                        f"parsed: {'; '.join(_distinct_conditions(parsed_rels))}"
                        f" | human: {'; '.join(_distinct_conditions(human_rels))}"
                    ),
                    canonical_field=None,
                )
            )
        elif len(parsed_norm | human_norm) >= 2:
            parts: list[str] = []
            if parsed_rels:
                parts.append(f"parsed: {'; '.join(_distinct_conditions(parsed_rels))}")
            if human_rels:
                parts.append(f"human: {'; '.join(_distinct_conditions(human_rels))}")
            rows.append(
                ConflictRow(
                    kind="join_ambiguous",
                    summary=f"同一模型对存在多个不同 join 条件: {pair_label}",
                    evidence=" | ".join(parts),
                    canonical_field=None,
                )
            )

    canonical_set = {decl.field.lower() for decl in canonical_decls}
    expr_lookup: dict[str, list[str]] = {}
    for key, expressions in column_expressions.items():
        bucket = expr_lookup.setdefault(key.strip().lower(), [])
        bucket.extend(e for e in expressions if e and e.strip())
    for members in _field_groups(canonical_decls, synonym_groups):
        rows.extend(_group_conflicts(members, canonical_set, expr_lookup))
    return rows


# --- internals ------------------------------------------------------------------


def _distinct_conditions(rels: list[RelationshipDef]) -> list[str]:
    """Raw conditions deduplicated by normalized form, order preserved."""
    seen: set[frozenset] = set()
    out: list[str] = []
    for rel in rels:
        norm = normalize_condition(rel.condition)
        if norm in seen:
            continue
        seen.add(norm)
        out.append(rel.condition.strip())
    return out


def _field_groups(
    canonical_decls: list[CanonicalDecl], synonym_groups: list[SynonymGroup]
) -> list[list[str]]:
    """Field groups from canonical declarations and synonym groups.

    Members are deduplicated preserving order (case-insensitively);
    identical groups are emitted once.
    """
    raw_groups = [[decl.field, *decl.aliases] for decl in canonical_decls] + [
        list(syn.fields) for syn in synonym_groups
    ]
    groups: list[list[str]] = []
    seen: set[frozenset[str]] = set()
    for members in raw_groups:
        deduped: list[str] = []
        member_seen: set[str] = set()
        for member in members:
            key = member.strip().lower()
            if not key or key in member_seen:
                continue
            member_seen.add(key)
            deduped.append(member.strip())
        if not deduped or frozenset(member_seen) in seen:
            continue
        seen.add(frozenset(member_seen))
        groups.append(deduped)

    # Connected declarations describe one semantic field group. Union by
    # normalized field key, then retain first-seen member/group ordering.
    parent: dict[str, str] = {}
    display: dict[str, str] = {}
    ordered_keys: list[str] = []

    def _find(key: str) -> str:
        parent.setdefault(key, key)
        root = key
        while parent[root] != root:
            root = parent[root]
        while parent[key] != key:
            next_key = parent[key]
            parent[key] = root
            key = next_key
        return root

    def _union(left: str, right: str) -> None:
        left_root, right_root = _find(left), _find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    for members in groups:
        keys = [member.strip().lower() for member in members]
        for member, key in zip(members, keys):
            if key not in parent:
                parent[key] = key
                display[key] = member
                ordered_keys.append(key)
        for key in keys[1:]:
            _union(keys[0], key)

    merged: dict[str, list[str]] = {}
    for key in ordered_keys:
        merged.setdefault(_find(key), []).append(display[key])
    return list(merged.values())


def _group_canon(members: list[str], canonical_set: set[str]) -> str | None:
    """The group's standard field: the alphabetically first canonical member."""
    candidates = [member for member in members if member.lower() in canonical_set]
    if not candidates:
        return None
    return sorted(candidates, key=str.lower)[0]


def _split_field(member: str) -> tuple[str, str]:
    """Split a 5-part field key into its 4-part table id and column name."""
    table_part, _, column = member.rpartition(".")
    return table_part, column


def _normalize_expr(expr: str) -> str:
    return "".join(expr.split()).lower()


def _group_conflicts(
    members: list[str],
    canonical_set: set[str],
    expr_lookup: dict[str, list[str]],
) -> list[ConflictRow]:
    canon = _group_canon(members, canonical_set)
    rows: list[ConflictRow] = []

    if canon is None:
        rows.append(
            ConflictRow(
                kind="missing_canonical",
                summary="语义等价的字段未指定标准字段",
                evidence="fields: " + "; ".join(members),
                canonical_field=None,
            )
        )
    else:
        candidates = [member for member in members if member.lower() in canonical_set]
        multiple = len(candidates) > 1
        for member in members:
            if member.lower() == canon.lower():
                continue
            table_part, column = _split_field(member)
            rows.append(
                ConflictRow(
                    kind="non_canonical",
                    table_id=table_part,
                    column_name=column,
                    summary=f"{member} 不是标准字段，标准字段为 {canon}",
                    evidence=(
                        "多个标准字段声明: "
                        + ", ".join(sorted(c.lower() for c in candidates))
                        if multiple
                        else ""
                    ),
                    canonical_field=canon,
                )
            )

    exprs: list[tuple[str, str]] = []
    distinct: set[str] = set()
    for member in members:
        for expr in expr_lookup.get(member.lower(), []):
            norm = _normalize_expr(expr)
            if not norm:
                continue
            distinct.add(norm)
            pair = (member, expr.strip())
            if pair not in exprs:
                exprs.append(pair)
    if len(distinct) > 1:
        rows.append(
            ConflictRow(
                kind="definition_mismatch",
                summary="语义等价字段组的定义表达式不一致",
                evidence="; ".join(f"{member}: {expr}" for member, expr in exprs),
                canonical_field=canon,
            )
        )
    return rows
