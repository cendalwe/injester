"""The OpenBB add-on, without OpenBB: the bridge with a fake obb, the calls with a fake
process, and the commands on top (no network, nothing installed)."""

import datetime as dt
import json
import subprocess
import sys

import pytest

import injester.openbb_addon as openbb
from injester.catalog import user_sources
from injester.cli import dedicated, setup
from injester.cli.retrieve import RetrieveError
from injester.openbb_addon import runner
from injester.packs.verify import verify
from injester.sources.common import SourceError

# ---- the bridge (runs in OpenBB's environment) -------------------------------------------


@pytest.mark.parametrize(
    "command, ok",
    [
        ("fred.economy.fred_series", True),
        ("federal_reserve.treasury_rates", True),
        ("fred", False),  # a group, not a command
        ("__class__.__init__", False),
        ("fred._private", False),
        ("Fred.series", False),
        ("fred..series", False),
        ("fred.series; rm", False),
    ],
)
def test_only_public_command_names_reach_openbb(command, ok):
    assert runner.valid(command) is ok


class _Creds:
    def __init__(self):
        self.fred_api_key = None
        self.eia_api_key = None

    def model_dump(self):
        return {"fred_api_key": self.fred_api_key, "eia_api_key": self.eia_api_key}


class _Row:
    def __init__(self, **kw):
        self.kw = kw

    def model_dump(self):
        return self.kw


class _Result:
    warnings = [type("W", (), {"message": "partial data"})()]
    results = [_Row(date=dt.date(2024, 1, 31), value=1.5), _Row(date=dt.date(2024, 2, 29), value=2)]

    def to_dataframe(self):
        raise ImportError("no pandas here")


class _Obb:
    def __init__(self):
        self.user = type("U", (), {"credentials": _Creds()})()
        self.coverage = type("C", (), {"commands": {".fred.economy.fred_series": ["fred"]}})()
        self.calls = []
        obb = self

        class Economy:
            def fred_series(self, **params):
                obb.calls.append(params)
                return _Result()

        self.fred = type("F", (), {"economy": Economy()})()


def test_bridge_lists_commands_without_the_leading_dot():
    assert runner.handle({"action": "commands"}, _Obb()) == {
        "commands": {"fred.economy.fred_series": ["fred"]}
    }


def test_bridge_runs_a_command_with_its_options_and_matching_keys_only(monkeypatch):
    monkeypatch.delenv("EIA_API_KEY", raising=False)
    obb = _Obb()
    keys = {"FRED_API_KEY": "fred-secret", "TREASURY_KEY": "other-secret"}
    answer = runner.handle(
        {
            "action": "run",
            "command": "fred.economy.fred_series",
            "params": {"symbol": "GDP"},
            "keys": keys,
        },
        obb,
    )
    assert obb.calls == [{"symbol": "GDP"}]
    assert obb.user.credentials.fred_api_key == "fred-secret"
    assert "other-secret" not in json.dumps(obb.user.credentials.model_dump())
    assert answer["warnings"] == ["partial data"]
    assert answer["rows"][1]["value"] == 2


def test_bridge_refuses_unknown_and_unsafe_commands():
    assert "no command" in runner.handle({"action": "run", "command": "fred.nope"}, _Obb())["error"]
    bad = runner.handle({"action": "run", "command": "__class__.__init__"}, _Obb())
    assert "isn't an OpenBB command" in bad["error"]


def test_bridge_reaches_only_listed_commands_not_other_functions():
    """A pack names the command: a public attribute path that isn't one of OpenBB's
    commands (here obb.user.wipe) is refused before anything is called or keys are set."""
    obb = _Obb()
    wiped = []
    obb.user.wipe = lambda **kw: wiped.append(kw)
    answer = runner.handle(
        {
            "action": "run",
            "command": "user.wipe",
            "params": {"all": True},
            "keys": {"FRED_API_KEY": "fred-secret"},
        },
        obb,
    )
    assert "no command" in answer["error"]
    assert wiped == []
    assert obb.user.credentials.fred_api_key is None


