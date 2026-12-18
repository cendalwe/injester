"""Google Sheets, against recorded responses (no network)."""

import httpx
import pytest

from injester import health
from injester.catalog import user_sources
from injester.catalog.models import Route, Source
from injester.cli import dedicated
from injester.cli.retrieve import RetrieveError
from injester.net import Fetcher
from injester.sources import gsheets
from injester.sources.common import SourceError

ID = "1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms"
EDIT = f"https://docs.google.com/spreadsheets/d/{ID}/edit"

# The HTML view lists tabs in a script block (as Google serves it today).
VIEW = (
    "<html><head><title>Budget 2026 - Google Sheets</title></head><body><script>"
    'var items = [];items.push({name: "Revenue", pageUrl: "https:\\/\\/x", gid: "0",'
    'initialSheet: ("0" == gid)});items.push({name: "Caf\\u00e9 \\x3d A\\/B", pageUrl: "y",'
    ' gid: "1234567",initialSheet: false});</script></body></html>'
)
# A "publish to web" page has plain tab buttons.
PUBVIEW = (
    "<html><title>Pub</title><ul id='sheet-menu'><li id=\"sheet-button-0\"><a href=#>One</a>"
    '</li><li id="sheet-button-55"><a href=#>Two</a></li></ul></html>'
)
CSV = {"0": b"mes,valor\njan,10\nfev,12\n", "1234567": b"a,b\n1,2\n"}


def handler(req: httpx.Request) -> httpx.Response:
    url = str(req.url)
    if url.endswith(f"/d/{ID}/htmlview"):
        return httpx.Response(200, text=VIEW)
    if "/d/e/PUBLISHEDxxxxxxxxxxxxxxxxxxxx/pubhtml" in url:
        return httpx.Response(200, text=PUBVIEW)
    if "/d/e/PUBLISHEDxxxxxxxxxxxxxxxxxxxx/pub?" in url:
        return httpx.Response(200, content=b"x,y\n1,2\n")
    if f"/d/{ID}/export" in url:
        gid = req.url.params["gid"]
        if gid in CSV:
            return httpx.Response(200, content=CSV[gid])
    if "PRIVATExxxxxxxxxxxxxxxxxxxxxxxxx" in url:
        return httpx.Response(302, headers={"location": "https://accounts.google.com/ServiceLogin"})
    if url.startswith("https://accounts.google.com"):
        return httpx.Response(200, text="<!doctype html><title>Sign in</title>")
    return httpx.Response(404)


def fetcher():
    return Fetcher(
        2, client=httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    )


@pytest.fixture
def google(monkeypatch):
    monkeypatch.setattr("injester.net.Fetcher", lambda level=None, **k: fetcher())
    monkeypatch.setattr(gsheets, "as_fetcher", lambda client, level=None: client or fetcher())


def test_links_are_understood():
    s = gsheets.parse(f"{EDIT}#gid=1234567")
    assert (s.id, s.published, s.gid) == (ID, False, "1234567")
    assert gsheets.parse(f"https://docs.google.com/spreadsheets/u/1/d/{ID}/edit?gid=5").gid == "5"
    assert gsheets.parse(ID).id == ID
    p = gsheets.parse(
        "https://docs.google.com/spreadsheets/d/e/2PACX-1vSabcdefghijklmnopqrstuv/pubhtml"
    )
    assert p.published and p.csv_url("7").endswith("pub?output=csv&single=true&gid=7")
    assert (
        gsheets.parse(EDIT).csv_url("0")
        == f"https://docs.google.com/spreadsheets/d/{ID}/export?format=csv&gid=0"
    )
    with pytest.raises(SourceError, match="isn't a Google Sheets link"):
        gsheets.parse("https://example.org/sheet")


def test_tabs_from_the_html_view():
    title, tabs = gsheets.tabs(gsheets.parse(EDIT), fetcher())
    assert title == "Budget 2026"
    assert [(t.gid, t.name) for t in tabs] == [("0", "Revenue"), ("1234567", "Café = A/B")]
    _, tabs = gsheets.tabs(
        gsheets.parse(
            "https://docs.google.com/spreadsheets/d/e/PUBLISHEDxxxxxxxxxxxxxxxxxxxx/pubhtml"
        ),
        fetcher(),
    )
    assert [(t.gid, t.name) for t in tabs] == [("0", "One"), ("55", "Two")]


def test_private_and_missing_sheets():
    with pytest.raises(SourceError, match="Private sheets aren't supported yet"):
        gsheets.tabs(gsheets.parse("PRIVATExxxxxxxxxxxxxxxxxxxxxxxxx"), fetcher())
    with pytest.raises(SourceError, match="No such sheet") as exc:
        gsheets.tabs(gsheets.parse("MISSINGxxxxxxxxxxxxxxxxxxxxxxxxxx"), fetcher())
    assert exc.value.status == 404


