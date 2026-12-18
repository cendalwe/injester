import io
import zipfile

import httpx
import pytest

from injester.catalog import user_sources
from injester.cli import add
from injester.cli.retrieve import RetrieveError
from injester.net import Blocked

PAGE = (
    "<html><body><table><caption>Rates</caption><tr><th>a</th><th>b</th></tr>"
    "<tr><td>1</td><td>2</td></tr><tr><td>3</td><td>4</td></tr></table></body></html>"
)


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def _zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a.csv", "x,y\n")
    return buf.getvalue()


@pytest.mark.parametrize(
    ("response", "kind", "extra"),
    [
        (
            httpx.Response(200, content=_zip(), headers={"content-type": "binary/octet-stream"}),
            "file",
            {},
        ),
        (
            httpx.Response(200, json={"conteudo": [{"a": 1}, {"a": 2}]}),
            "api",
            {"records": "conteudo"},
        ),
        (httpx.Response(200, json=[{"a": 1}]), "api", {}),
        (httpx.Response(200, text=PAGE, headers={"content-type": "text/html"}), "table", {}),
        (
            httpx.Response(
                200,
                text="<html><script src=app.js></script><app-root></app-root>",
                headers={"content-type": "text/html"},
            ),
            "browser",
            {},
        ),
    ],
)
def test_detect(response, kind, extra):
    with _client(lambda r: response) as c:
        found, found_tables, _ = add.detect("https://x.test/data", c)
    assert found.type == kind and found.route == extra
    if kind == "table":
        assert found_tables[0].caption == "Rates"


def test_detect_bot_check_raises_blocked():
    page = httpx.Response(403, text="<title>Just a moment...</title>")
    with _client(lambda r: page) as c, pytest.raises(Blocked, match="bot check"):
        add.detect("https://x.test/data", c)


def test_detect_other_errors_raise():
    with _client(lambda r: httpx.Response(404)) as c, pytest.raises(RetrieveError, match="404"):
        add.detect("https://x.test/missing", c)


def test_default_names():
    assert add.default_source_id("https://data.bls.gov/x") == "bls"
    assert add.default_source_id("https://en.wikipedia.org/wiki/X") == "wikipedia"
    url = "https://www.basketball-reference.com/leagues/NBA_{year}_per_game.html"
    assert add.default_route_name(url) == "nba-per-game"


def test_add_route_to_existing_source_skips_same_type():
    user_sources.append("w", {"type": "table"}, {"a": {"url": "https://a"}})
    assert user_sources.add_route("w", "b", {"type": "table", "url": "https://b"}) == "U0001"
    text = user_sources.path().read_text(encoding="utf-8")
    block = text[text.index("[sources.w.routes.b]") :]
    assert "type" not in block
    assert [r for r in user_sources.load().sources[0].routes] == ["a", "b"]
    with pytest.raises(ValueError, match="already has"):
        user_sources.add_route("w", "b", {"url": "https://c"})