def test_plain_dates_are_dates_without_times():
    col = type("Col", (), {"tolist": lambda self: [dt.date(2024, 1, 1), None]})()
    assert runner._plain_dates(col)
    col2 = type("Col", (), {"tolist": lambda self: [dt.datetime(2024, 1, 1, 9, 30)]})()
    assert not runner._plain_dates(col2)


# ---- calls from inJester -----------------------------------------------------------------


@pytest.fixture
def on(monkeypatch):
    """The add-on accepted and 'installed' (a python file that exists)."""
    openbb.accept()
    monkeypatch.setattr(openbb, "python", lambda: openbb.Path(sys.executable))
    return monkeypatch


def _fake_process(on, answer, seen=None, write=True):
    def fake_run(cmd, input, **kw):
        request = json.loads(input)
        if seen is not None:
            seen.append((cmd, request))
        if write:
            openbb.Path(request["out"]).write_text(json.dumps(answer), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 1, "", "Traceback…\nImportError: boom")

    on.setattr(openbb.subprocess, "run", fake_run)


def test_off_until_accepted_and_installed(monkeypatch):
    with pytest.raises(SourceError, match="setup openbb"):
        openbb.require()
    openbb.accept()
    with pytest.raises(SourceError, match="isn't installed"):
        openbb.require()


def test_call_runs_the_bridge_in_openbbs_python_and_reads_the_answer(on):
    seen = []
    _fake_process(on, {"rows": [{"a": 1}], "warnings": []}, seen)
    assert openbb.fetch("fred.economy.fred_series", {"symbol": "GDP"}) == [{"a": 1}]
    cmd, request = seen[0]
    assert cmd[0] == sys.executable and cmd[1] == "-I" and cmd[2].endswith("runner.py")
    assert request["command"] == "fred.economy.fred_series" and request["params"] == {
        "symbol": "GDP"
    }
    assert not openbb.Path(request["out"]).exists()  # the answer file is removed


def test_only_key_like_env_names_are_handed_over(on, isolated_dirs):
    (isolated_dirs / "config" / ".env").write_text(
        "FRED_API_KEY=abcd1234\nCFTC_APP_TOKEN=tok12345\nDATABASE_URL=postgres://x\n",
        encoding="utf-8",
    )
    seen = []
    _fake_process(on, {"rows": []}, seen)
    openbb.fetch("fred.economy.fred_series", {})
    assert seen[0][1]["keys"] == {"FRED_API_KEY": "abcd1234", "CFTC_APP_TOKEN": "tok12345"}


def test_errors_are_passed_on_with_keys_hidden(on, isolated_dirs):
    (isolated_dirs / "config" / ".env").write_text("FRED_API_KEY=abcd1234\n", encoding="utf-8")
    _fake_process(on, {"error": "OpenBBError: bad key abcd1234"})
    with pytest.raises(SourceError) as exc:
        openbb.fetch("fred.economy.fred_series", {})
    assert "bad key ***" in str(exc.value) and "abcd1234" not in str(exc.value)


def test_a_crash_without_an_answer_says_why(on):
    _fake_process(on, None, write=False)
    with pytest.raises(SourceError, match="stopped without an answer.*ImportError: boom"):
        openbb.commands()


def test_search_matches_every_word():
    found = {"fred.economy.fred_series": ["fred"], "federal_reserve.treasury_rates": ["fed"]}
    assert [c for c, _ in openbb.search(found, "treasury rates")] == [
        "federal_reserve.treasury_rates"
    ]
    assert [c for c, _ in openbb.search(found, "fred series")] == ["fred.economy.fred_series"]


# ---- /openbb and type = "openbb" ---------------------------------------------------------


def test_openbb_command_saves_rows_labelled_by_its_options(on, tmp_path):
    _fake_process(on, {"rows": [{"date": "2024-01-31", "v": 1}]})
    path = dedicated.run_openbb(
        ["fred.economy.fred_series", "symbol=GDP"], None, tmp_path, yes=True
    )
    assert path.parent.name == "openbb-fred-economy-fred_series"
    assert path.name.startswith("fred_series_symbol-GDP_")
    assert path.read_text(encoding="utf-8").splitlines() == ["date,v", "2024-01-31,1"]


