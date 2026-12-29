"""Extract embedded Hive/Spark SQL from DataWorks SSH shell scripts.

SSH-type DataWorks nodes store their script in a sibling ``*.ssh.sh`` file
rather than in ``schedule.json`` ``script.content``. Shell wrappers commonly
keep SQL inside double-quoted variables (``ARRAY_SQL[0]="..."``,
``SQL[1]="..."``), ``beeline -e "..."`` arguments, or heredocs. This module
recovers SQL write statements (INSERT/CREATE TABLE/MERGE/DELETE/UPDATE) and
substitutes simple static shell variables (e.g. ``TARGET_DB=...``) so the
existing SQL parser can derive table and column lineage.
"""

from __future__ import annotations

import re

_SQL_WRITE_RE = re.compile(
    r"(?is)\b(?:"
    r"insert\s+(?:overwrite|into)"
    r"|create\s+(?:or\s+replace\s+)?(?:temporary\s+)?table"
    r"|merge\s+into"
    r"|delete\s+from"
    r"|update\s+\S+\s+set"
    r")\b"
)
_ASSIGN_RE = re.compile(
    r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+)$"
)
_VAR_REF_RE = re.compile(
    r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)"
)
_HEREDOC_RE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


def extract_sql_from_ssh(script: str) -> str:
    """Return extracted SQL statements from a DataWorks ``.ssh.sh`` script."""
    variables = _static_variables(script)
    candidates, heredocs = _scan_shell(script)
    chunks: list[str] = []
    for raw in [*candidates, *heredocs]:
        if not _SQL_WRITE_RE.search(raw):
            continue
        sql = _substitute(raw, variables).strip()
        if not sql:
            continue
        if re.match(r"(?is)^submit\s+task\b", sql):
            # StarRocks load-task wrapper, not Hive/Spark SQL.
            continue
        chunks.append(sql)
    return "\n;\n".join(chunks)


def _static_variables(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "--")):
            continue
        match = _ASSIGN_RE.match(stripped)
        if not match:
            continue
        name, value = match.group(1), match.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].strip()
        if not value or "$(" in value or "`" in value or "\n" in value:
            continue
        if ";" in value and not value.endswith(";"):
            continue
        values[name] = value
    for _ in range(4):
        changed = False
        for name in list(values):
            new_value = _VAR_REF_RE.sub(
                lambda m: values.get(m.group(1) or m.group(2), m.group(0)),
                values[name],
            )
            if new_value != values[name]:
                values[name] = new_value
                changed = True
        if not changed:
            break
    return values


def _substitute(text: str, variables: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        if name in variables:
            return variables[name]
        if match.group(2) is not None:
            return "${" + name + "}"
        return match.group(0)

    return _VAR_REF_RE.sub(replace, text)


def _scan_shell(text: str) -> tuple[list[str], list[str]]:
    """Collect shell quoted strings and heredoc bodies from a script."""
    quoted: list[str] = []
    heredocs: list[str] = []
    i = 0
    length = len(text)
    while i < length:
        ch = text[i]
        if ch == "#":
            newline = text.find("\n", i)
            i = length if newline < 0 else newline + 1
            continue
        if ch == "<" and text.startswith("<<", i):
            match = _HEREDOC_RE.match(text, i)
            if match:
                delimiter = match.group(2)
                body_start = text.find("\n", i)
                if body_start >= 0:
                    body: list[str] = []
                    position = body_start + 1
                    found = False
                    for line in text[position:].splitlines(keepends=True):
                        if line.strip() == delimiter:
                            position += len(line)
                            found = True
                            break
                        body.append(line)
                        position += len(line)
                    if found:
                        heredocs.append("".join(body))
                        i = position
                        continue
        if ch in ("'", '"'):
            quote = ch
            j = i + 1
            buffer: list[str] = []
            while j < length:
                current = text[j]
                if quote == '"' and current == "\\" and j + 1 < length:
                    buffer.append(text[j + 1])
                    j += 2
                    continue
                if current == quote:
                    j += 1
                    break
                buffer.append(current)
                j += 1
            quoted.append("".join(buffer))
            i = j
            continue
        i += 1
    return quoted, heredocs
