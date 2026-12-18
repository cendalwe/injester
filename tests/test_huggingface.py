"""/huggingface, against recorded Hub responses (no network)."""

import httpx
import pytest

from injester import health, secrets
from injester.catalog import user_sources
from injester.catalog.models import Item
from injester.cli import dedicated, shell
from injester.cli.retrieve import RetrieveError
from injester.net import Fetcher
from injester.packs.verify import verify
from injester.sources import huggingface

_real_item = dedicated._hf_item

HUB = "https://huggingface.co"
API = f"{HUB}/api"
SHA = "5f" * 20
NEXT = f"{API}/datasets?search=iris&cursor=abc"


def _result(ref, downloads, **extra):
    return {
        "id": ref,
        "downloads": downloads,
        "likes": 3,
        "lastModified": "2022-06-20T14:17:01.000Z",
        "description": "\n\tIris Species\n  The classic   flowers",
        "tags": ["license:cc0-1.0", "size_categories:n<1K", "format:csv"],
        **extra,
    }


PAGE1 = [_result("scikit-learn/iris", 22670), _result("ana/iris", 5, gated="auto"), {"id": "x"}]
PAGE2 = [_result("bob/iris2", 1)]
SIBLINGS = [
    {"rfilename": ".gitattributes", "size": 10},
    {"rfilename": "Iris.csv", "size": 30},
    {"rfilename": "data/train.csv", "size": 20},
    {"rfilename": "../../escape.csv", "size": 5},
]


class Hub:
    def __init__(self):
        self.seen: list[httpx.Request] = []

    def __call__(self, req):
        url = str(req.url)
        self.seen.append(req)
        if url.startswith(f"{API}/datasets?") and "cursor" not in url:
            return httpx.Response(200, json=PAGE1, headers={"link": f'<{NEXT}>; rel="next"'})
        if url == NEXT:
            return httpx.Response(200, json=PAGE2)
        if url == f"{API}/datasets/scikit-learn/iris?blobs=true":
            return httpx.Response(200, json={"sha": SHA, "siblings": SIBLINGS})
        prefix = f"{HUB}/datasets/scikit-learn/iris/resolve/{SHA}/"
        if url.startswith(prefix):
            name = url[len(prefix) :]
            return httpx.Response(200, content=f"a,b\n{name},1\n".encode())
        return httpx.Response(404)


@pytest.fixture
def fake(monkeypatch):
    hub = Hub()

    def make(level=None, **kw):
        return Fetcher(
            2, client=httpx.Client(transport=httpx.MockTransport(hub), follow_redirects=True)
        )

    monkeypatch.setattr("injester.net.Fetcher", make)
    monkeypatch.setattr(huggingface, "as_fetcher", lambda client, level=None: client or make())
    return hub


def test_dataset_or_words():
    assert huggingface.looks_like_dataset("scikit-learn/iris")
    assert huggingface.looks_like_dataset("https://huggingface.co/datasets/scikit-learn/iris")
    assert not huggingface.looks_like_dataset("iris")
    assert not huggingface.looks_like_dataset("iris flowers")
    assert huggingface.handle("https://huggingface.co/datasets/a/b/tree/main/data") == "a/b"
    for bad in ("iris", "a/..", "./b"):
        with pytest.raises(huggingface.SourceError, match="owner/name"):
            huggingface.handle(bad)


def test_search_most_downloaded_first_with_its_next_page(fake):
    client = Fetcher(2, client=httpx.Client(transport=httpx.MockTransport(fake)))
    results, nxt = huggingface.search("iris", client)
    assert [r["ref"] for r in results] == ["scikit-learn/iris", "ana/iris"]
    first = results[0]
    assert first["title"] == "Iris Species The classic flowers"
    assert (first["rows"], first["license"], first["updated"]) == ("n<1K", "cc0-1.0", "2022-06-20")
    assert results[1]["gated"] and nxt == NEXT
    params = fake.seen[0].url.params
    assert params["sort"] == "downloads" and params["direction"] == "-1"


def test_a_next_link_off_the_hub_is_ignored():
    assert huggingface._next_link('<https://evil.example/x>; rel="next"') is None
    assert huggingface._next_link("") is None


def test_search_lists_pages_and_picks(fake, tmp_path, monkeypatch, capsys):
    answers = iter(["n", "1"])
    monkeypatch.setattr("rich.prompt.Prompt.ask", lambda *a, **k: next(answers))
    picked: list[str] = []
    real = dedicated._hf_item
    monkeypatch.setattr(
        dedicated, "_hf_item", lambda ref, f, s: picked.append(ref) or real(ref, f, s)
    )
    with pytest.raises(RetrieveError, match="not found"):  # bob/iris2 isn't recorded
        dedicated.run_huggingface("iris", out=tmp_path)
    out = capsys.readouterr().out
    assert "22,670" in out and "gated" in out and picked == ["bob/iris2"]


