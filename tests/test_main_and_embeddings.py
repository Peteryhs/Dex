from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from dex.config import Config
from dex.main import main
from dex.nlp.embeddings import OnnxEmbedder, load_embedder
from tests.fakes import FakeAppAdapter
from tests.fixtures.build import build_profile_root


def test_import_main_is_lean() -> None:
    code = """
import sys, tempfile
from pathlib import Path
import dex.main, dex.engine, dex.daemon
from dex.adapters.ui_win import WindowsUi
from dex.adapters.null import NullApps, NullBrowser, NullProcesses
from dex.config import Config
from dex.storage.db import Database
from dex.types import WindowRef
WindowsUi()
cfg = Config(data_dir=Path(tempfile.mkdtemp()))
engine = dex.engine.DexEngine(cfg, Database(), NullApps(), NullProcesses(), NullBrowser(), {})
origin = WindowRef(1, 2, 'notepad', 'Untitled')
for text in ('type hello and press enter', 'click save', 'minimize', 'open spotify'):
    engine.plan(text, origin)
heavy = ('numpy', 'onnxruntime', 'tokenizers', 'tkinter', 'comtypes')
print([m for m in heavy if m in sys.modules])
"""
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_cli_sync_and_dry_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = build_profile_root(tmp_path / "zen")
    (tmp_path / "dex.toml").write_text(
        f"[browser]\ndata_root = '{root}'\n[sites.learn]\nurl = 'https://learn.uwaterloo.ca/'\n"
        "context = 'School'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("DEX_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DEX_MODEL_DIR", str(tmp_path / "nomodels"))
    monkeypatch.setattr(
        "dex.adapters.os_apps.make_app_adapter", lambda config, db=None: FakeAppAdapter()
    )
    cfg = str(tmp_path / "dex.toml")
    assert main(["--config", cfg, "sync"]) == 0
    assert (tmp_path / "data" / "dex.db").is_file()
    capsys.readouterr()
    assert main(["--config", cfg, "run", "open gemini", "--dry-run", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True and data["served_by"] == "in-process"
    assert data["plan"]["steps"][0]["url"] == "https://gemini.google.com/app"
    assert data["plan"]["steps"][0]["kind"] == "url_open"
    assert main(["--config", cfg, "run", "open learn, go to math 117", "--dry-run"]) == 0
    text = capsys.readouterr().out
    assert 'go to "math 117"' in text and "open learn.uwaterloo.ca [School]" in text


def test_load_embedder_none_without_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = Config(data_dir=tmp_path, model_dir=tmp_path / "models")
    assert load_embedder(cfg) is None
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "model_quantized.onnx").write_bytes(b"x")
    assert load_embedder(cfg) is None
    (tmp_path / "models" / "tokenizer.json").write_text("{}")
    monkeypatch.setattr("dex.nlp.embeddings._packages_present", lambda: False)
    assert load_embedder(cfg) is None
    monkeypatch.setattr("dex.nlp.embeddings._packages_present", lambda: True)
    assert isinstance(load_embedder(cfg), OnnxEmbedder)
    cfg.embeddings.enabled = False
    assert load_embedder(cfg) is None


def test_pooling_config(tmp_path: Path) -> None:
    emb = OnnxEmbedder(tmp_path)
    assert emb._read_pooling() == "mean"
    (tmp_path / "pooling.json").write_text(json.dumps({"pooling_mode_cls_token": True}))
    assert emb._read_pooling() == "cls"
    (tmp_path / "pooling.json").write_text(json.dumps({"pooling_mode_mean_tokens": True}))
    assert emb._read_pooling() == "mean"
    assert emb.loaded is False
    emb.unload()
