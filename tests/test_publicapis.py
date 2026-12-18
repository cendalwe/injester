"""public-apis (PA0029): the README parser, the filters, the catalog routes and /publicapis."""

import httpx
import pytest

from injester.catalog import loader
from injester.catalog.models import Item
from injester.sources import api, publicapis
from injester.sources.common import SourceError

README = """# Public APIs

### APILayer APIs
| API | Description | Call this API |
|:---|:---|:---|
| [IPstack](https://ipstack.com/) | Locate visitors by IP | [Run](https://x.test/) |

## MCP Servers

| Name | Description | Auth | Transport | Install |
|:---|:---|:---|:---|:---|
| [Some MCP](https://mcp.test/) | Not an API | `apiKey` | `stdio` | [Glama](https://g.test/) |

## Index

* [Government](#government)
* [Weather](#weather)

### Government
API | Description | Auth | HTTPS | CORS
|:---|:---|:---|:---|:---|
| [Census.gov](https://api.census.gov/) | The US Census Bureau's data | `apiKey` | Yes | Unknown |
| [FEC](https://api.open.fec.gov/) | US campaign data \\| filings | `apiKey` | Yes | Unknown |
| [USAspending](https://api.usaspending.gov/) | US federal spending data | No | Yes | Yes |

**[⬆ Back to Index](#index)**

### Weather
API | Description | Auth | HTTPS | CORS
|:---|:---|:---|:---|:---|
| [National Weather Service](https://api.weather.gov/) | US forecasts | `User-Agent` | Yes | Yes |
| [wttr.in](https://wttr.in/:help) | Weather in your terminal | No | Yes | Yes |
| [OldWeather](http://old.test/) | Weather, no https | No | No | No |

## License
[MIT](LICENSE)
| [Not An API](https://x.test/) | after the list | No | Yes | Yes |
"""


def _client(text: str = README, seen: list | None = None) -> httpx.Client:
    def handler(req):
        if seen is not None:
            seen.append(str(req.url))
        return httpx.Response(200, text=text)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_parse_reads_only_the_category_tables():
    rows = publicapis.parse(README)
    assert [r["name"] for r in rows] == [
        "Census.gov",
        "FEC",
        "USAspending",
        "National Weather Service",
        "wttr.in",
        "OldWeather",
    ]
    assert rows[0] == {
        "name": "Census.gov",
        "category": "Government",
        "description": "The US Census Bureau's data",
        "auth": "apiKey",
        "https": "yes",
        "cors": "unknown",
        "url": "https://api.census.gov/",
    }
    assert rows[1]["description"] == "US campaign data | filings"  # escaped pipe
    assert rows[2]["auth"] == "none" and rows[3]["auth"] == "User-Agent"
    assert publicapis.categories(rows) == [("Government", 3), ("Weather", 3)]


def test_search_needs_every_word_and_ranks_names_first():
    rows = publicapis.parse(README)
    assert [r["name"] for r in publicapis.search(rows, "weather")] == [
        "National Weather Service",
        "wttr.in",
        "OldWeather",
    ]
    assert [r["name"] for r in publicapis.search(rows, "US data")] == [
        "USAspending",
        "Census.gov",
        "FEC",
    ]
    assert publicapis.search(rows, "weather spending") == []
    assert publicapis.search(rows, "sus") == []  # "census" has no word starting with "sus"
    assert len(publicapis.search(rows, "  ")) == len(rows)


def test_select_filters():
    rows = publicapis.parse(README)
    names = lambda rs: [r["name"] for r in rs]  # noqa: E731
    assert names(publicapis.select(rows, auth="none", https="yes")) == ["USAspending", "wttr.in"]
    assert names(publicapis.select(rows, category="gov")) == ["Census.gov", "FEC", "USAspending"]
    assert names(publicapis.select(rows, category="WEATHER", query="terminal")) == ["wttr.in"]
    assert names(publicapis.select(rows, auth="apikey")) == ["Census.gov", "FEC"]


def test_a_page_that_isnt_the_list_is_an_error():
    with pytest.raises(SourceError, match="didn't look like the public-apis list"):
        publicapis.fetch(publicapis.README_URL, {}, client=_client("<html>moved</html>"))


