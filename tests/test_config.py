from pathlib import Path
from rockdata.config import load_config

def test_load_config_resolves_relative_paths(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "rockdata.config.yaml").write_text(
        "project:\n  name: demo\n  default_datasource: ds1\n  default_catalog: cat1\nsources:\n  dataworks_dirs: [src]\n  metadata_files: [meta.sql]\noutput_dir: out\n",
        encoding="utf-8")
    cfg = load_config(tmp_path / "rockdata.config.yaml")
    assert cfg.name == "demo" and cfg.defaults.datasource == "ds1"
    assert cfg.dataworks_dirs == [tmp_path / "src"]
    assert cfg.metadata_files == [tmp_path / "meta.sql"]
    assert cfg.output_dir == tmp_path / "out"
    assert cfg.skip_path_parts == ["作废流程"]
    assert cfg.sql_dialect == "spark" and cfg.wren_data_source == "spark"
