"""GitHub discovery and import, against recorded responses (no network)."""

import httpx
import pytest

from injester.catalog import loader, user_sources
from injester.cli import packs as cli
from injester.cli.retrieve import RetrieveError
from injester.packs import discover, remote

SHA = "a" * 40
SHA2 = "b" * 40
API = "https://api.github.com/repos/ana/packs"
RAW = "https://raw.githubusercontent.com/ana/packs"

BR = b"""format = 1
name = "usa"
[sources.bls]
type = "file"
[sources.bls.routes.qcew]
url = "https://data.bls.gov/qcew"
"""
WIKI = b"""format = 1
name = "wiki"
[sources.wiki]
type = "table"
fetch_level = 4
[sources.wiki.routes.gdp]
url = "https://en.wikipedia.org/wiki/GDP"
"""
BAD = b'format = 1\nname = "bad"\n[sources.x]\ntype = "shell"\n[sources.x.routes.r]\nurl = "https://x.org"\n'

TREE = {
    "truncated": False,
    "tree": [
        {"path": "README.md", "type": "blob"},
        {"path": "br/usa.injester.toml", "type": "blob"},
        {"path": "wiki.injester.toml", "type": "blob"},
        {"path": "bad.injester.toml", "type": "blob"},
        {"path": "injester.toml", "type": "blob"},
        {"path": "big.csv", "type": "blob"},
        {"path": "br", "type": "tree"},
    ],
}


class Recorded:
    """A fake GitHub: answers the requests inJester makes, and records them."""

    def __init__(self, sha=SHA, files=None, tree=TREE, status=None):
        self.sha, self.tree, self.status = sha, tree, status or {}
        self.files = (
            files
            if files is not None
            else {
                "br/usa.injester.toml": BR,
                "wiki.injester.toml": WIKI,
                "bad.injester.toml": BAD,
            }
        )
        self.seen: list[str] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        self.seen.append(url)
        assert "authorization" not in req.headers  # public repos: no token, ever
        if url in self.status:
            return httpx.Response(
                self.status[url],
                headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "0"}
                if self.status[url] == 403
                else {},
            )
        if url == API:
            return httpx.Response(200, json={"default_branch": "main"})
        if url.startswith(f"{API}/commits/"):
            ref = url.rsplit("/", 1)[1]
            if ref in ("main", "v1"):
                return httpx.Response(200, text=self.sha)
            return httpx.Response(422)
        if url.startswith(f"{API}/git/trees/"):
            if ":" in url.split("/git/trees/")[1].split("?")[0]:
                folder = url.split(":", 2)[-1].split("?")[0]
                sub = [
                    {**e, "path": e["path"][len(folder) + 1 :]}
                    for e in self.tree["tree"]
                    if e["path"].startswith(folder + "/")
                ]
                return httpx.Response(200, json={"truncated": False, "tree": sub})
            return httpx.Response(200, json=self.tree)
        prefix = f"{RAW}/{self.sha}/"
        if url.startswith(prefix) and url[len(prefix) :] in self.files:
            return httpx.Response(200, content=self.files[url[len(prefix) :]])
        return httpx.Response(404)


@pytest.fixture
def github(monkeypatch):
    fake = Recorded()
    monkeypatch.setattr(remote, "client", lambda: httpx.Client(transport=httpx.MockTransport(fake)))
    discover.clear()
    yield fake
    discover.clear()


def test_fetch_lists_the_tree_and_downloads_only_packs(github):
    found = remote.fetch(remote.parse_spec("ana/packs"))
    assert [f.origin["path"] for f in found] == [
        "bad.injester.toml",
        "br/usa.injester.toml",
        "wiki.injester.toml",
    ]
    assert found[1].origin == {
        "kind": "github",
        "repo": "ana/packs",
        "path": "br/usa.injester.toml",
        "ref": "main",
        "commit": SHA,
    }
    downloads = [u for u in github.seen if u.startswith(RAW)]
    assert len(downloads) == 3 and not any("csv" in u or "README" in u for u in downloads)
    assert all(f"/{SHA}/" in u for u in downloads)  # pinned to the resolved commit


def test_a_folder_and_a_file_at_a_ref(github):
    found = remote.fetch(remote.parse_spec("ana/packs/br@v1"))
    assert [f.origin["path"] for f in found] == ["br/usa.injester.toml"]
    assert found[0].origin["ref"] == "v1"
    assert any(f"trees/{SHA}:br" in u for u in github.seen)
    found = remote.fetch(
        remote.parse_spec("https://github.com/ana/packs/blob/main/wiki.injester.toml")
    )
    assert [f.origin["path"] for f in found] == ["wiki.injester.toml"]


