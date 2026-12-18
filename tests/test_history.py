from datetime import datetime, timezone

import pytest

from injester import changes, history, settings
from injester.catalog.models import Item, Route, Source
from injester.cli import retrieve
from injester.cli.shell import Shell
from injester.export import sync
from injester.sources import dispatch

pytestmark = pytest.mark.skipif(not history.available(), reason="needs git")

V1 = (
    "id,date,payee,amount\n"
    "1,2023-03-01,ACME,100.00\n2,2023-05-10,Globex,250.00\n3,2026-11-01,Initech,75.50\n"
)
# two-year-old row 2 altered, row 1 deleted, a new row 4
V2 = (
    "id,date,payee,amount\n"
    "2,2023-05-10,Globex,990.00\n3,2026-11-01,Initech,75.50\n4,2026-12-01,Hooli,12.00\n"
)


def _replace(path, text, tmp_path):
    fresh = tmp_path / "fresh.csv"
    fresh.write_text(text, encoding="utf-8")
    return sync.replace_file(path, fresh, {"source": "U0009 · Senate", "dataset": "spending"})


def test_only_a_second_version_is_recorded(tmp_path):
    f = tmp_path / "out" / "spending.csv"
    f.parent.mkdir()
    f.write_text(V1, encoding="utf-8")
    assert history.versions(f) == []  # one version: nothing to track
    _replace(f, V1, tmp_path)  # identical re-download
    assert history.versions(f) == []
    _replace(f, V2, tmp_path)
    found = history.versions(f)
    assert [v.kind for v in found] == ["first seen", "updated"]
    # write_text wrote the platform's line endings (CRLF on Windows); history keeps the bytes
    assert history.content(found[0], f).decode().replace("\r\n", "\n") == V1
    assert history.content(found[1], f).decode().replace("\r\n", "\n") == V2
    assert found[1].field("source") == "U0009 · Senate"
    _replace(f, V1, tmp_path)
    assert len(history.versions(f)) == 3


def test_history_ignores_the_users_git_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "not-a-repo"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path))
    f = tmp_path / "a.csv"
    f.write_text(V1, encoding="utf-8")
    _replace(f, V2, tmp_path)
    assert len(history.versions(f)) == 2
    assert not (tmp_path / "not-a-repo").exists()


def test_history_off_and_git_missing(tmp_path, monkeypatch):
    f = tmp_path / "a.csv"
    f.write_text(V1, encoding="utf-8")
    settings.set_history(False)
    stats = _replace(f, V2, tmp_path)
    assert f.read_text(encoding="utf-8") == V2 and not stats.notes
    assert not history.repo_dir().exists()
    settings.set_history(True)
    monkeypatch.setattr(history.shutil, "which", lambda name: None)
    stats = _replace(f, V1, tmp_path)
    assert f.read_text(encoding="utf-8") == V1  # the download still lands
    assert "git isn't installed" in stats.notes[0]


def test_exact_sync_records_removed_files(tmp_path):
    settings.set_sync_mode("exact")
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    (old / "gone.csv").write_text(V1, encoding="utf-8")
    (new / "other.csv").write_text("x\n", encoding="utf-8")
    stats = sync.sync_dir(old, new)
    assert not stats.notes
    found = history.versions(old / "gone.csv")
    assert [v.kind for v in found] == ["first seen", "removed"]
    assert found[-1].size is None


# ---- the comparison and the report ---------------------------------------------------


def test_compare_matches_rows_by_key():
    a = changes.load_table(V1.encode(), "csv")
    b = changes.load_table(V2.encode(), "csv")
    d = changes.compare(a, b)
    assert d.key == ("id",)
    assert [r["id"] for r in d.removed] == ["1"]
    assert [r["id"] for r in d.added] == ["4"]
    assert [(o["id"], cols) for o, _n, cols in d.modified] == [("2", ["amount"])]
    assert changes.date_column(a) == "date"


def test_compare_without_a_key_compares_whole_rows():
    a = changes.load_table(b"name,v\nx,1\nx,1\ny,2\n", "csv")
    b = changes.load_table(b"name,v\nx,1\ny,3\n", "csv")
    d = changes.compare(a, b)
    assert d.key is None
    assert len(d.removed) == 2 and len(d.added) == 1


def test_json_records_are_tables():
    t = changes.load_table(b'{"data": [{"id": 1, "x": {"y": 2}}]}', "json")
    assert t.columns == ["id", "x.y"] and t.rows == [{"id": "1", "x.y": "2"}]


def test_report_flags_old_records(tmp_path):
    f = tmp_path / "spending.csv"
    f.write_text(V1, encoding="utf-8")
    _replace(f, V2, tmp_path)
    out = changes.report(f, tmp_path, now=datetime(2026, 12, 17, tzinfo=timezone.utc))
    assert out.parent == tmp_path and out.name.startswith("injester-changes_spending_")
    md = out.read_text(encoding="utf-8")
    assert "# Change report: spending.csv" in md
    assert "1 added, 1 removed, 1 modified" in md
    assert "2 record(s) dated over a year earlier" in md  # row 1 removed, row 2 edited
    assert "| amount | 250.00 | 990.00 | +740 (+296.0%) |" in md
    assert "**U0009 · Senate**" not in md and "U0009 · Senate" in md
    assert "git --git-dir" in md


def test_report_for_text_files_is_a_line_diff(tmp_path):
    f = tmp_path / "notes.md"
    f.write_text("# A\nline one\n", encoding="utf-8")
    fresh = tmp_path / "n.md"
    fresh.write_text("# A\nline two\n", encoding="utf-8")
    sync.replace_file(f, fresh)
    md = changes.report(f, tmp_path).read_text(encoding="utf-8")
    assert "```diff" in md and "+line two" in md and "-line one" in md


# ---- /check ----------------------------------------------------------------------------


def test_check_offers_a_report_only_with_changes(tmp_path, monkeypatch, capsys):
    f = tmp_path / "spending.csv"
    f.write_text(V1, encoding="utf-8")
    shell = Shell(cwd=tmp_path)
    shell.handle(f"/check {f}")
    assert "change report" not in capsys.readouterr().out.lower()
    _replace(f, V2, tmp_path)
    answers = iter(["no", "yes"])
    monkeypatch.setattr(retrieve.Prompt, "ask", lambda *a, **k: next(answers))
    shell.handle(f"/check {f}")
    assert "changed 1 time" in capsys.readouterr().out
    assert not list(tmp_path.glob("injester-changes_*.md"))
    shell.handle(f"/check {f}")
    assert "Change report written" in capsys.readouterr().out
    assert len(list(tmp_path.glob("injester-changes_*.md"))) == 1


def test_redownload_end_to_end(tmp_path, monkeypatch, capsys):
    state = {"text": V1}

    def fetch_files(item, values, folder, confirm, notes, level=None):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "spending.csv").write_text(state["text"], encoding="utf-8")
        return [folder / "spending.csv"]

    monkeypatch.setattr(dispatch, "fetch_files", fetch_files)
    item = Item(
        Source(code="U0009", id="senate", name="Senate", type="file", local=True),
        Route(name="spending", url="https://x.test/spending.csv"),
    )
    folder = retrieve.download(item, tmp_path, "csv")
    state["text"] = V2
    retrieve.download(item, tmp_path, "csv", yes=True)
    out = capsys.readouterr().out
    assert "1 file changed" in out and "change history" in out
    found = history.versions(folder / "spending.csv")
    assert found[-1].field("source") == "U0009 · Senate"
    assert found[-1].field("values") == ""
