"""Risky paths the first tests left uncovered (found by a branch-coverage review)."""

import subprocess
import sys
from datetime import datetime, timezone

import pytest

from injester import changes, history, settings
from injester.catalog.models import Item, Route, Source
from injester.cli import retrieve
from injester.cli.shell import Shell
from injester.export import sync
from injester.sources import dispatch

needs_git = pytest.mark.skipif(not history.available(), reason="needs git")


def _replace(path, text, tmp_path):
    fresh = tmp_path / "fresh"
    fresh.mkdir(exist_ok=True)
    f = fresh / path.name
    f.write_bytes(text if isinstance(text, bytes) else text.encode())
    return sync.replace_file(path, f, {"source": "S1 · Src"})


# ---- dates are read per column ----------------------------------------------------


def test_us_dates_are_read_month_first_when_the_column_says_so():
    t = changes.load_table(b"id,date\n1,03/04/2024\n2,12/31/2023\n", "csv")
    col, fmt = changes.date_column(t), changes.date_format(t, "date")
    assert col == "date" and fmt == "%m/%d/%Y"
    assert changes.parse_date("03/04/2024", fmt).month == 3


def test_day_first_dates_stay_day_first():
    t = changes.load_table(b"id,data\n1,03/04/2024\n2,31/12/2023\n", "csv")
    assert changes.date_format(t, "data") == "%d/%m/%Y"


# ---- re-downloading a zip that holds one folder -------------------------------------


@pytest.fixture
def zip_with_folder(monkeypatch):
    calls = []

    def fetch_files(item, values, folder, confirm, notes, level=None):
        calls.append(values)
        (folder / "data").mkdir(parents=True, exist_ok=True)
        (folder / "data" / "a.csv").write_text("x\n1\n", encoding="utf-8")
        return [folder / "data" / "a.csv"]

    monkeypatch.setattr(dispatch, "fetch_files", fetch_files)
    return calls


def _zip_item():
    return Item(
        Source(code="U0003", id="z", name="Z", type="file", local=True),
        Route(name="dump", url="https://x.test/{year}.zip"),
    )


def test_zip_with_a_top_folder_is_not_downloaded_twice(tmp_path, zip_with_folder):
    first = retrieve.download(_zip_item(), tmp_path, "csv", {"year": "2024"})
    first = first.rename(first.with_name("dump_year-2024_20260101-000000"))  # an earlier run
    again = retrieve.download(_zip_item(), tmp_path, "csv", {"year": "2024"}, keep=True)
    assert again == first and len(zip_with_folder) == 1
    assert len(list((tmp_path / "U0003-z").iterdir())) == 1


def test_a_range_never_syncs_into_a_single_zip_folder(tmp_path, zip_with_folder):
    single = retrieve.download(_zip_item(), tmp_path, "csv", {"year": "2024"})
    single = single.rename(single.with_name("dump_20260101-000000"))
    base = retrieve.download(_zip_item(), tmp_path, "csv", {"year": "2022..2023"})
    assert base != single
    assert sorted(p.name for p in single.iterdir()) == ["data"]


# ---- /prefs ---------------------------------------------------------------------------


def test_prefs_changes_sync_and_history(tmp_path, capsys):
    shell = Shell(cwd=tmp_path)
    shell.handle("/prefs sync exact")
    assert settings.sync_mode() == "exact"
    assert "deleted" in capsys.readouterr().out
    shell.handle("/prefs history off")
    assert settings.history_on() is False
    shell.handle("/prefs sync keep")
    shell.handle("/prefs history on")
    assert settings.sync_mode() == "keep" and settings.history_on()
    shell.handle("/prefs sync wrong")
    assert "Usage: /prefs" in capsys.readouterr().out
    assert settings.sync_mode() == "keep"


def test_prefs_from_the_command_line(tmp_path):
    from typer.testing import CliRunner

    from injester.cli.app import app

    res = CliRunner().invoke(app, ["prefs", "sync", "exact"])
    assert res.exit_code == 0 and settings.sync_mode() == "exact"


# ---- history failures never break a download ----------------------------------------


@needs_git
def test_a_failing_git_init_becomes_a_note(tmp_path, monkeypatch):
    real = subprocess.run

    def broken(cmd, *a, **k):
        if cmd[:2] == ["git", "init"]:
            raise subprocess.CalledProcessError(128, cmd)
        return real(cmd, *a, **k)

    monkeypatch.setattr(history.subprocess, "run", broken)
    f = tmp_path / "a.csv"
    f.write_text("a\n1\n", encoding="utf-8")
    stats = _replace(f, "a\n2\n", tmp_path)
    assert f.read_text(encoding="utf-8") == "a\n2\n"
    assert stats.notes and "history" in stats.notes[0].lower()


@needs_git
@pytest.mark.skipif(sys.platform == "win32", reason="Windows file names can't hold a newline")
def test_newline_in_a_file_name_cannot_forge_history(tmp_path):
    settings.set_sync_mode("exact")
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    victim = tmp_path / "victim.csv"
    victim.write_text("v1\n", encoding="utf-8")
    _replace(victim, "v2\n", tmp_path)
    before = history.versions(victim)
    evil = old / f"x\n0 {'0' * 40}\t{history.key(victim)}"  # a zip can make these folders
    evil.parent.mkdir(parents=True)
    evil.write_text("x", encoding="utf-8")
    (new / "other.csv").write_text("y", encoding="utf-8")
    sync.sync_dir(old, new)
    assert len(history.versions(victim)) == len(before)
    assert not evil.exists()  # exact mode still removed the file itself


