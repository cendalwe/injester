"""/kaggle, against recorded Kaggle responses (no network)."""

import io
import zipfile

import httpx
import pytest

from injester import health
from injester.catalog import user_sources
from injester.cli import dedicated
from injester.cli.retrieve import RetrieveError
from injester.net import Fetcher
from injester.sources import kaggle

API = "https://www.kaggle.com/api/v1"
SEARCH = [
    {
        "ref": "unsdsn/world-happiness",
        "title": "World Happiness Report",
        "totalBytes": 37000,
        "downloadCount": 415101,
        "lastUpdated": "2019-11-27T00:00:00Z",
        "licenseName": "CC0",
    },
    {
        "ref": "ana/happy",
        "title": "Happy",
        "totalBytes": 10,
        "downloadCount": 3,
        "lastUpdated": "2025-01-01T00:00:00Z",
        "licenseName": "",
    },
    {"ref": "no-slash", "title": "skipped"},
]


def _zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("2019.csv", "country,score\nFinland,7.8\n")
        z.writestr("2018.csv", "country,score\nFinland,7.6\n")
    return buf.getvalue()


class Kaggle:
    def __init__(self):
        self.seen = []

    def __call__(self, req):
        url = str(req.url)
        self.seen.append(url)
        if url.startswith(f"{API}/datasets/list?"):
            page = req.url.params.get("page")
            return httpx.Response(200, json=SEARCH if page == "1" else [])
        if url == f"{API}/datasets/list/unsdsn/world-happiness":
            files = [{"name": "2019.csv", "totalBytes": 30}, {"name": "2018.csv", "totalBytes": 30}]
            return httpx.Response(200, json={"datasetFiles": files})
        if url == f"{API}/datasets/download/unsdsn/world-happiness":
            return httpx.Response(200, content=_zip(), headers={"content-type": "application/zip"})
        return httpx.Response(404)


@pytest.fixture
def fake(monkeypatch):
    k = Kaggle()

    def make(level=None, **kw):
        return Fetcher(
            2, client=httpx.Client(transport=httpx.MockTransport(k), follow_redirects=True)
        )

    monkeypatch.setattr("injester.net.Fetcher", make)
    monkeypatch.setattr(kaggle, "as_fetcher", lambda client, level=None: client or make())
    return k


def test_dataset_or_words():
    assert kaggle.looks_like_dataset("unsdsn/world-happiness")
    assert kaggle.looks_like_dataset("https://www.kaggle.com/datasets/unsdsn/world-happiness")
    assert not kaggle.looks_like_dataset("world happiness")
    assert not kaggle.looks_like_dataset("gdp")


def test_search_without_an_account(fake):
    results = kaggle.search(
        "happiness", Fetcher(2, client=httpx.Client(transport=httpx.MockTransport(fake)))
    )
    assert [r["ref"] for r in results] == ["unsdsn/world-happiness", "ana/happy"]
    assert results[0]["updated"] == "2019-11-27"


def test_search_lists_and_picks(fake, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("rich.prompt.Prompt.ask", lambda *a, **k: "1")
    path = dedicated.run_kaggle("world happiness", out=tmp_path)
    assert sorted(f.name for f in path.rglob("*.csv")) == ["2018.csv", "2019.csv"]
    out = capsys.readouterr().out
    assert "World Happiness Report" in out and "415,101" in out
    assert health.score("kaggle:unsdsn/world-happiness").percent == 100


def test_next_page_and_nothing_found(fake, monkeypatch):
    monkeypatch.setattr("rich.prompt.Prompt.ask", lambda *a, **k: "n")
    with pytest.raises(RetrieveError, match="no datasets for 'happiness' on this page"):
        dedicated.run_kaggle("happiness")
    assert any("page=2" in u for u in fake.seen)


def test_yes_only_lists(fake, capsys):
    assert dedicated.run_kaggle("happiness", yes=True) is None
    assert "/kaggle <owner/slug>" in capsys.readouterr().out


def test_download_by_ref_and_save(fake, tmp_path):
    dedicated.run_kaggle(
        "unsdsn/world-happiness", file="2019.csv", out=tmp_path, yes=True, save="kg/happy/y2019"
    )
    raw = user_sources.raw_sources()["happy"]
    assert raw["type"] == "kaggle" and raw["routes"]["y2019"] == {
        "dataset": "unsdsn/world-happiness",
        "file": "2019.csv",
    }
    files = [f.name for f in tmp_path.rglob("*.csv")]
    assert files == ["2019.csv"]


def test_a_missing_dataset_scores_as_gone(fake, tmp_path):
    with pytest.raises(RetrieveError, match="not found"):
        dedicated.run_kaggle("ana/gone", out=tmp_path, yes=True)
    assert health.score("kaggle:ana/gone").outcomes[-1][1] == "gone"
