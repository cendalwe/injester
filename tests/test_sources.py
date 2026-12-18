import csv
import io
import zipfile

import httpx
import pytest

from injester import paths, secrets
from injester.catalog import loader, user_sources
from injester.catalog.models import Item, Route, Source, placeholders
from injester.sources import api, files, kaggle, tables
from injester.sources.common import SourceError, apply_auth, fill_url

# ---- placeholders, auth, secrets ---------------------------------------------


def test_placeholders_and_fill_url():
    assert placeholders("https://x/{kind}/{year}?a={year}") == ["kind", "year"]
    url, rest = fill_url("https://x/{year}.zip", {"year": "2024", "page": 2})
    assert url == "https://x/2024.zip" and rest == {"page": 2}
    with pytest.raises(SourceError, match="year"):
        fill_url("https://x/{year}", {})


def test_secrets_order(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (paths.config_dir() / ".env").write_text("MYAPI_KEY=from-config\n", encoding="utf-8")
    assert secrets.get("MYAPI_KEY") == "from-config"
    (tmp_path / ".env").write_text("MYAPI_KEY=from-cwd\n", encoding="utf-8")
    assert secrets.get("MYAPI_KEY") == "from-cwd"
    monkeypatch.setenv("MYAPI_KEY", "from-env")
    assert secrets.get("MYAPI_KEY") == "from-env"


def test_auth_styles_and_missing_key_message(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    headers, params = {}, {}
    with pytest.raises(SourceError) as err:
        apply_auth({"type": "bearer", "key_env": "MYAPI_KEY"}, headers, params)
    assert "MYAPI_KEY=" in str(err.value)
    monkeypatch.setenv("MYAPI_KEY", "s3cret")
    apply_auth({"type": "bearer", "key_env": "MYAPI_KEY"}, headers, params)
    assert headers["Authorization"] == "Bearer s3cret"
    apply_auth({"type": "header", "name": "X-Key", "key_env": "MYAPI_KEY"}, headers, params)
    apply_auth({"type": "query", "name": "k", "key_env": "MYAPI_KEY"}, headers, params)
    assert headers["X-Key"] == "s3cret" and params["k"] == "s3cret"


def test_api_sends_key_and_fills_url(monkeypatch):
    monkeypatch.setenv("MYAPI_KEY", "abc")
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"data": [{"a": 1}]})

    src = Source(code="U0001", id="crm", name="CRM", key_env="MYAPI_KEY", paid=True)
    route = Route(name="r", url="https://api.test/{kind}", params={"kind": "x"}, records="data")
    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        rows = api.fetch(src, route, {"limit": 5}, client=c)
    assert rows == [{"a": 1}]
    assert seen["url"] == "https://api.test/x?limit=5"
    assert seen["auth"] == "Bearer abc"


# ---- sources.toml --------------------------------------------------------------


def test_append_keeps_comments_and_assigns_codes():
    code1 = user_sources.append(
        "one", {"type": "table", "name": "One"}, {"t": {"url": "https://a"}}
    )
    code2 = user_sources.append("two", {"type": "kaggle"}, {"d": {"dataset": "o/s"}})
    assert (code1, code2) == ("U0001", "U0002")
    text = user_sources.path().read_text(encoding="utf-8")
    assert "# PLACEHOLDERS" in text and text.index("[sources.one]") < text.index("[sources.two]")
    loaded = user_sources.load()
    assert [s.code for s in loaded.sources] == ["U0001", "U0002"] and not loaded.problems
    with pytest.raises(ValueError):
        user_sources.append("one", {}, {"t": {"url": "https://b"}})


def test_hand_added_source_gets_next_code():
    user_sources.append("one", {"type": "table"}, {"t": {"url": "https://a"}})
    file = user_sources.path()
    file.write_text(
        file.read_text(encoding="utf-8")
        + '\n[sources.mine]\ntype = "file"\n\n[sources.mine.routes.f]\n'
        'url = "https://x/f.csv"\n',
        encoding="utf-8",
    )
    loaded = user_sources.load()
    assert {s.id: s.code for s in loaded.sources} == {"one": "U0001", "mine": "U0002"}
    assert any("assigned code U0002" in p for p in loaded.problems)
    assert 'code = "U0002"' in file.read_text(encoding="utf-8")


