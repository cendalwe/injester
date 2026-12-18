"""The bundled catalog: every entry is a valid pack, and every route reads a recorded
response of the shape it expects (no network)."""

import json
from importlib import resources

import httpx
import pytest

from injester.catalog import loader
from injester.catalog.models import Item, placeholders
from injester.packs.verify import verify
from injester.sources import api, dispatch, files

RAW = json.loads(
    resources.files("injester.data").joinpath("catalog.json").read_text(encoding="utf-8")
)
SOURCES = loader.parse(RAW)
ITEMS = [Item(s, r) for s in SOURCES for r in s.routes.values()]


def _toml(value):
    from injester.catalog.user_sources import _toml_value

    return _toml_value(value)


def as_pack(entry: dict) -> bytes:
    """A catalog entry written as a one-source pack."""
    lines = ["format = 1", 'name = "catalog"', "", f"[sources.{entry['id']}]"]
    lines += [f"{k} = {_toml(v)}" for k, v in entry.items() if k not in ("code", "id", "routes")]
    for name, route in entry["routes"].items():
        lines += ["", f'[sources.{entry["id"]}.routes."{name}"]']
        lines += [f"{k} = {_toml(v)}" for k, v in route.items()]
    return "\n".join(lines).encode()


def test_codes_and_ids_are_unique_and_permanent():
    codes = [s["code"] for s in RAW["sources"]]
    assert len(set(codes)) == len(codes) == len({s["id"] for s in RAW["sources"]})
    assert codes[:3] == ["PA0001", "PA0002", "PA0003"]  # never renumbered
    assert codes == sorted(codes)


@pytest.mark.parametrize("entry", RAW["sources"], ids=lambda e: e["id"])
def test_every_entry_passes_the_pack_verifier(entry):
    assert verify(as_pack(entry)) == []


def test_the_aggregators_are_there():
    ids = {s.id for s in SOURCES}
    for wanted in ("huggingface", "hdx", "socrata", "zenodo", "eurostat", "coingecko", "sec-edgar"):
        assert wanted in ids


PUBLIC_APIS_SAMPLE = """## Index
* [Sample](#sample)

### Sample
API | Description | Auth | HTTPS | CORS
|:---|:---|:---|:---|:---|
| [Sample API](https://sample.test/) | A sample API | No | Yes | Yes |
"""


def _shaped(route) -> object:
    """The smallest JSON that has rows where `records` and `transform` expect them."""
    if route.transform == "columns":
        leaf: object = {"a": [1, 2], "b": [3, 4]}
    elif route.transform == "lists":
        leaf = [[1700000000000, 42.0], [1700086400000, 43.0]]
    elif route.transform == "nested_series":
        leaf = {"USA": {"2020": 1.5}}
    elif route.transform == "values":
        leaf = {"1700000000": {"amount": 0.24, "date": 1700000000}}
    else:
        leaf = [{"a": 1}, {"a": 2}]
    data = leaf
    for part in reversed((route.records or "").split(".") if route.records else []):
        if part.isdigit():
            data = [{"pages": 1}] * int(part) + [data]
        else:
            data = {part: data}
    if route.paginate and route.paginate.get("type") == "page" and isinstance(data, list):
        data[0] = {"pages": 1}
    return data


@pytest.mark.parametrize("item", ITEMS, ids=lambda i: f"{i.source.id}/{i.route.name}")
def test_every_route_reads_a_recorded_response(item, tmp_path, monkeypatch):
    values = {**item.route.params}
    for name in placeholders(item.source.url_template(item.route)):
        values.setdefault(name, "sample")
    monkeypatch.setenv("FRED_API_KEY", "test-key")

    def handler(req):
        if dispatch.is_file_type(item):
            return httpx.Response(200, content=b"a,b\n1,2\n", headers={"content-type": "text/csv"})
        if item.route.transform == "public_apis":
            return httpx.Response(200, text=PUBLIC_APIS_SAMPLE)
        return httpx.Response(200, json=_shaped(item.route))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    if dispatch.is_file_type(item):
        saved = files.fetch_file(item.source, item.route, tmp_path, values, None, [], client=client)
        assert saved and saved[0].stat().st_size > 0
    else:
        rows = api.fetch(item.source, item.route, values, client=client)
        assert rows and all(isinstance(r, dict) for r in rows)


# ---- classic datasets: a word finds every relevant dataset ------------------------------


def _found(query: str) -> set[str]:
    from injester.search import lexical

    return {f"{h.item.source.id}/{h.item.route.name}" for h in lexical.search(query, ITEMS)}


def test_islp_finds_every_islp_dataset():
    islp = {f"islp/{r}" for s in SOURCES if s.id == "islp" for r in s.routes}
    assert len(islp) == 24 and islp <= _found("islp") and islp <= _found("ISLP")


def test_iris_finds_every_copy_of_iris():
    assert {"uci/iris", "rdatasets/iris", "seaborn-data/iris"} <= _found("iris")


def test_datasaurus_finds_every_datasaurus_set():
    dino = {f"datasaurus/{r}" for s in SOURCES if s.id == "datasaurus" for r in s.routes}
    assert len(dino) == 10
    assert dino | {"rdatasets/quartets-datasaurus_dozen"} <= _found("datasaurus")


@pytest.mark.parametrize(
    "query, wanted",
    [
        ("titanic", {"classics/titanic3", "seaborn-data/titanic", "rdatasets/titanic"}),
        ("mtcars", {"rdatasets/mtcars"}),
        ("anscombe", {"rdatasets/anscombe", "seaborn-data/anscombe"}),
        ("penguins", {"palmerpenguins/penguins", "seaborn-data/penguins"}),
        ("mnist", {"classics/mnist", "classics/fashion-mnist"}),
        ("gapminder", {"classics/gapminder", "rdatasets/gapminder-gapminder"}),
        ("yfinance", {"yahoo-finance/history", "yahoo-finance/quote"}),
    ],
)
def test_classic_names_find_their_datasets(query, wanted):
    assert wanted <= _found(query)


def test_github_files_are_pinned():
    """A branch can change under a catalog entry; a tag or commit can't."""
    for item in ITEMS:
        url = item.route.url or ""
        # public-apis is read live on purpose: following its branch is how new APIs show up
        if "raw.githubusercontent.com" in url and item.route.transform != "public_apis":
            ref = url.split("/")[5]
            assert ref not in ("main", "master"), url


def test_a_word_finds_only_what_is_about_it():
    """A source that names examples in its description doesn't pull in all its routes."""
    assert _found("iris") == {"uci/iris", "rdatasets/iris", "seaborn-data/iris"}
    assert _found("wine") == {"uci/wine", "uci/wine-quality"}
    assert "yahoo-finance/history" in _found("stock prices")