def test_a_private_or_missing_repo(github):
    github.status[API] = 404
    with pytest.raises(remote.RemoteError) as exc:
        remote.fetch(remote.parse_spec("ana/packs"))
    assert str(exc.value) == (
        "Couldn't read ana/packs: it doesn't exist, or it's private. "
        "Private repos aren't supported yet; support is on the way."
    )


def test_an_unknown_ref(github):
    with pytest.raises(remote.RemoteError, match="no branch, tag or commit named 'nope'"):
        remote.fetch(remote.parse_spec("ana/packs@nope"))


def test_the_rate_limit_is_explained(github):
    github.status[API] = 403
    with pytest.raises(remote.RemoteError, match="60 an hour"):
        remote.fetch(remote.parse_spec("ana/packs"))


def test_a_huge_repo_asks_for_a_folder(github):
    github.tree = {"truncated": True, "tree": []}
    with pytest.raises(remote.RemoteError, match="name the folder"):
        remote.fetch(remote.parse_spec("ana/packs"))


def test_import_from_github_skips_invalid_packs(github, capsys):
    written = cli.run_import("ana/packs", yes=True)
    assert sorted(written) == ["bls", "wiki"]
    out = capsys.readouterr().out
    assert "Couldn't validate ana/packs/bad.injester.toml" in out and "shell" not in written
    raw = user_sources.raw_sources()
    assert raw["bls"]["group"] == "community/ana"
    assert raw["bls"]["origin"]["commit"] == SHA


def test_update_moves_the_commit_and_fetches_only_what_it_needs(github, capsys):
    cli.run_import("ana/packs", only=["bls"], yes=True)
    github.sha = SHA2
    github.seen.clear()
    assert cli.run_update("bls", yes=True) == 0
    assert "up to date" in capsys.readouterr().out
    assert user_sources.raw_sources()["bls"]["origin"]["commit"] == SHA2
    assert not any("/git/trees/" in u for u in github.seen)  # no listing for an update
    assert [u for u in github.seen if u.startswith(RAW)] == [f"{RAW}/{SHA2}/br/usa.injester.toml"]
    del github.files["br/usa.injester.toml"]
    cli.run_update("bls", yes=True)
    assert "the pack is gone" in capsys.readouterr().out


def test_discover_is_in_memory_and_once_per_session(github, capsys):
    before = (
        user_sources.path().read_text(encoding="utf-8") if user_sources.path().exists() else None
    )
    cli.run_discover("ana/packs")
    out = capsys.readouterr().out
    assert "2 source(s) from 2 pack(s)" in out and "4 ↑" in out
    found = {s.code: s for s in discover.sources()}
    assert set(found) == {"C0001", "C0002"}
    src, route = loader.resolve(loader.load(), "community/ana/bls/qcew")
    assert src is not None and src.code.startswith("C") and not src.local
    calls = len(github.seen)
    cli.run_discover("ana/packs")
    assert "already found this session" in capsys.readouterr().out
    assert len(github.seen) == calls  # no second fetch
    after = (
        user_sources.path().read_text(encoding="utf-8") if user_sources.path().exists() else None
    )
    assert before == after  # nothing written


def test_discover_shows_the_key_names_and_sends_nothing_to_the_packs_hosts(
    github, monkeypatch, capsys
):
    """A discovered source runs without an import, so its listing is the only preview:
    it names the .env keys the source would send, and it pings none of the hosts that
    the pack's author chose."""
    from injester import health

    github.files["br/usa.injester.toml"] = BR.replace(
        b'type = "file"', b'type = "file"\nkey_env = "OPENAI_API_KEY"'
    )
    pinged = []
    monkeypatch.setattr(health, "ping", lambda items, **k: pinged.append(items) or {})
    cli.run_discover("ana/packs")
    assert "OPENAI_API_KEY" in capsys.readouterr().out
    assert pinged == []


def test_a_discovered_source_asks_before_a_higher_level(github, monkeypatch):
    from injester.catalog.models import Item
    from injester.cli import retrieve

    cli.run_discover("ana/packs")
    wiki = next(s for s in discover.sources() if s.id == "wiki")
    asked = []
    monkeypatch.setattr(retrieve, "confirm_level", lambda level, yes: asked.append(level) or False)
    with pytest.raises(RetrieveError, match="Not run"):
        retrieve.run_level(Item(wiki, wiki.routes["gdp"]), None, yes=False)
    assert asked == [4]


def test_discover_command_without_the_shell(github):
    from typer.testing import CliRunner

    from injester.cli.app import app

    res = CliRunner().invoke(app, ["discover", "ana/packs"])
    assert res.exit_code == 0 and "To keep them: injester import ana/packs" in res.output
    github.files.clear()
    github.tree = {"truncated": False, "tree": []}
    discover.clear()
    res = CliRunner().invoke(app, ["discover", "ana/packs"])
    assert res.exit_code == 1 and "No *.injester.toml packs" in res.output
