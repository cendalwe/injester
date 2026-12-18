from pathlib import Path

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from injester import project
from injester.cli import retrieve
from injester.cli.retrieve import RetrieveError
from injester.cli.shell import Shell
from injester.ui.browser import Browser


@pytest.fixture(autouse=True)
def no_global_config(monkeypatch):
    monkeypatch.setattr(project, "global_out_dir", lambda: None)


@pytest.fixture
def tree(tmp_path) -> Path:
    root = tmp_path / "out"
    (root / "PA0001-a").mkdir(parents=True)
    (root / "PA0001-a" / "gdp.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (root / "PA0001-a" / "big.csv.part").write_text("a,b\n", encoding="utf-8")
    (root / "U0001-b" / "revenue_20261217-101010").mkdir(parents=True)
    (root / "notes.txt").write_text("hi\n", encoding="utf-8")
    return root


def test_lists_folders_first_and_walks(tree):
    b = Browser(tree)
    assert [e.path.name for e in b.entries] == ["PA0001-a", "U0001-b", "notes.txt"]
    b.forward()  # into PA0001-a
    assert b.where == "out/PA0001-a"
    assert [e.path.name for e in b.entries] == ["big.csv.part", "gdp.csv"]
    assert b.entries[0].unfinished
    b.move(5)  # clamps
    assert b.current.path.name == "gdp.csv"
    b.back()
    assert b.where == "out" and b.current.path.name == "PA0001-a"  # lands where it left
    b.back()  # never above the target
    assert b.where == "out" and "top" in b.message


def test_file_asks_then_checks(tree):
    b = Browser(tree)
    b.move(2)  # notes.txt
    b.forward()
    assert b.asking and b.report is None
    b.answer(True)
    assert not b.asking and b.report.verdict == "OK"
    assert "OK" in "".join(t for _, t in b.body())
    b.close_report()
    assert b.report is None
    b.forward()
    b.answer(False)
    assert b.report is None


def test_empty_folder_says_so(tree):
    b = Browser(tree)
    b.move(1)
    b.forward()
    b.forward()  # into revenue_…: empty
    assert b.message == "empty folder"
    assert "nothing here" in "".join(t for _, t in b.body())


def run_keys(root: Path, keys: str) -> Browser:
    b = Browser(root)
    with create_pipe_input() as inp, create_app_session(input=inp, output=DummyOutput()):
        inp.send_text(keys)
        b.app(input=inp, output=DummyOutput()).run()
    return b


def test_keys_drive_the_browser(tree):
    # l: open PA0001-a, j: gdp.csv, l: ask, y: check, x: back to list, q: quit
    b = run_keys(tree, "ljlyxq")
    assert b.where == "out/PA0001-a"
    assert b.current.path.name == "gdp.csv"
    assert b.report is None


def test_arrow_keys(tree):
    b = run_keys(tree, "\x1b[B\x1b[C\x1b[Dq")  # down, right (into U0001-b), left
    assert b.where == "out" and b.current.path.name == "U0001-b"


def test_q_answers_no_while_asking(tree):
    b = run_keys(tree, "jjlqq")  # ask on notes.txt, q = no, q = quit
    assert b.report is None and not b.asking


def test_no_target_halts_with_a_message(tmp_path, capsys):
    with pytest.raises(RetrieveError, match="No output target found"):
        retrieve.browse_root(None, tmp_path)
    Shell(cwd=tmp_path).handle("/browse")
    assert "No output target found" in capsys.readouterr().out


def test_target_order_for_browse(tmp_path):
    (tmp_path / "out").mkdir()
    assert retrieve.browse_root(None, tmp_path) == tmp_path / "out"
    other = tmp_path / "other"
    with pytest.raises(RetrieveError, match="doesn't exist yet"):
        retrieve.browse_root(other, tmp_path)
    other.mkdir()
    assert retrieve.browse_root(other, tmp_path) == other