def test_mistakes_are_messages_not_crashes():
    user_sources.ensure_file()
    file = user_sources.path()
    file.write_text(
        file.read_text(encoding="utf-8")
        + '\n[sources.bad]\ncode = "U0001"\ntype = "nope"\n[sources.bad.routes.r]\nurl = "x"\n'
        + '\n[sources.k]\ncode = "U0002"\ntype = "kaggle"\n[sources.k.routes.r]\n'
        + 'colour = "red"\n'
        + '\n[sources.ok]\ncode = "U0003"\ntype = "table"\n[sources.ok.routes.r]\nurl = "https://a"\n',
        encoding="utf-8",
    )
    loaded = user_sources.load()
    assert [s.id for s in loaded.sources] == ["ok"]
    text = " ".join(loaded.problems)
    assert "type must be one of" in text and "dataset" in text and "colour" in text

    file.write_text("[sources.broken\n", encoding="utf-8")
    assert "mistake" in user_sources.load().problems[0]


def test_loader_merges_user_sources_into_search():
    from injester.search.lexical import search

    user_sources.append(
        "bls",
        {"type": "file", "name": "U.S. Bureau of Labor Statistics", "group": "USA"},
        {"qcew": {"url": "https://p/qcew/{year}", "params": {"year": "2024"}}},
    )
    sources = loader.load()
    assert any(s.code == "PA0001" for s in sources) and any(s.code == "U0001" for s in sources)
    hit = search("qcew", loader.items(sources))[0]
    assert hit.item.source.code == "U0001" and hit.item.source.local


# ---- files and kaggle ----------------------------------------------------------


def _zip(name: str, data: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, data)
    return buf.getvalue()


LATIN_CSV = '"ÓRGÃO";"VALOR"\n"Ministério";"1,5"\n'.encode("latin-1")


def test_file_download_unzips_and_converts(tmp_path):
    def handler(request):
        if request.url.path == "/download/revenue/2024":
            return httpx.Response(302, headers={"location": "https://cdn.test/2024_Revenue.zip"})
        return httpx.Response(200, content=_zip("2024_Revenue.csv", LATIN_CSV))

    src = Source(code="U0001", id="portal", name="Portal", type="file")
    route = Route(name="revenue", url="https://p.test/download/revenue/{year}")
    notes = []
    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as c:
        out = files.fetch_file(src, route, tmp_path, {"year": "2024"}, None, notes, client=c)
    assert [p.name for p in out] == ["2024_Revenue.csv"]
    assert not list(tmp_path.glob("*.zip"))
    rows = list(csv.reader(out[0].open(encoding="utf-8")))
    assert rows == [["ÓRGÃO", "VALOR"], ["Ministério", "1,5"]]
    assert "converted" in notes[0]


def test_large_download_asks_and_can_cancel(tmp_path):
    big = 200 * 1024 * 1024

    def handler(request):
        return httpx.Response(200, headers={"content-length": str(big)}, content=b"")

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        with pytest.raises(SourceError, match="Cancelled"):
            files.stream_download(c, "https://x/big.zip", tmp_path, confirm=lambda n: False)
    assert not list(tmp_path.iterdir())


def test_zip_slip_is_blocked(tmp_path):
    z = tmp_path / "evil.zip"
    z.write_bytes(_zip("../escape.txt", b"x"))
    out = files.extract(z, tmp_path / "dest")
    assert out == [] and not (tmp_path / "escape.txt").exists()


def test_convert_false_keeps_file_as_is(tmp_path):
    f = tmp_path / "a.csv"
    f.write_bytes(LATIN_CSV)
    files.finish([f], Route(name="r", convert=False), [])
    assert f.read_bytes() == LATIN_CSV