def test_unknown_params_and_categories_are_refused():
    with pytest.raises(SourceError, match="not colour"):
        publicapis.fetch(publicapis.README_URL, {"colour": "red"}, client=_client())
    with pytest.raises(SourceError, match="Categories: Government, Weather"):
        publicapis.fetch(publicapis.README_URL, {"category": "anime"}, client=_client())


def _route(name: str) -> Item:
    src = loader.find(loader.parse(loader.load_raw()), "PA0029")
    assert src is not None and src.id == "public-apis"
    return Item(src, src.routes[name])


def test_catalog_routes_read_the_live_readme():
    seen: list[str] = []
    item = _route("all")
    rows = api.fetch(item.source, item.route, client=_client(seen=seen))
    assert len(rows) == 6 and set(rows[0]) == set(publicapis.COLUMNS)
    assert seen == [publicapis.README_URL]  # no query string added to the README's URL
    item = _route("no-auth")
    rows = api.fetch(item.source, item.route, client=_client())
    assert [r["name"] for r in rows] == ["USAspending", "wttr.in"]
    item = _route("search")
    rows = api.fetch(item.source, item.route, {"query": "weather"}, client=_client())
    assert rows[0]["name"] == "National Weather Service"
    item = _route("category")
    rows = api.fetch(item.source, item.route, {"category": "Government"}, client=_client())
    assert len(rows) == 3


def test_search_finds_the_source_in_the_catalog():
    from injester.search import lexical

    items = loader.items(loader.parse(loader.load_raw()))
    hits = lexical.search("public apis", items)
    assert hits and hits[0].item.source.code == "PA0029"


@pytest.fixture
def wide(monkeypatch):
    """Rich wraps titles to the table's width, which differs by OS; give it room."""
    from injester.cli import dedicated

    monkeypatch.setattr(dedicated.console, "width", 200)


def test_publicapis_command_lists_categories_and_searches(monkeypatch, capsys, wide):
    from injester.cli import dedicated

    monkeypatch.setattr(
        publicapis, "load", lambda net, url=publicapis.README_URL: publicapis.parse(README)
    )
    assert dedicated.run_publicapis("") is None
    out = capsys.readouterr().out
    assert "6 APIs in 2 categories" in out and "Government" in out
    assert dedicated.run_publicapis("weather", yes=True) is None
    out = capsys.readouterr().out
    assert "National Weather Service" in out and "1-3 of 3" in out
    assert dedicated.run_publicapis("weather", free=True, yes=True) is None
    out = capsys.readouterr().out
    assert "wttr.in" in out and "National Weather Service" not in out
    with pytest.raises(dedicated.RetrieveError, match="no APIs for 'anime'"):
        dedicated.run_publicapis("anime")


def test_publicapis_command_shows_details_then_stops(monkeypatch, capsys, wide):
    from injester.cli import dedicated

    monkeypatch.setattr(
        publicapis, "load", lambda net, url=publicapis.README_URL: publicapis.parse(README)
    )
    answers = iter(["9", "1", ""])
    monkeypatch.setattr(dedicated.Prompt, "ask", lambda *a, **k: next(answers))
    assert dedicated.run_publicapis("census") is None
    out = capsys.readouterr().out
    assert "Type one number" in out
    assert "https://api.census.gov/" in out
    assert "/add <endpoint url> --to apis/census.gov/<dataset>" in out


def test_publicapis_command_saves_results_through_get(monkeypatch, tmp_path):
    from injester.cli import dedicated

    monkeypatch.setattr(
        publicapis, "load", lambda net, url=publicapis.README_URL: publicapis.parse(README)
    )
    monkeypatch.setattr(dedicated.Prompt, "ask", lambda *a, **k: "s")
    calls = []
    monkeypatch.setattr(
        dedicated, "download", lambda item, out, fmt, params, *a: calls.append((item, params))
    )
    dedicated.run_publicapis("weather", free=True, out=tmp_path)
    ((item, params),) = calls
    assert item.source.code == "PA0029" and item.route.name == "search"
    assert params == {"query": "weather", "auth": "none"}


def test_shell_knows_the_command_and_its_aliases():
    from injester.cli import shell

    assert any(c.name == "publicapis" for c in shell.COMMANDS)
    assert shell.ALIASES["papi"] == shell.ALIASES["public-apis"] == "publicapis"
