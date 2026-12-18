import httpx
import pytest

from injester import iterate
from injester.catalog import user_sources
from injester.catalog.models import Item, Route, Source
from injester.cli import retrieve
from injester.cli.retrieve import RetrieveError
from injester.iterate import IterateError, combinations, parse_values
from injester.sources import dispatch, files

# ---- the syntax ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expect"),
    [
        ("2021..2024", ["2021", "2022", "2023", "2024"]),
        ("2020..2026/3", ["2020", "2023", "2026"]),
        ("001..003", ["001", "002", "003"]),
        ("2024-11..2025-02", ["2024-11", "2024-12", "2025-01", "2025-02"]),
        ("202411..202502", ["202411", "202412", "202501", "202502"]),
        ("2024-02-27..2024-03-01", ["2024-02-27", "2024-02-28", "2024-02-29", "2024-03-01"]),
        ("[2021, 2023,'2025']", ["2021", "2023", "2025"]),
        (["CA", "NY"], ["CA", "NY"]),
        ("a,b", ["a,b"]),  # plain commas stay literal
        ("2024", ["2024"]),
    ],
)
def test_parse_values(text, expect):
    assert parse_values(text) == expect


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("2026..2021", "ends before"),
        ("2024-01..2024", "look alike"),
        ("2024-13..2024-14", "01 to 12"),
        ("1..5000", "over 1000"),
        ("[]", "empty"),
        ("2024-02-30..2024-03-01", "day"),
        ("2025..oops", "look alike"),
    ],
)
def test_parse_errors(text, error):
    with pytest.raises(IterateError, match=error):
        parse_values(text)


def test_is_iterated_and_ask_answers():
    assert iterate.is_iterated("?") and iterate.is_iterated("2021..2022")
    assert iterate.is_iterated(["a"]) and not iterate.is_iterated("a,b")
    assert not iterate.is_iterated("2024") and not iterate.is_iterated(5)
    assert iterate.answer_to_spec("2021, 2023") == "[2021,2023]"  # commas list at the prompt
    assert iterate.answer_to_spec("2021..2023") == "2021..2023"
    assert iterate.answer_to_spec(" 2024 ") == "2024"


def test_combinations_product_and_each():
    runs, varying = combinations(
        {"year": "2021..2022", "fmt": "csv"},
        [{"state": "CA", "fips": 1}, {"state": "NY", "fips": 2}],
    )
    assert len(runs) == 4 and varying == ["year", "state", "fips"]
    assert runs[0] == {"year": "2021", "fmt": "csv", "state": "CA", "fips": "1"}
    assert iterate.label(runs[0], varying) == "year-2021_state-CA_fips-1"
    assert iterate.describe(runs[0], varying) == "year=2021, state=CA, fips=1"
    with pytest.raises(IterateError, match="year: the range"):
        combinations({"year": "2026..2021"})


# ---- running ---------------------------------------------------------------------


def _api_item(**route_kw):
    src = Source(code="U0001", id="treasury", name="Treasury", local=True)
    return Item(src, Route(name="debt", url="https://x.test/{year}", **route_kw))


def _fake_rows(monkeypatch, fail=()):
    seen = []

    def fetch(item, values, level=None, notes=None):
        seen.append(values["year"])
        if values["year"] in fail:
            raise retrieve.SourceError("404 Not Found for https://x.test")
        return [{"year": values["year"], "v": 1}]

    monkeypatch.setattr(dispatch, "fetch_rows", fetch)
    return seen


def test_range_writes_one_file_per_value_and_continues_after_a_failure(
    tmp_path, monkeypatch, capsys
):
    seen = _fake_rows(monkeypatch, fail={"2023"})
    retrieve.download(_api_item(), tmp_path, "csv", {"year": "2021..2024"})
    names = sorted(p.name.rsplit("_", 1)[0] for p in (tmp_path / "U0001-treasury").iterdir())
    assert seen == ["2021", "2022", "2023", "2024"]
    assert names == ["debt_year-2021", "debt_year-2022", "debt_year-2024"]
    out = capsys.readouterr().out
    assert "3 saved, 1 failed: year=2023 (404" in out


def test_single_value_keeps_the_old_file_name(tmp_path, monkeypatch):
    _fake_rows(monkeypatch)
    path = retrieve.download(_api_item(params={"year": "2024"}), tmp_path, "csv")
    assert path.name.startswith("debt_2") and "year-" not in path.name


def test_question_mark_asks_every_run(tmp_path, monkeypatch):
    seen = _fake_rows(monkeypatch)
    answers = iter(["2025..oops", "2023, 2024"])  # a bad answer is explained, then asked again
    monkeypatch.setattr(retrieve.Prompt, "ask", lambda *a, **k: next(answers))
    retrieve.download(_api_item(params={"year": "?"}), tmp_path, "csv")
    assert seen == ["2023", "2024"]


