"""Project configuration loading for rockdata."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass(frozen=True)
class ProjectDefaults:
    """Default prefixes used to complete abbreviated table identifiers."""

    datasource: str = "spark_catalog"
    catalog: str = "spark_catalog"
    schema: str = "default"


@dataclass(frozen=True)
class LoggingConfig:
    """Optional logging configuration for CLI/build runs."""

    level: str = "INFO"
    file: str = "logs/rockdata.log"
    console: bool = True
    format: str | None = None


@dataclass(frozen=True)
class Config:
    """Loaded project configuration."""

    name: str
    defaults: ProjectDefaults
    dataworks_dirs: list[Path]
    metadata_files: list[Path]
    metrics_files: list[Path] = field(default_factory=list)
    skip_path_parts: list[str] = field(default_factory=lambda: ["作废流程"])
    output_dir: Path = Path("rockdata-out")
    sql_dialect: str = "spark"
    wren_data_source: str = "spark"
    dataworks_project_id: str = "206597"
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    config_path: Path | None = None


def load_config(path: Path) -> Config:
    """Load a ``rockdata.config.yaml`` file.

    Relative paths inside the config are resolved against the directory
    containing the config file.
    """
    path = Path(path)
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}

    project = raw.get("project") or {}
    sources = raw.get("sources") or {}
    logging_raw = raw.get("logging") or {}

    base = path.resolve().parent

    def _resolve(entry: str) -> Path:
        p = Path(entry)
        return p if p.is_absolute() else base / p

    defaults = ProjectDefaults(
        datasource=str(project.get("default_datasource", "spark_catalog")),
        catalog=str(project.get("default_catalog", "spark_catalog")),
        schema=str(project.get("default_schema", "default")),
    )

    return Config(
        name=str(project.get("name", "")),
        defaults=defaults,
        dataworks_dirs=[_resolve(e) for e in sources.get("dataworks_dirs", [])],
        metadata_files=[_resolve(e) for e in sources.get("metadata_files", [])],
        metrics_files=[_resolve(e) for e in sources.get("metrics_files", [])],
        skip_path_parts=list(sources.get("skip_path_parts", ["作废流程"])),
        output_dir=_resolve(str(raw.get("output_dir", "rockdata-out"))),
        sql_dialect=str(raw.get("sql_dialect", "spark")),
        wren_data_source=str(raw.get("wren_data_source", "spark")),
        dataworks_project_id=str(
            project.get(
                "dataworks_project_id",
                raw.get("dataworks_project_id", "206597"),
            )
        ),
        logging=LoggingConfig(
            level=str(logging_raw.get("level", "INFO")).upper(),
            file=str(logging_raw.get("file", "logs/rockdata.log")),
            console=bool(logging_raw.get("console", True)),
            format=(
                str(logging_raw["format"])
                if logging_raw.get("format") is not None
                else None
            ),
        ),
        config_path=path.resolve(),
    )
