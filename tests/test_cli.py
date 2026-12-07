import json
from pathlib import Path

from examaru.cli import main
from examaru.models import Question, User

FIXTURE = Path(__file__).parent / "fixtures" / "sample_questions.json"


def test_cli_import_and_partial(db, tmp_path, capsys):
    f = tmp_path / "SC-300 questions.json"
    f.write_text(FIXTURE.read_text())
    assert main(["import", str(f)]) == 0
    assert "neu:            3" in capsys.readouterr().out
    part = tmp_path / "SC-300 partial questions.json"
    part.write_text(json.dumps(json.loads(FIXTURE.read_text())[:1]))
    assert main(["import", str(part)]) == 0
    out = capsys.readouterr().out
    assert "partiell" in out and "archiviert:     0" in out
    assert db.query(Question).filter_by(is_archived=True).count() == 0


def test_cli_import_missing_file(db, tmp_path):
    assert main(["import", str(tmp_path / "nope.json")]) == 1


def test_cli_user_create(db, monkeypatch):
    import io
    monkeypatch.setattr("sys.stdin", io.StringIO("longpassword\n"))
    assert main(["user", "create", "neo", "--admin", "--password-stdin"]) == 0
    db.expire_all()
    assert db.query(User).filter_by(username="neo", is_admin=True).count() == 1