def test_nothing_saved_is_an_error(tmp_path, monkeypatch):
    _fake_rows(monkeypatch, fail={"2021", "2022"})
    with pytest.raises(RetrieveError, match="Nothing was saved"):
        retrieve.download(_api_item(), tmp_path, "csv", {"year": "[2021,2022]"})


def test_file_sources_get_a_folder_per_value(tmp_path, monkeypatch):
    def fetch_files(item, values, folder, confirm, notes, level=None):
        folder.mkdir(parents=True, exist_ok=True)
        f = folder / "data.csv"
        f.write_text("a\n", encoding="utf-8")
        return [f]

    monkeypatch.setattr(dispatch, "fetch_files", fetch_files)
    item = Item(
        Source(code="U0002", id="pt", name="PT", type="file", local=True),
        Route(name="revenue", url="https://x.test/{year}"),
    )
    base = retrieve.download(item, tmp_path, "csv", {"year": "2022..2023"})
    assert sorted(p.name for p in base.iterdir() if p.is_dir()) == ["year-2022", "year-2023"]
    assert (base / ".injester-range").is_file()  # marked, never taken for a single download


def test_confirm_all_the_rest(monkeypatch):
    answers = iter(["n", "a"])
    monkeypatch.setattr(retrieve.Prompt, "ask", lambda *a, **k: next(answers))
    ask = retrieve.confirm_large(False, many=True)
    assert [ask(200 << 20), ask(200 << 20), ask(200 << 20)] == [False, True, True]


# ---- the owner's hand-edited file --------------------------------------------------

OWNER_FILE = """# comments...
# [sources.bls]
# type = "file"

group = "USA"
[sources.bls.routes.qcew]
url = "https://data.bls.gov/cew/data/files/annual/{year}"
params = { year = "2024" }
encoding = "UTF-8"
delimiter = ";"
"""


def test_owners_file_gets_a_header_a_code_and_clear_messages():
    user_sources.ensure_file()
    user_sources.path().write_text(OWNER_FILE, encoding="utf-8")
    loaded = user_sources.load()
    text = user_sources.path().read_text(encoding="utf-8")
    assert '[sources.bls]\ncode = "U0001"\ngroup = "USA"' in text
    src = loaded.sources[0]
    assert src.code == "U0001"
    problems = " | ".join(loaded.problems)
    assert "added a [sources.bls] header with code U0001" in problems
    assert "and moved group under it" in problems
    assert 'has no type, so it\'s treated as "api"' in problems
    again = user_sources.load()  # stable on the next read, and the group now counts
    assert again.sources[0].code == "U0001" and again.sources[0].path == "USA/bls"
    assert not any("outside any source" in p for p in again.problems)


def test_stray_key_with_a_table_open_above_is_only_reported():
    user_sources.ensure_file()
    user_sources.path().write_text(
        '[sources.a]\ncode = "U0001"\ntype = "api"\n[sources.a.routes.r]\nurl = "https://x"\n',
        encoding="utf-8",
    )
    assert user_sources.load().sources[0].code == "U0001"
    assert user_sources._adopt_stray_keys("[sources.a]\nx = 1\n", 17) == (17, [])


def test_api_that_returns_a_zip_says_set_type_file():
    from injester.sources import api

    src = Source(code="U1", id="s", name="S")
    client = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"PK\x03\x04zz"))
    )
    with pytest.raises(retrieve.SourceError, match='set type = "file"'):
        api.fetch(src, Route(name="r", url="https://x"), client=client)


def test_declared_encoding_that_lies_is_corrected(tmp_path):
    f = tmp_path / "qcew.csv"
    f.write_bytes("ÓRGÃO;valor\nSaúde;1\n".encode("cp1252"))
    note = files.convert_csv(f, "UTF-8", ";")
    assert "isn't UTF-8 as declared" in note and "cp1252" in note
    assert f.read_text(encoding="utf-8").startswith("ÓRGÃO,valor")


def test_bad_each_is_a_message():
    user_sources.ensure_file()
    with user_sources.path().open("a") as fh:
        fh.write('\n[sources.x]\ntype = "api"\n[sources.x.routes.r]\nurl = "https://x"\n')
        fh.write('each = "CA"\n')
    assert any("each must be a list" in p for p in user_sources.load().problems)


def test_add_keeps_ask_and_ranges_but_tests_one_value(monkeypatch):
    from injester.cli import add

    answers = iter(["year", "?", "2021..2023", "2024"])
    monkeypatch.setattr(retrieve.Prompt, "ask", lambda *a, **k: next(answers))
    url, params = add._ask_placeholders("https://x.test/{}/{state}")
    assert url == "https://x.test/{year}/{state}" and params == {"year": "?", "state": "2021..2023"}
    assert add.sample_values(params) == {"year": "2024", "state": "2021"}