def test_save_makes_it_one_of_your_sources(on, tmp_path):
    _fake_process(on, {"rows": [{"v": 1}]})
    dedicated.run_openbb(
        ["federal_reserve.treasury_rates", "start_date=2026-12-01"],
        None,
        tmp_path,
        yes=True,
        save="econ/fed/treasury",
    )
    src = next(s for s in user_sources.load().sources if s.id == "fed")
    route = src.routes["treasury"]
    assert src.type == "openbb" and route.command == "federal_reserve.treasury_rates"
    assert route.params == {"start_date": "2026-12-01"}


def test_listing_and_searching_need_no_choice_with_yes(on, capsys):
    _fake_process(on, {"commands": {"fred.economy.fred_series": ["fred"]}})
    assert dedicated.run_openbb([], yes=True) is None
    assert dedicated.run_openbb(["fred"], yes=True) is None
    out = capsys.readouterr().out
    assert "OpenBB: 1 commands" in out and "fred.economy.fred_series" in out


def test_without_the_add_on_it_says_how_to_turn_it_on(tmp_path):
    with pytest.raises(RetrieveError, match="injester setup openbb"):
        dedicated.run_openbb(["fred.economy.fred_series"], None, tmp_path, yes=True)


def test_packs_and_sources_toml_need_a_command_not_a_url():
    pack = b'format = 1\nname = "p"\n[sources.s]\ntype = "openbb"\nname = "S"\n'
    assert verify(pack + b'[sources.s.routes.r]\ncommand = "oecd.gdp_nominal"\n') == []
    errors = verify(pack + b'[sources.s.routes.r]\ncommand = "__class__.x"\n')
    assert any("needs an OpenBB command" in e for e in errors)


# ---- setup ----------------------------------------------------------------------------------


def test_setup_shows_credits_and_licenses_and_needs_yes(capsys):
    assert setup.run_openbb(answer=lambda: "no") == 1
    out = "".join(capsys.readouterr().out.split())  # any terminal width wraps the same
    assert "github.com/OpenBB-finance/OpenBB" in out
    assert "Apache-2.0,likeinJester" in out and "AGPL-3.0" in out
    assert "containsnoOpenBBcode" in out and "Nothingwaschanged" in out
    assert not openbb.accepted()


def test_setup_installs_into_its_own_environment(capsys, monkeypatch):
    monkeypatch.setattr(openbb.shutil, "which", lambda name: "/usr/bin/uv")
    assert setup.run_openbb(dry_run=True, answer=lambda: "yes") == 0
    out = "".join(capsys.readouterr().out.split())  # a long temp path wraps (macOS, Windows)
    assert "venv" in out and "".join(str(openbb.env_dir()).split()) in out
    assert "pipinstall--python" in out
    assert not openbb.accepted()  # a dry run changes nothing


def test_setup_without_a_suitable_python_says_how_to_get_one(capsys, monkeypatch):
    monkeypatch.setattr(openbb, "python_ok", lambda: False)
    assert setup.run_openbb(answer=lambda: "yes") == 1
    assert "uv python install 3.12" in " ".join(capsys.readouterr().out.split())


def test_runner_main_turns_a_failure_into_an_error_answer(tmp_path, monkeypatch):
    """Without OpenBB (or when it raises), main() still writes an answer: the error as
    text, so inJester can show it instead of a traceback."""
    import io

    out = tmp_path / "answer.json"
    request = {"action": "run", "command": "fred.economy.fred_series", "out": str(out)}
    monkeypatch.setattr(runner.sys, "stdin", io.StringIO(json.dumps(request)))
    monkeypatch.setitem(sys.modules, "openbb", None)  # import openbb fails
    assert runner.main() == 0
    answer = json.loads(out.read_text(encoding="utf-8"))
    assert answer["error"].startswith(("ImportError", "ModuleNotFoundError"))
