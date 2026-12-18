"""Integrity scores."""

import httpx
import pytest

from injester import health
from injester.catalog.models import Item, Route, Source
from injester.net import Blocked
from injester.sources.common import SourceError


def _item(url="https://example.org/data.csv", kind="file", **route):
    r = Route(name="r", url=url, **route)
    return Item(Source(code="U0001", id="s", name="S", type=kind, routes={"r": r}), r)


def test_scores_weigh_newer_outcomes_more():
    k = "https://example.org/a"
    assert health.score(k) is None
    for _ in range(5):
        health.record(k, "ok")
    assert health.score(k).percent == 100
    health.record(k, "error")
    s = health.score(k).percent
    assert 70 < s < 90  # one fresh failure hurts more than an old one
    for _ in range(5):
        health.record(k, "ok")
    assert health.score(k).percent > s


def test_only_the_last_20_count():
    k = "x"
    for _ in range(30):
        health.record(k, "error")
    for _ in range(20):
        health.record(k, "ok")
    assert health.score(k).percent == 100 and len(health.score(k).outcomes) == 20


def test_two_gone_in_a_row_means_likely_broken():
    k = "https://example.org/dropped"
    for _ in range(18):
        health.record(k, "ok")
    health.record(k, "gone")
    assert health.score(k).percent > 10
    health.record(k, "gone")
    sc = health.score(k)
    assert sc.percent <= 10 and sc.label in ("likely broken", "broken")


def test_pings_count_half():
    health.record("a", "ok")
    health.record("a", "error", ping=True)
    health.record("b", "ok")
    health.record("b", "error")
    assert health.score("a").percent > health.score("b").percent


def test_the_30_percent_source():
    k = "https://flaky.example/data"
    for n in range(20):
        health.record(k, "ok" if n % 10 in (0, 4, 7) else ("empty" if n % 2 else "error"))
    sc = health.score(k)
    assert 20 <= sc.percent <= 40 and sc.label == "likely broken"


def test_ranges_and_display():
    assert health.describe(95)[0] == "reliable"
    assert health.describe(70)[0] == "mostly fine"
    assert health.describe(40)[0] == "unstable"
    assert health.describe(10)[0] == "likely broken"
    assert health.describe(0)[0] == "broken"
    assert health.shown(None) == "—"


def test_a_damaged_file_is_ignored(isolated_dirs):
    health.file().write_text("{not json", encoding="utf-8")
    assert health.score("x") is None
    health.record("x", "ok")
    assert health.score("x").percent == 100


@pytest.mark.parametrize(
    ("exc", "outcome"),
    [
        (SourceError("404 Not Found for https://x", status=404), "gone"),
        (SourceError("410 Gone for https://x", status=410), "gone"),
        (SourceError("503 Service Unavailable", status=503), "error"),
        (SourceError("403 Forbidden", status=403), None),
        (SourceError("x is rate-limiting requests (429).", status=429), None),
        (Blocked("https://x.org", 403, "bot check", 1), None),
        (SourceError("Request failed: timed out"), "error"),
        (SourceError("https://x didn't answer with JSON"), "corrupt"),
        (SourceError("Missing value for year: use -p year=…"), None),
        (SourceError("500 Internal Server Error for https://x"), "error"),  # no status kept
    ],
)
def test_failures_are_classified(exc, outcome):
    assert health.outcome_of_error(exc) == outcome


def test_files_are_judged_by_the_quick_check(tmp_path):
    good = tmp_path / "a.csv"
    good.write_text("a,b\n1,2\n", encoding="utf-8")
    empty = tmp_path / "e.csv"
    empty.write_bytes(b"")
    blank = tmp_path / "w.csv"
    blank.write_text("   \n\n", encoding="utf-8")
    junk = tmp_path / "j.csv"
    junk.write_bytes(bytes(range(256)) * 50)
    assert health.outcome_of_files([good]) == "ok"
    assert health.outcome_of_files([]) == "empty"
    assert health.outcome_of_files([empty]) == "empty"
    assert health.outcome_of_files([good, blank]) == "empty"
    assert health.outcome_of_files([good, junk]) == "corrupt"


def test_keys_follow_the_target_not_the_code():
    a = _item()
    b = Item(Source(code="PA0009", id="other", name="O", routes={"r": a.route}), a.route)
    assert health.key(a) == health.key(b) == "https://example.org/data.csv"
    k = Item(Source(code="U2", id="k", name="K", type="kaggle"), Route(name="r", dataset="Ana/Set"))
    assert health.key(k) == "kaggle:ana/set"


