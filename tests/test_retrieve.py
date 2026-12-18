import csv
import json
from datetime import datetime

import httpx

from injester.catalog import loader
from injester.catalog.models import Item, Route, Source
from injester.export import outdir, writers
from injester.export.flatten import flatten_row
from injester.search.lexical import search
from injester.sources import api


def test_bundled_catalog_codes_unique():
    sources = loader.load()
    codes = [s.code for s in sources]
    assert len(codes) == len(set(codes))
    assert all(s.routes for s in sources)


def test_search_gdp_top5_are_gdp():
    hits = search("gdp", loader.items(loader.load()))
    assert len(hits) >= 5
    assert all("gdp" in h.item.route.tags for h in hits[:5])


def test_search_tolerates_typos():
    hits = search("inflaton", loader.items(loader.load()))
    assert hits[0].item.route.name == "inflation"


def test_flatten_nested():
    row = {"a": {"b": 1, "c": {"d": 2}}, "e": [1, 2], "f": None}
    assert flatten_row(row) == {"a.b": 1, "a.c.d": 2, "e": "[1, 2]", "f": None}


def _item(route: Route) -> Item:
    return Item(Source(code="PA9999", id="test", name="Test", base_url="https://x.test"), route)


def test_outdir_explicit_existing_and_ask(tmp_path):
    explicit = tmp_path / "target"
    assert outdir.resolve_root(explicit, tmp_path, lambda c: 1 / 0) == explicit
    assert explicit.is_dir()

    cwd = tmp_path / "proj"
    (cwd / "out").mkdir(parents=True)
    assert outdir.resolve_root(None, cwd, lambda c: 1 / 0) == cwd / "out"

    empty = tmp_path / "empty"
    empty.mkdir()
    assert outdir.resolve_root(None, empty, lambda c: c / "out") == empty / "out"


def test_target_file_layout(tmp_path):
    item = _item(Route(name="gdp", title="GDP", description="", path="/x"))
    path = outdir.target_file(tmp_path, item, "csv", datetime(2026, 1, 2, 3, 4, 5))
    assert path == tmp_path / "PA9999-test" / "gdp_20260102-030405.csv"


def test_fetch_follows_pages_and_writes_csv(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", 1))
        return httpx.Response(200, json=[{"pages": 2}, [{"v": page, "n": {"x": "a"}}]])

    route = Route(
        name="r",
        title="R",
        description="",
        path="/r",
        records="1",
        paginate={"type": "page", "param": "page", "pages": "0.pages"},
    )
    item = _item(route)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        rows = api.fetch(item.source, route, client=client)
    assert [r["v"] for r in rows] == [1, 2]

    out = tmp_path / "r.csv"
    writers.write(rows, out, "csv")
    with out.open(encoding="utf-8") as f:
        assert list(csv.DictReader(f)) == [{"v": "1", "n.x": "a"}, {"v": "2", "n.x": "a"}]


def test_transforms():
    nested = Route(
        name="n",
        title="",
        description="",
        path="",
        records="values.X",
        transform="nested_series",
        transform_keys=["country", "year"],
    )
    data = {"values": {"X": {"USA": {"2020": 1.5}}}}
    assert api.to_rows(data, nested) == [{"country": "USA", "year": "2020", "value": 1.5}]

    cols = Route(name="c", title="", description="", path="", records="h", transform="columns")
    assert api.to_rows({"h": {"t": [1, 2], "v": [3, 4]}}, cols) == [
        {"t": 1, "v": 3},
        {"t": 2, "v": 4},
    ]


def test_json_writer(tmp_path):
    out = tmp_path / "r.json"
    writers.write([{"a": {"b": 1}}], out, "json")
    assert json.loads(out.read_text(encoding="utf-8")) == [{"a": {"b": 1}}]


def test_pick_pages_through_results(monkeypatch):
    from injester.cli import retrieve
    from injester.search.lexical import Hit

    hits = [
        Hit(_item(Route(name=f"r{i}", title=f"R{i}", description="", path="/")), 90)
        for i in range(7)
    ]
    answers = iter(
        [
            "n",
            "n",
            "2",
        ]
    )  # page 2, stay on last page, pick 2nd on page 2
    monkeypatch.setattr(retrieve.Prompt, "ask", lambda *a, **k: next(answers))
    assert retrieve.pick(hits).route.name == "r6"

    answers2 = iter(["p", "n", "p", "3"])
    monkeypatch.setattr(retrieve.Prompt, "ask", lambda *a, **k: next(answers2))
    assert retrieve.pick(hits).route.name == "r2"

    monkeypatch.setattr(retrieve.Prompt, "ask", lambda *a, **k: "q")
    assert retrieve.pick(hits) is None
