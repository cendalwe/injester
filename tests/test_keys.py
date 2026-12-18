import httpx
import pytest

from injester import net, secrets
from injester.catalog import user_sources
from injester.catalog.models import Route, Source
from injester.cli import add, retrieve
from injester.cli.retrieve import RetrieveError
from injester.sources import api
from injester.sources.common import SourceError

FAKE_KEY = "test-key-0123456789"


def _mock(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def _answers(monkeypatch, *replies):
    it = iter(replies)

    def ask(*a, **k):  # like rich: an empty answer takes the default
        reply = next(it)
        return reply if reply or "default" not in k else str(k["default"])

    monkeypatch.setattr(retrieve.Prompt, "ask", ask)


@pytest.fixture
def dotenv(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(f"FEC_KEY={FAKE_KEY}\nOTHER=1\n", encoding="utf-8")
    return tmp_path


def test_merge_query_adds_params_to_the_urls_own():
    url, params = net.merge_query("https://x/a?year=2024&page=1", {"page": 2})
    assert url == "https://x/a" and params == [("year", "2024"), ("page", 2)]


def test_json_403_is_not_a_bot_block():
    assert net.blocked_reason(403, {"content-type": "application/json"}, "{}") is None


def test_until_empty_pages_keep_the_query_and_send_the_key(dotenv):
    seen = []

    def handler(r):
        seen.append((r.url.params.get("year"), r.headers.get("X-Api-Key")))
        page = int(r.url.params["page"])
        return httpx.Response(200, json=[{"n": page}] * (2 if page < 3 else 0))

    src = Source(
        code="U0001",
        id="p",
        name="P",
        key_env="FEC_KEY",
        auth={"type": "header", "name": "X-Api-Key"},
    )
    route = Route(
        name="r",
        url="https://x/candidates?year={year}",
        params={"year": "2023", "page": "1"},
        paginate={"type": "until_empty", "param": "page"},
    )
    rows = api.fetch(src, route, client=_mock(handler))
    assert len(rows) == 4 and len(seen) == 3
    assert all(s == ("2023", FAKE_KEY) for s in seen)


def test_page_cap_leaves_a_note():
    route = Route(name="r", url="https://x", paginate={"type": "until_empty", "max_pages": 2})
    notes = []
    rows = api.fetch(
        Source(code="U1", id="s", name="S"),
        route,
        client=_mock(lambda r: httpx.Response(200, json=[{"a": 1}])),
        notes=notes,
    )
    assert len(rows) == 2 and "-p page=3" in notes[0]


def test_refused_key_names_the_variable(dotenv):
    src = Source(code="U1", id="s", name="S", key_env="FEC_KEY")
    with pytest.raises(SourceError, match="refused the key in FEC_KEY") as exc:
        api.fetch(
            src, Route(name="r", url="https://x"), client=_mock(lambda r: httpx.Response(401))
        )
    assert FAKE_KEY not in str(exc.value)


def test_detect_401_asks_for_a_key_with_readable_message():
    body = '{"error":"No API key supplied. Résumé search needs a key."}'.encode("latin-1")
    resp = httpx.Response(
        401, content=body, headers={"content-type": "application/json;charset=ISO-8859-1"}
    )
    with _mock(lambda r: resp) as c, pytest.raises(add.KeyNeeded, match="Résumé search"):
        add.detect("https://x/api", c)


def test_env_names_and_key_name_guess(dotenv):
    assert secrets.names() == ["FEC_KEY", "OTHER"]
    url = "https://api.open.fec.gov/v1/x"
    assert add._guess_key_name(url) == "FEC_KEY"


def test_split_query_keeps_placeholders_in_the_url():
    url, params = add._split_query("https://x/e?year={year}&page=1", {"year": "2024"})
    assert url == "https://x/e?year={year}" and params == {"page": "1", "year": "2024"}


def _fake_detect(monkeypatch):
    def detect(url, f, headers=None, params=None, auth=None):
        if (headers or {}).get("X-Api-Key") != FAKE_KEY:
            raise add.KeyNeeded(401, "No api_key was supplied.")
        return add.Found("api", {}, "a JSON API with 15 rows"), [], ""

    monkeypatch.setattr(add, "detect", detect)


def test_add_key_flow_saves_only_the_name(dotenv, monkeypatch):
    _fake_detect(monkeypatch)
    url = "https://api.open.fec.gov/v1/committees/?page=1"
    _answers(monkeypatch, "yes", "", "header", "X-Api-Key", "yes", "fec/committees")
    add.run_add(url)
    text = user_sources.path().read_text(encoding="utf-8")
    assert FAKE_KEY not in text
    src = user_sources.load().sources[0]
    assert src.key_env == "FEC_KEY"
    assert src.auth == {"type": "header", "name": "X-Api-Key"}
    assert src.routes["committees"].paginate == {"type": "until_empty", "param": "page"}
    # A second endpoint on the same site reuses the key without asking.
    _answers(monkeypatch, "no", "fec/candidates")
    add.run_add("https://api.open.fec.gov/v1/candidates/?page=1")
    route = user_sources.load().sources[0].routes["candidates"]
    assert route.key_env is None and route.auth is None  # inherited from the source


def test_add_without_a_key_explains(dotenv, monkeypatch):
    _fake_detect(monkeypatch)
    _answers(monkeypatch, "no")
    with pytest.raises(RetrieveError, match="put it in your .env"):
        add.run_add("https://api.example.org/data")
    _answers(monkeypatch, "yes", "MISSING_KEY")
    with pytest.raises(RetrieveError, match="MISSING_KEY=your-key"):
        add.run_add("https://api.example.org/data")
