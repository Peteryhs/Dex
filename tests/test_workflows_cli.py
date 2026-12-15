from __future__ import annotations

import json
from pathlib import Path

import pytest

from dex.main import main
from dex.storage.db import Database
from dex.workflows.compile import compile_events
from dex.workflows.store import export_workflow, import_workflow
from tests.test_workflows_compile import canonical


def stored(db: Database, name: str = "open exam 115") -> int:
    draft = compile_events(name, canonical())
    rec = draft.to_record()
    return db.workflow_save(draft.name, draft.template, rec["slots"], rec["steps"], 100.0)


def test_save_replaces_the_same_template_and_drops_overrides(db: Database) -> None:
    wid = stored(db)
    db.override_set(wid, 3, "n1=117", "MATH 117 Syllabus")
    db.workflow_touch(wid, 200.0)
    again = stored(db, "exam 999 review")  # different template -> a new workflow
    assert again != wid
    same = stored(db)
    assert same == wid and db.override_get(wid, 3, "n1=117") is None
    wf = db.workflow_get(wid)
    assert wf is not None and wf.uses == 1 and wf.created == 100.0
    assert db.workflow_find("EXAM {n1}") is not None and db.workflow_find("exam 115") is not None
    assert db.workflow_delete(wid) is True and db.workflow_get(wid) is None
    assert db.workflow_delete(wid) is False


def test_export_import_round_trip_and_validation(db: Database) -> None:
    wf = db.workflow_get(stored(db))
    assert wf is not None
    data = export_workflow(wf)
    assert data["format"] == "dex-workflow/1" and "id" not in data
    other = Database()
    new_id = import_workflow(other, json.loads(json.dumps(data)))
    got = other.workflow_get(new_id)
    assert got is not None and got.template == "exam {n1}" and got.steps == wf.steps
    for bad, message in [
        ("nope", "not a Dex workflow export"),
        ({**data, "format": "x"}, "not a Dex workflow export"),
        ({**data, "name": ""}, "needs a name"),
        ({**data, "steps": []}, "at least one step"),
        ({**data, "steps": [{"kind": "rm_rf", "descriptor": {}}]}, "unknown kind"),
        ({**data, "steps": [{"kind": "keys"}]}, "missing descriptor"),
        ({**data, "slots": []}, "undeclared slots"),
    ]:
        with pytest.raises(ValueError, match=message):
            import_workflow(other, bad)


def test_workflows_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data = tmp_path / "data"
    monkeypatch.setenv("DEX_DATA_DIR", str(data))
    monkeypatch.setenv("DEX_PORT", "1")
    monkeypatch.chdir(tmp_path)
    assert main(["workflows", "list"]) == 0
    assert "no workflows yet" in capsys.readouterr().out
    db = Database(data / "dex.db")
    stored(db)
    assert main(["workflows", "list"]) == 0
    out = capsys.readouterr().out
    assert "exam {n1}" in out and "4 steps" in out
    assert main(["workflows", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["template"] == "exam {n1}"
    assert main(["workflows", "show", "exam 115"]) == 0
    out = capsys.readouterr().out
    assert "{n1} number (e.g. 115)" in out
    assert "1. open learn.uwaterloo.ca/d2l/home [School]" in out
    assert '2. click "MATH {n1}"  [waits for navigation]' in out
    assert "downloads exam-info.pdf" in out
    assert main(["workflows", "show", "nope"]) == 1
    target = tmp_path / "wf.json"
    assert main(["workflows", "export", "exam 115", "-o", str(target)]) == 0
    capsys.readouterr()
    assert json.loads(target.read_text(encoding="utf-8"))["template"] == "exam {n1}"
    assert main(["workflows", "export", "exam 115"]) == 0
    assert '"format": "dex-workflow/1"' in capsys.readouterr().out
    assert main(["workflows", "delete", "exam 115"]) == 2
    assert main(["workflows", "delete", "exam 115", "--yes"]) == 0
    assert Database(data / "dex.db").workflows_all() == []
    assert main(["workflows", "import", str(target)]) == 0
    assert len(Database(data / "dex.db").workflows_all()) == 1
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    assert main(["workflows", "import", str(bad)]) == 1
    assert main(["workflows", "import", str(tmp_path / "missing.json")]) == 1
