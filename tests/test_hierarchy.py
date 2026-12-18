import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from injester.catalog import loader, user_sources
from injester.cli import add, retrieve
from injester.cli.retrieve import RetrieveError
from injester.cli.shell import Shell, ShellCompleter
from injester.search.lexical import search


@pytest.mark.parametrize(
    ("text", "expect"),
    [
        ("USA/bls/qcew", ("USA", "bls", "qcew")),
        ("USA/CA/bls/ces", ("USA/CA", "bls", "ces")),
        ("treasury/debt_to_penny", (None, "treasury", "debt_to_penny")),
        ("qcew", (None, "src", "qcew")),
        ("", (None, "src", "data")),
        ("USA / Labor Stats / QCEW 2024", ("USA", "labor-stats", "qcew-2024")),
    ],
)
def test_parse_place(text, expect):
    assert add.parse_place(text, "src", "data") == expect


def _fake(monkeypatch, kind="api"):
    monkeypatch.setattr(
        add, "probe", lambda *a, **k: (add.Found(kind, {}, "a JSON API"), [], "", 2)
    )


def _add_three(monkeypatch):
    _fake(monkeypatch)
    add.run_add("https://data.bls.gov/qcew", place="USA/bls/qcew")
    add.run_add("https://data.bls.gov/ces", place="bls/ces")
    add.run_add("https://api.fiscaldata.treasury.gov/debt", place="USA/treasury/debt_to_penny")


def test_add_to_your_hierarchy(monkeypatch):
    _add_three(monkeypatch)
    mine = {s.id: s for s in user_sources.load().sources}
    assert mine["bls"].group == "USA" and list(mine["bls"].routes) == [
        "qcew",
        "ces",
    ]
    assert mine["treasury"].path == "USA/treasury"
    assert "debt_to_penny" in mine["treasury"].routes
    assert 'group = "USA"' in user_sources.path().read_text(encoding="utf-8")


def test_same_source_in_another_group_is_refused(monkeypatch):
    _add_three(monkeypatch)
    with pytest.raises(RetrieveError, match="already exists as USA/bls"):
        add.run_add("https://x.test/y", place="CAN/bls/y")


def test_get_by_path_and_group_listing(monkeypatch, capsys):
    _add_three(monkeypatch)
    sources = loader.load()
    src, route = loader.resolve(sources, "USA/bls/qcew")
    assert (src.id, route) == ("bls", "qcew")
    assert loader.resolve(sources, "usa/treasury")[0].id == "treasury"
    assert loader.resolve(sources, "bls/ces")[1] == "ces"
    calls = []
    monkeypatch.setattr(retrieve, "download", lambda item, *a: calls.append(item.path))
    retrieve.run_get("USA/bls/qcew", None, None, "csv")
    assert calls == ["USA/bls/qcew"]
    retrieve.run_get("USA", None, None, "csv")  # a group lists what's in it
    out = capsys.readouterr().out
    assert "bls" in out and "treasury" in out and "debt_to_penny" in out


def test_sources_tree_and_completion_and_search(monkeypatch, capsys):
    _add_three(monkeypatch)
    Shell().handle("/sources")
    out = capsys.readouterr().out
    assert out.index("USA") < out.index("treasury") < out.index("debt_to_penny")
    comp = ShellCompleter(lambda: None)
    got = [c.text for c in comp.get_completions(Document("/get USA/bl"), CompleteEvent())]
    assert got == ["USA/bls/qcew", "USA/bls/ces"]
    hits = search("usa debt to penny", loader.items(loader.load()))
    assert hits[0].item.path == "USA/treasury/debt_to_penny"


def test_suggests_your_place_for_a_known_site(monkeypatch):
    _add_three(monkeypatch)
    seen = {}

    def ask(prompt, default=None, **k):
        seen["default"] = default
        return default

    monkeypatch.setattr(retrieve.Prompt, "ask", ask)
    add.run_add("https://data.bls.gov/revenue")
    assert seen["default"] == "USA/bls/revenue"