def test_picking_tabs():
    tabs = [gsheets.Tab("0", "Revenue"), gsheets.Tab("9", "Expenses")]
    assert gsheets.pick(tabs, None, None) == tabs
    assert gsheets.pick(tabs, "all", "9") == tabs
    assert gsheets.pick(tabs, None, "9") == [tabs[1]]
    assert gsheets.pick(tabs, "expenses,0", None) == [tabs[1], tabs[0]]
    with pytest.raises(SourceError, match="No tab 'x'.*Revenue \\(gid 0\\)"):
        gsheets.pick(tabs, "x", None)


def test_fetch_saves_one_csv_per_tab(tmp_path):
    route = Route(name="r", url=EDIT, tab="all", convert=False)
    src = Source(code="U1", id="b", name="B", type="gsheets", routes={"r": route})
    notes = []
    files = gsheets.fetch_gsheets(
        src, route, tmp_path, {}, None, notes, client=fetcher().__enter__()
    )
    assert sorted(f.name for f in files) == ["Café-A-B.csv", "Revenue.csv"]
    assert (tmp_path / "Revenue.csv").read_bytes() == CSV["0"]
    assert "2 of 2 tab(s)" in notes[0]


def test_tabs_whose_names_make_one_file_name_are_both_kept(tmp_path, monkeypatch):
    """The sheet's owner names the tabs: "A/B" and "A B" both become A-B, and the second
    must not replace the first."""
    two = [gsheets.Tab("0", "A/B"), gsheets.Tab("1234567", "A B")]
    monkeypatch.setattr(gsheets, "tabs", lambda *a, **k: ("Budget", two))
    route = Route(name="r", url=EDIT, tab="all", convert=False)
    src = Source(code="U1", id="b", name="B", type="gsheets", routes={"r": route})
    files = gsheets.fetch_gsheets(src, route, tmp_path, {}, None, [], client=fetcher().__enter__())
    assert len(files) == 2 and len({f.name for f in files}) == 2
    assert sorted(f.read_bytes() for f in files) == sorted(CSV.values())


def test_a_sign_in_page_instead_of_csv_is_private(tmp_path, monkeypatch):
    route = Route(name="r", url=EDIT, tab="0")
    src = Source(code="U1", id="b", name="B", type="gsheets", routes={"r": route})
    monkeypatch.setitem(CSV, "0", b"<!DOCTYPE html><html>Sign in</html>")
    with pytest.raises(SourceError, match="private"):
        gsheets.fetch_gsheets(src, route, tmp_path, {}, None, [], client=fetcher().__enter__())
    assert not list(tmp_path.glob("*.csv"))


def test_google_auth_is_reserved_for_later(tmp_path):
    route = Route(name="r", url=EDIT, auth={"type": "google", "key_env": "GOOGLE_TOKEN"})
    src = Source(code="U1", id="b", name="B", type="gsheets", routes={"r": route})
    assert gsheets.sheets_auth(None, None) == {}
    with pytest.raises(SourceError, match="support is on the way"):
        gsheets.fetch_gsheets(src, route, tmp_path, {}, None, [], client=fetcher().__enter__())


def test_command_with_the_links_tab(google, tmp_path, capsys):
    path = dedicated.run_gsheets(f"{EDIT}#gid=1234567", out=tmp_path, yes=True)
    files = list(path.rglob("*.csv"))
    assert len(files) == 1 and files[0].read_text(encoding="utf-8").startswith("a,b")
    out = capsys.readouterr().out
    assert "← in the link" in out and "Budget 2026" in out
    assert health.score(f"{EDIT}#gid=1234567").percent == 100


def test_command_asks_which_tabs(google, tmp_path, monkeypatch):
    answers = iter(["9", "2"])
    monkeypatch.setattr("rich.prompt.Prompt.ask", lambda *a, **k: next(answers))
    path = dedicated.run_gsheets(EDIT, out=tmp_path)
    assert [f.name for f in path.rglob("*.csv")] == [f"{gsheets.safe_part('Café = A/B')}.csv"]


def test_command_tab_option_and_save(google, tmp_path):
    dedicated.run_gsheets(EDIT, tab="Revenue", out=tmp_path, yes=True, save="fin/budget/revenue")
    raw = user_sources.raw_sources()["budget"]
    assert raw["type"] == "gsheets" and raw["group"] == "fin"
    assert raw["routes"]["revenue"] == {"url": EDIT, "tab": "0"}
    with pytest.raises(RetrieveError, match="No tab 'nope'"):
        dedicated.run_gsheets(EDIT, tab="nope", out=tmp_path, yes=True)


def test_saved_sheets_pass_the_pack_verifier(google, tmp_path):
    from injester.packs import export
    from injester.packs.verify import verify

    dedicated.run_gsheets(EDIT, out=tmp_path, yes=True, save="fin/budget/all")
    path, n = export.export("fin", cwd=tmp_path)
    assert n == 1 and verify(path.read_bytes()) == []
    bad = path.read_text(encoding="utf-8").replace(
        "docs.google.com/spreadsheets", "example.org/sheets"
    )
    assert any("not a Google Sheets link" in e for e in verify(bad.encode()))