def test_kaggle_lists_then_downloads(tmp_path):
    def handler(request):
        if "/datasets/list/" in request.url.path:
            return httpx.Response(200, json={"datasetFiles": [{"name": "a.csv", "totalBytes": 9}]})
        return httpx.Response(200, content=_zip("a.csv", b"x,y\n1,2\n"))

    src = Source(code="U0002", id="k", name="K", type="kaggle")
    route = Route(name="d", dataset="https://www.kaggle.com/datasets/owner/slug")
    notes = []
    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        out = kaggle.fetch_kaggle(src, route, tmp_path, {}, None, notes, client=c)
    assert [p.name for p in out] == ["a.csv"] and "owner/slug" in notes[0]
    assert kaggle.handle("owner/slug") == "owner/slug"
    with pytest.raises(SourceError):
        kaggle.handle("just-a-name")


# ---- HTML tables ---------------------------------------------------------------

PAGE = """<html><body>
<table class="infobox"><tr><th>layout</th><td>x</td></tr><tr><td>a</td><td>b</td></tr></table>
<h2>Economies</h2>
<table class="wikitable">
  <caption>GDP by country<sup class="reference">[1]</sup></caption>
  <tr><th rowspan="2">Country</th><th colspan="2">IMF</th></tr>
  <tr><th>Estimate</th><th>Year</th></tr>
  <tr><td>Brazil<sup class="reference">[n 1]</sup></td>
      <td><span style="display:none">0002</span>2,100</td><td>2025</td></tr>
  <tr><td rowspan="2">Chile</td><td>300</td><td>2024</td></tr>
  <tr><td>310</td><td>2025</td></tr>
</table>
<table><tr><th>Only</th><th>Two</th></tr><tr><td>1</td><td>2</td></tr><tr><td>3</td><td>4</td></tr></table>
</body></html>"""


def test_table_parser_handles_spans_footnotes_and_layout():
    ts = tables.parse_tables(PAGE)
    assert len(ts) == 2  # the infobox is skipped
    t = ts[0]
    assert t.caption == "GDP by country"
    assert t.columns == ["Country", "IMF / Estimate", "IMF / Year"]
    assert t.rows == [
        {"Country": "Brazil", "IMF / Estimate": "2,100", "IMF / Year": "2025"},
        {"Country": "Chile", "IMF / Estimate": "300", "IMF / Year": "2024"},
        {"Country": "Chile", "IMF / Estimate": "310", "IMF / Year": "2025"},
    ]


def test_choose_by_match_index_and_errors():
    ts = tables.parse_tables(PAGE)
    assert tables.choose(ts, Route(name="r", match="gdp")).index == 0
    assert tables.choose(ts, Route(name="r", table=1)).columns == ["Only", "Two"]
    with pytest.raises(SourceError, match="2 table"):
        tables.choose(ts, Route(name="r", table=5))
    with pytest.raises(SourceError, match="No table mentions"):
        tables.choose(ts, Route(name="r", match="weather"))


def test_fetch_table_reports_bot_checks():
    def handler(request):
        return httpx.Response(403, text="<title>Just a moment...</title> challenge")

    src = Source(code="U0003", id="w", name="W", type="table")
    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        with pytest.raises(SourceError, match="bot check"):
            tables.fetch_table(src, Route(name="r", url="https://x"), {}, client=c)


def test_item_kind_uses_route_override():
    src = Source(code="U1", id="b", name="B", type="api")
    assert Item(src, Route(name="r", type="browser", url="https://x")).kind == "browser"


def test_a_converted_tsv_is_named_csv(tmp_path):
    from injester.sources import files

    f = tmp_path / "dino.tsv"
    f.write_text("dataset\tx\ty\ndino\t55.4\t97.2\n", encoding="utf-8")
    notes: list[str] = []
    out = files.finish([f], Route(name="d"), notes)
    assert [p.name for p in out] == ["dino.csv"] and not f.exists()
    assert out[0].read_text(encoding="utf-8").splitlines()[1] == "dino,55.4,97.2"
    assert "from utf-8 tabs to utf-8 commas" in notes[0]
