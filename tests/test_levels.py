import httpx
import pytest

from injester import net, settings
from injester.catalog import user_sources
from injester.catalog.models import Item, Route, Source
from injester.cli import add, retrieve
from injester.cli.retrieve import RetrieveError
from injester.cli.shell import Shell, level_badge
from injester.net import Blocked, Fetcher


def _mock(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def _answers(monkeypatch, *replies):
    it = iter(replies)
    monkeypatch.setattr(retrieve.Prompt, "ask", lambda *a, **k: next(it))


# ---- settings ------------------------------------------------------------------


def test_default_set_and_keep_other_settings(monkeypatch):
    assert settings.fetch_level() == 2
    cfg = settings.config_file()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text('[export]\nout_dir = "/data"\n', encoding="utf-8")
    settings.set_fetch_level(4)
    assert settings.fetch_level() == 4
    settings.set_fetch_level(1)
    text = cfg.read_text(encoding="utf-8")
    assert 'out_dir = "/data"' in text and text.count("level =") == 1
    assert settings.fetch_level() == 1
    monkeypatch.setenv(settings.ENV_LEVEL, "5")
    assert settings.fetch_level() == 5


@pytest.mark.parametrize("bad", [0, 6, -1, "3.5", "high", True, 2.0])
def test_bad_levels_are_rejected(bad):
    assert settings.parse_level(bad) is None
    with pytest.raises(ValueError):
        settings.set_fetch_level(bad)


def test_mistake_in_file_falls_back_to_default():
    cfg = settings.config_file()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text("[fetch]\nlevel = 9\n", encoding="utf-8")
    level, problem = settings.level_and_problem()
    assert level == 2 and "isn't 1-5" in problem


def test_welcome_badge_only_when_changed():
    assert level_badge() is None
    settings.set_fetch_level(5)
    assert "5 · maximum" in level_badge().plain
    with retrieve.console.capture() as cap:
        retrieve.console.print(Shell().welcome())
    assert "fetch  level 5 · maximum" in cap.get()


def test_shell_level_command(capsys):
    Shell().handle("/level 3")
    assert settings.fetch_level() == 3
    Shell().handle("/level 7")
    out = capsys.readouterr().out
    assert "3 · browser-like" in out and "1 to 5" in out
    assert settings.fetch_level() == 3


# ---- detecting blocks and etiquette --------------------------------------------


@pytest.mark.parametrize(
    ("status", "headers", "body", "expect"),
    [
        (403, {}, "<title>Just a moment...</title>", "bot check"),
        (503, {}, "cf-chl-bypass", "bot check"),
        (200, {"cf-mitigated": "challenge"}, "", "bot check"),
        (403, {}, "nope", "403 Forbidden"),
        (200, {}, "<script src=/cdn-cgi/challenge-platform/x.js>", None),  # normal CF page
        (404, {}, "not found", None),
    ],
)
def test_blocked_reason(status, headers, body, expect):
    reason = net.blocked_reason(status, headers, body)
    assert (expect in reason) if expect else reason is None


def test_level_1_obeys_robots_txt():
    def handler(r):
        if r.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private\n")
        return httpx.Response(200, json=[{"a": 1}])

    with Fetcher(1, client=_mock(handler)) as f:
        assert f.get("https://x.test/open").status == 200
        with pytest.raises(Blocked, match="robots.txt"):
            f.get("https://x.test/private/data")
    with Fetcher(2, client=_mock(handler)) as f:  # level 2 doesn't check robots.txt
        assert f.get("https://x.test/private/data").status == 200


def test_waits_when_asked_then_succeeds(monkeypatch):
    monkeypatch.setattr(net.time, "sleep", lambda s: None)
    replies = iter([httpx.Response(429, headers={"retry-after": "1"}), httpx.Response(200)])
    with Fetcher(2, client=_mock(lambda r: next(replies))) as f:
        assert f.get("https://x.test/").status == 200


def test_level_4_without_add_on_explains(monkeypatch):
    monkeypatch.setattr(net, "stealth_available", lambda: False)
    assert "injester setup browser" in net.level_ready(4)


# ---- choosing the level for a run ----------------------------------------------


def _item(**route_kw):
    return Item(Source(code="U0001", id="s", name="S", local=True), Route(name="r", **route_kw))


def test_run_level_uses_saved_then_asks_above_setting(monkeypatch):
    monkeypatch.setattr(retrieve, "level_ready", lambda n: None)
    assert retrieve.run_level(_item(), None, False) == 2
    assert retrieve.run_level(_item(fetch_level=5), None, False) == 5  # consented when saved
    _answers(monkeypatch, "maybe", "no")
    with pytest.raises(RetrieveError, match="Not run"):
        retrieve.run_level(_item(), 4, False)
    _answers(monkeypatch, "yes")
    assert retrieve.run_level(_item(), 4, False) == 4
    assert retrieve.run_level(_item(), 4, True) == 4  # --yes


def test_blocked_message_suggests_next_level():
    msg = retrieve.blocked_message(Blocked("https://x.test", 403, "403, bot check", 2), _item())
    assert "--level 3" in msg and "fetch_level = 3" in msg


def test_add_raises_level_with_consent_and_saves_it(monkeypatch):
    monkeypatch.setattr(add, "level_ready", lambda n: None)
    tried = []

    def fake_detect(url, f, *rest):
        tried.append(f.level)
        if f.level < 4:
            raise Blocked(url, 403, "403, bot check", f.level)
        return add.Found("api", {"records": "data"}, "a JSON API"), [], ""

    monkeypatch.setattr(add, "detect", fake_detect)
    _answers(monkeypatch, "yes", "yes", "src/rows")
    add.run_add("https://x.test/api")
    assert tried == [2, 3, 4]
    route = user_sources.load().sources[0].routes["rows"]
    assert route.fetch_level == 4


def test_add_stops_when_user_says_no(monkeypatch):
    monkeypatch.setattr(add, "level_ready", lambda n: None)

    def fake_detect(url, f, *rest):
        raise Blocked(url, 403, "403, bot check", f.level)

    monkeypatch.setattr(add, "detect", fake_detect)
    _answers(monkeypatch, "no")
    with pytest.raises(RetrieveError, match="Not saved"):
        add.run_add("https://x.test/api")
    assert not user_sources.load().sources


def test_bad_fetch_level_in_sources_is_a_message():
    user_sources.ensure_file()
    with user_sources.path().open("a") as f:
        f.write('\n[sources.x]\ntype = "api"\n')
        f.write('[sources.x.routes.r]\nurl = "https://x"\nfetch_level = 8\n')
    loaded = user_sources.load()
    assert any("fetch_level" in p for p in loaded.problems)


# ---- levels 4-5: the stealth browser earns cookies that later requests reuse ----


class _FakeCurlResponse:
    def __init__(self, status, body=b"", headers=None):
        self.status_code, self.content = status, body
        self.url, self.headers, self.encoding, self.reason = (
            "https://x.test/",
            headers or {},
            None,
            "",
        )


class _FakeSession:
    def __init__(self, ok_with_cookie=True):
        self.cookies = {}
        self.sent = []
        self.ok_with_cookie = ok_with_cookie

    def set(self, name, value, domain=""):
        self.cookies[name] = value

    def get(self, url, headers=None, **kw):
        self.sent.append(headers)
        if self.ok_with_cookie and self.cookies.get("cf_clearance"):
            return _FakeCurlResponse(200, b'{"ok": true}')
        return _FakeCurlResponse(403, b"<title>Just a moment...</title>")

    def close(self):
        pass


def _stealth_page(*a, **k):
    return net.Resp(
        200,
        "https://x.test/",
        {},
        b"<html><table></table></html>",
        "utf-8",
        cookies=[{"name": "cf_clearance", "value": "abc", "domain": "x.test"}],
        user_agent="StealthUA/1",
    )


def _fetcher_with(monkeypatch, level, session):
    calls = []
    monkeypatch.setattr(net, "stealth_fetch", lambda *a, **k: calls.append(k) or _stealth_page())
    f = Fetcher(level, proxies=[])
    f._curl = type("S", (), {})()
    f._curl.cookies = session
    f._curl.get = session.get
    f._curl.close = session.close
    return f, calls


def test_level_4_reuses_browser_cookies(monkeypatch):
    session = _FakeSession()
    f, calls = _fetcher_with(monkeypatch, 4, session)
    resp = f.get("https://x.test/api")
    assert resp.status == 200 and resp.json() == {"ok": True}
    assert calls[0]["solve"] is False  # level 4 doesn't solve challenges
    assert session.sent[-1]["User-Agent"] == "StealthUA/1"  # cookies go with the browser's UA


def test_level_5_solves_and_falls_back_to_the_browser_page(monkeypatch):
    session = _FakeSession(ok_with_cookie=False)
    f, calls = _fetcher_with(monkeypatch, 5, session)
    resp = f.get("https://x.test/page")
    assert calls[0]["solve"] is True
    assert resp.status == 200 and b"<table>" in resp.content  # the page the browser got