# ---- the report's other sections ---------------------------------------------------------


@needs_git
def test_report_lists_column_changes(tmp_path):
    f = tmp_path / "t.csv"
    f.write_text("id,a\n1,x\n", encoding="utf-8")
    _replace(f, "id,b\n1,x\n", tmp_path)
    md = changes.report(f, tmp_path).read_text(encoding="utf-8")
    assert "- added: `b`" in md and "- removed: `a`" in md


@needs_git
def test_report_for_binary_and_removed_files(tmp_path):
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\nA\n%%EOF\n")
    _replace(pdf, b"%PDF-1.4\nB, longer\n%%EOF\n", tmp_path)
    md = changes.report(pdf, tmp_path).read_text(encoding="utf-8")
    assert "binary content changed" in md

    settings.set_sync_mode("exact")
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    (old / "gone.csv").write_text("id\n1\n", encoding="utf-8")
    (new / "keep.csv").write_text("x", encoding="utf-8")
    sync.sync_dir(old, new)
    md = changes.report(old / "gone.csv", tmp_path).read_text(encoding="utf-8")
    assert "file removed from the download" in md


@needs_git
def test_report_escapes_markup_from_the_source(tmp_path):
    f = tmp_path / "t.csv"
    f.write_text("id,note\n1,ok\n", encoding="utf-8")
    _replace(
        f, 'id,note\n1,"<img src=https://evil.test/p.png> ![x](https://evil.test/t)"\n', tmp_path
    )
    md = changes.report(f, tmp_path).read_text(encoding="utf-8")
    assert "<img" not in md and "![x](" not in md
    t = tmp_path / "n.md"
    t.write_text("a\n", encoding="utf-8")
    _replace(t, "a\n```\n<script>x</script>\n", tmp_path)
    md = changes.report(t, tmp_path).read_text(encoding="utf-8")
    fence = next(ln for ln in md.splitlines() if ln.startswith("``") and "diff" in ln)
    assert len(fence) - len("diff") > 3  # longer than the ``` inside the diff


# ---- /browse: r writes the report --------------------------------------------------------


@needs_git
def test_browser_r_writes_the_change_report(tmp_path):
    from injester.ui.browser import Browser

    root = tmp_path / "out"
    root.mkdir()
    f = root / "t.csv"
    f.write_text("id,v\n1,1\n", encoding="utf-8")
    _replace(f, "id,v\n1,2\n", tmp_path)
    b = Browser(root, cwd=tmp_path)
    b.forward()  # the only entry: ask to check it
    b.answer(True)
    assert b.changes is not None
    assert "Press r" in "".join(t for _, t in b.body())
    b.write_changes()
    assert b.written is not None and b.written.parent == tmp_path


# ---- /check: XML entity expansion is not followed ---------------------------------------


def test_xml_entities_are_not_expanded(tmp_path):
    from injester.check import check

    lol = (
        '<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaaaaaaaa">'
        + "".join(
            f'<!ENTITY {c} "{("&" + p + ";") * 10}">'
            for p, c in zip("abcdefgh", "bcdefghi", strict=True)
        )
        + "]><l>&i;</l>"
    )
    (tmp_path / "bomb.xml").write_text(lol, encoding="utf-8")
    r = check(tmp_path / "bomb.xml")  # must return quickly, not expand 10^9 bytes
    assert r.verdict in ("OK", "WARN", "BAD")


def test_offer_changes_without_history_says_nothing(tmp_path, capsys):
    (tmp_path / "a.csv").write_text("a\n1\n", encoding="utf-8")
    assert retrieve.offer_changes(tmp_path / "a.csv", tmp_path) is None
    assert capsys.readouterr().out == ""


def test_report_dates_use_the_raw_value(tmp_path):
    a = changes.load_table(b"id,date,v\n1,03/04/2024,1\n2,12/31/2023,1\n", "csv")
    b = changes.load_table(b"id,date,v\n2,12/31/2023,1\n", "csv")
    d = changes.compare(a, b)
    old = changes._old_rows(d, "date", "%m/%d/%Y", datetime(2026, 1, 1, tzinfo=timezone.utc))
    assert old[0][2].month == 3


# ---- found by CI on macOS / Windows, Python 3.10-3.13 ---------------------------------


def test_git_dates_with_z_parse_on_every_python():
    when = history.parse_when("2026-12-17T23:04:16Z")
    assert when.tzinfo is not None and when.utcoffset().total_seconds() == 0
    assert history.parse_when("2026-12-17T20:04:16-03:00").hour == 20


def test_run_folders_never_end_in_a_dot(tmp_path):
    from injester.export import outdir

    item = Item(Source(code="U1", id="s", name="S", type="file"), Route(name="revenue"))
    folder = outdir.target_file(tmp_path, item, "")
    assert not folder.name.endswith(".") and "." not in folder.name
    assert outdir.target_file(tmp_path, item, "csv").name.endswith(".csv")


def test_folders_saved_with_a_trailing_dot_are_still_found(tmp_path):
    from injester.export import outdir

    item = Item(Source(code="U1", id="s", name="S", type="file"), Route(name="revenue"))
    legacy = tmp_path / item.source.folder / "revenue_20261217-230431."
    if sys.platform == "win32":
        pytest.skip("Windows drops trailing dots, so such folders can't exist there")
    legacy.mkdir(parents=True)
    (legacy / "data.csv").write_text("a\n1\n", encoding="utf-8")
    assert outdir.existing_run_folder(tmp_path, item) == legacy