def test_what_can_be_pinged():
    assert health.pingable(_item()) == "https://example.org/data.csv"
    assert health.pingable(_item("https://x.org/{year}.csv", params={"year": "2020..2022"})) == (
        "https://x.org/2020.csv"
    )
    assert health.pingable(_item("https://x.org/{year}.csv")) is None  # needs the user's value
    assert health.pingable(_item("magnet:?xt=1", kind="torrent")) is None


def test_ping_records_at_half_weight(monkeypatch):
    answers = {"https://a.org/x": "ok", "https://b.org/x": "gone", "https://c.org/x": None}
    monkeypatch.setattr(health, "ping_url", lambda url, timeout=8.0: answers[url])
    items = [_item(u) for u in answers] + [_item("https://x.org/{y}")]
    out = health.ping(items)
    assert out["https://b.org/x"] == "gone" and out["https://x.org/{y}"] is None
    assert health.score("https://a.org/x").outcomes[0][2] == "ping"
    assert health.score("https://c.org/x") is None  # a refusal records nothing


def test_ping_url_against_recorded_answers(monkeypatch):
    calls = []

    def handler(req):
        calls.append(req.method)
        if req.url.host == "gone.org":
            return httpx.Response(404)
        if req.url.host == "nohead.org" and req.method == "HEAD":
            return httpx.Response(405)
        if req.url.host == "down.org":
            return httpx.Response(503)
        return httpx.Response(200 if req.method == "HEAD" else 206)

    real = httpx.Client

    def client(**kw):
        return real(transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(httpx, "Client", client)
    fresh = health  # head_or_get is the real request (conftest stubs only ping_url)
    assert fresh.head_or_get("https://ok.org/") == "ok"
    assert fresh.head_or_get("https://gone.org/") == "gone"
    assert fresh.head_or_get("https://down.org/") == "error"
    calls.clear()
    assert fresh.head_or_get("https://nohead.org/") == "ok" and calls == ["HEAD", "GET"]


# ---- wired into runs --------------------------------------------------------------


def test_get_records_outcomes(monkeypatch, tmp_path):
    from injester.cli import retrieve
    from injester.sources import dispatch

    item = _item("https://example.org/api", kind="api")
    monkeypatch.setattr(dispatch, "fetch_rows", lambda *a, **k: [{"a": 1}])
    retrieve._run_one(item, {}, tmp_path, "csv", 1, None)
    assert health.score(health.key(item)).outcomes[-1][1] == "ok"

    def gone(*a, **k):
        raise SourceError("404 Not Found for https://example.org/api", status=404)

    monkeypatch.setattr(dispatch, "fetch_rows", gone)
    with pytest.raises(retrieve.RetrieveError):
        retrieve._run_one(item, {}, tmp_path / "2", "csv", 1, None)
    assert health.score(health.key(item)).outcomes[-1][1] == "gone"
    monkeypatch.setattr(dispatch, "fetch_rows", lambda *a, **k: [])
    with pytest.raises(retrieve.RetrieveError, match="no rows"):
        retrieve._run_one(item, {}, tmp_path / "3", "csv", 1, None)
    assert health.score(health.key(item)).outcomes[-1][1] == "empty"


def test_file_runs_record_corrupt_downloads(monkeypatch, tmp_path):
    from injester.cli import retrieve
    from injester.sources import dispatch

    item = _item()

    def junk(item, values, dest, confirm, notes, level=None):
        dest.mkdir(parents=True, exist_ok=True)
        f = dest / "data.csv"
        f.write_bytes(bytes(range(256)) * 50)
        return [f]

    monkeypatch.setattr(dispatch, "fetch_files", junk)
    retrieve._run_one(item, {}, tmp_path, "csv", 1, None)
    assert health.score(health.key(item)).outcomes[-1][1] == "corrupt"


def test_search_and_health_show_scores(capsys):
    from injester.catalog import loader
    from injester.cli import retrieve
    from injester.search.lexical import search

    items = loader.items(loader.load())
    k = health.key(items[0])
    for _ in range(3):
        health.record(k, "ok")
    from rich.console import Console

    c = Console(record=True, width=200)
    c.print(retrieve._page_table(search(items[0].route.label, items), 0, 10))
    text = c.export_text()
    assert "100%" in text and "health" in text
    retrieve.run_health()
    out = capsys.readouterr().out
    assert items[0].ref in out and "likely broken" in out  # the legend


def test_health_ping_one_source(monkeypatch, capsys):
    from injester.catalog import loader
    from injester.cli import retrieve

    src = loader.load()[0]
    monkeypatch.setattr(health, "ping_url", lambda url, timeout=8.0: "gone")
    retrieve.run_health(src.code, ping=True)
    out = capsys.readouterr().out
    assert src.code in out
    with pytest.raises(retrieve.RetrieveError, match="Name the source"):
        retrieve.run_health("", ping=True)