def test_yes_only_lists(fake, capsys):
    assert dedicated.run_huggingface("iris", yes=True) is None
    assert "/huggingface <owner/name>" in capsys.readouterr().out


def test_download_keeps_folders_safe_and_pins_the_commit(fake, tmp_path):
    path = dedicated.run_huggingface("scikit-learn/iris", out=tmp_path, yes=True)
    names = sorted(p.relative_to(path).as_posix() for p in path.rglob("*") if p.is_file())
    assert names == ["Iris.csv", "data/train.csv"]  # ../../escape.csv: never requested
    assert not any("escape" in str(r.url) for r in fake.seen)
    got = [str(r.url) for r in fake.seen if "/resolve/" in str(r.url)]
    assert got and all(f"/resolve/{SHA}/" in u for u in got)
    assert not any(".gitattributes" in u for u in got)
    assert health.score("huggingface:scikit-learn/iris").percent == 100


def test_local_paths_are_safe_whatever_the_name(tmp_path):
    assert huggingface._local(tmp_path, "a/../b.csv") == tmp_path / "a" / "part" / "b.csv"
    assert not huggingface._plain("../x") and not huggingface._plain("/x")
    assert not huggingface._plain("a\\b") and huggingface._plain("data/train-0.parquet")


def test_download_one_file_and_save(fake, tmp_path):
    dedicated.run_huggingface(
        "scikit-learn/iris", file="train.csv", out=tmp_path, yes=True, save="ml/iris/train"
    )
    raw = user_sources.raw_sources()["iris"]
    assert raw["type"] == "huggingface"
    assert raw["routes"]["train"] == {"dataset": "scikit-learn/iris", "file": "train.csv"}
    assert [f.name for f in tmp_path.rglob("*.csv")] == ["train.csv"]


def test_a_missing_file_lists_the_files(fake, tmp_path):
    with pytest.raises(RetrieveError, match="Files: Iris.csv, data/train.csv"):
        dedicated.run_huggingface("scikit-learn/iris", file="nope.csv", out=tmp_path, yes=True)


def test_a_missing_or_gated_dataset_says_how_and_scores_as_gone(fake, tmp_path):
    with pytest.raises(RetrieveError, match="HF_TOKEN"):
        dedicated.run_huggingface("ana/gone", out=tmp_path, yes=True)
    assert health.score("huggingface:ana/gone").outcomes[-1][1] == "gone"


def test_the_token_goes_to_huggingface_only(fake, tmp_path, monkeypatch):
    monkeypatch.setattr(secrets, "get", lambda name: "hf_secret" if name == "HF_TOKEN" else None)
    secrets._handed_out.add("hf_secret")
    dedicated.run_huggingface("scikit-learn/iris", file="Iris.csv", out=tmp_path, yes=True)
    hub = [r for r in fake.seen if r.url.host == "huggingface.co"]
    assert hub and all(r.headers.get("authorization") == "Bearer hf_secret" for r in hub)


def test_packs_and_sources_toml_need_owner_and_name():
    pack = b'format = 1\nname = "p"\n[sources.s]\ntype = "huggingface"\n'
    assert verify(pack + b'[sources.s.routes.r]\ndataset = "scikit-learn/iris"\n') == []
    errors = verify(pack + b'[sources.s.routes.r]\ndataset = "iris"\n')
    assert any('needs dataset = "owner/name"' in e for e in errors)


def test_health_key_and_ping_url():
    item = _real_item("scikit-learn/iris", None, None)
    assert health.key(item) == "huggingface:scikit-learn/iris"
    assert health.pingable(item) == f"{API}/datasets/scikit-learn/iris"
    assert isinstance(item, Item) and item.kind == "huggingface"


def test_shell_command_and_aliases():
    assert shell.ALIASES["hf"] == "huggingface" == shell.ALIASES["hugging-face"]
    assert any(c.name == "huggingface" for c in shell.COMMANDS)


def test_a_dataset_id_cant_change_the_request(fake, tmp_path):
    with pytest.raises(RetrieveError):
        dedicated.run_huggingface("ana/x?blobs=false#", out=tmp_path, yes=True)
    asked = [r for r in fake.seen if "/api/datasets/ana/" in str(r.url)]
    assert asked and asked[0].url.raw_path.startswith(b"/api/datasets/ana/x%3Fblobs%3Dfalse%23")
