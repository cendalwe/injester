from pathlib import Path

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from injester import project
from injester.cli import retrieve
from injester.cli.shell import COMMANDS, Shell, ShellCompleter
from injester.export import outdir


@pytest.fixture(autouse=True)
def no_global_config(monkeypatch):
    monkeypatch.setattr(project, "global_out_dir", lambda: None)


def complete(text: str, cwd: Path) -> list[str]:
    comp = ShellCompleter(lambda: cwd)
    return [c.text for c in comp.get_completions(Document(text, len(text)), CompleteEvent())]


# ---- project target ----------------------------------------------------------


def test_project_found_from_subfolder(tmp_path):
    project.init(tmp_path, "data/out")
    sub = tmp_path / "a" / "b"
    sub.mkdir(parents=True)
    found = project.find(sub)
    assert found.file == tmp_path / "injester.toml"
    assert found.target == tmp_path / "data" / "out"


def test_project_absolute_and_windows_paths(tmp_path):
    project.init(tmp_path, r"C:\Users\me\data")  # backslashes must survive TOML
    assert str(project.find(tmp_path).target).endswith(r"C:\Users\me\data")


def test_init_refuses_overwrite(tmp_path):
    project.init(tmp_path, "out")
    with pytest.raises(FileExistsError):
        project.init(tmp_path, "other")


def test_outdir_order(tmp_path, monkeypatch):
    explicit = tmp_path / "explicit"
    assert outdir.configured(explicit, tmp_path).path == explicit
    assert outdir.configured(None, tmp_path).path is None  # nothing set: ask

    (tmp_path / "out").mkdir()
    assert outdir.configured(None, tmp_path).path == tmp_path / "out"

    monkeypatch.setattr(project, "global_out_dir", lambda: tmp_path / "global")
    assert outdir.configured(None, tmp_path).path == tmp_path / "global"

    project.init(tmp_path, "proj")
    assert outdir.configured(None, tmp_path).path == tmp_path / "proj"
    assert outdir.configured(explicit, tmp_path).path == explicit


# ---- completion ----------------------------------------------------------------


def test_slash_lists_every_command(tmp_path):
    assert complete("/", tmp_path) == ["/" + c.name for c in COMMANDS]
    assert complete("/ta", tmp_path) == ["/target"]


def test_at_completes_files_and_folders(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "raw").mkdir()
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    (tmp_path / ".hidden").mkdir()
    assert set(complete("/target @", tmp_path)) == {"@data", "@notes.txt"}
    assert complete("/target @.h", tmp_path) == ["@.hidden"]
    assert complete("/target @data/r", tmp_path) == ["@data/raw"]


def test_get_completes_codes_and_routes(tmp_path):
    assert "PA0001" in complete("/get ", tmp_path)
    assert "gdp-growth" in complete("/get PA0001 gdp-", tmp_path)


def test_format_completes(tmp_path):
    assert complete("/format j", tmp_path) == ["json"]


# ---- commands ------------------------------------------------------------------


def test_target_and_init(tmp_path, capsys):
    shell = Shell(cwd=tmp_path)
    assert shell.handle("/target @datasets/x")
    assert shell.out == tmp_path / "datasets" / "x"
    assert shell.handle("/init")
    assert project.find(tmp_path).target == tmp_path / "datasets" / "x"
    assert shell.out is None
    assert shell.handle("/init")  # second time: friendly error, no crash
    assert "already exists" in capsys.readouterr().out


def test_init_absolute_target(tmp_path):
    shell = Shell(cwd=tmp_path / "proj")
    shell.cwd.mkdir()
    shell.handle(f"/init {tmp_path / 'elsewhere'}")
    assert project.find(shell.cwd).target == tmp_path / "elsewhere"


def test_plain_words_search_and_get_use_session_state(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(retrieve, "run_search", lambda *a: calls.append(("search", a)))
    monkeypatch.setattr(retrieve, "run_get", lambda *a: calls.append(("get", a)))
    shell = Shell(cwd=tmp_path, out=tmp_path / "o", fmt="json")
    shell.handle("gdp per capita")
    shell.handle("/get PA0001 gdp date=2000:2010")
    shell.handle("/get PA0001")
    shell.handle("/get U0001 page --level 4 -y")
    shell.handle("/get U0001 page --keep")
    assert calls == [
        ("search", ("gdp per capita", tmp_path / "o", "json")),
        (
            "get",
            ("PA0001", "gdp", tmp_path / "o", "json", {"date": "2000:2010"}, False, None, False),
        ),
        ("get", ("PA0001", None, tmp_path / "o", "json", {}, False, None, False)),
        ("get", ("U0001", "page", tmp_path / "o", "json", {}, True, 4, False)),
        ("get", ("U0001", "page", tmp_path / "o", "json", {}, False, None, True)),
    ]


def test_errors_never_crash(tmp_path, capsys):
    shell = Shell(cwd=tmp_path)
    assert shell.handle("/nope")
    assert shell.handle("/format xlsx")
    assert shell.handle("/get")
    assert shell.handle('/search "unclosed')
    out = capsys.readouterr().out
    assert "Unknown command" in out and "Unknown format" in out


def test_exit():
    assert Shell().handle("/exit") is False
    assert Shell().handle("/quit") is False


# ---- broken injester.toml ------------------------------------------------------


def test_unquoted_target_is_recovered_with_a_warning(tmp_path):
    (tmp_path / "injester.toml").write_text(
        "# comment\ntarget = /media/data/out/   # note\n", encoding="utf-8"
    )
    proj = project.find(tmp_path)
    # "/media/data/out" on POSIX; on Windows the same path on this drive (C:\media\…)
    assert proj.target == tmp_path / "/media/data/out"
    assert 'target = "/media/data/out/"' in proj.problem


def test_broken_toml_never_raises(tmp_path, capsys):
    (tmp_path / "injester.toml").write_text("target = [\n", encoding="utf-8")
    proj = project.find(tmp_path)
    assert proj.target is None and "mistake" in proj.problem
    shell = Shell(cwd=tmp_path)
    shell._toolbar()  # must not raise
    shell.welcome()
    assert shell.handle("/target")
    assert "mistake" in capsys.readouterr().out


def test_non_string_target(tmp_path):
    (tmp_path / "injester.toml").write_text("target = 5\n", encoding="utf-8")
    assert "in quotes" in project.find(tmp_path).problem


def test_toolbar_does_not_read_disk_per_keystroke(tmp_path, monkeypatch):
    shell = Shell(cwd=tmp_path)
    shell.target_choice()
    monkeypatch.setattr(outdir, "configured", lambda *a: 1 / 0)
    shell._toolbar()  # uses the cached choice
