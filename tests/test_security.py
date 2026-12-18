import httpx
import pytest

from injester import secrets
from injester.catalog.models import Item, Route, Source, safe_part
from injester.cli.retrieve import RetrieveError
from injester.export import outdir
from injester.sources import api
from injester.sources.common import SourceError


def test_query_key_never_shows_in_errors(monkeypatch):
    monkeypatch.setenv("MYAPI_KEY", "s3cr3t/k+y")
    src = Source(
        code="U1", id="s", name="S", auth={"type": "query", "name": "k"}, key_env="MYAPI_KEY"
    )
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    with pytest.raises(SourceError) as info:
        api.fetch(src, Route(name="r", url="https://x.test/data"), client=client)
    text = str(info.value)
    assert "s3cr3t" not in text and "s3cr3t%2Fk%2By" not in text and "***" in text
    assert "s3cr3t" not in str(RetrieveError(f"wrapped: {text} s3cr3t/k+y"))


def test_redact_leaves_other_text_alone():
    assert secrets.redact("nothing to hide") == "nothing to hide"


@pytest.mark.parametrize(
    "name", ["../../evil", "/etc/cron.d/x", "..", ".hidden", "a/../../b", "c:\\x"]
)
def test_names_from_sources_stay_inside_out(tmp_path, name):
    item = Item(
        Source(code="U0001", id=name, name="x", local=True), Route(name=name, url="https://x")
    )
    path = outdir.target_file(tmp_path, item, "csv", label=name)
    assert tmp_path in path.resolve().parents
    assert path.parent.parent == tmp_path
    assert not safe_part(name).startswith(".")


def test_key_header_doesnt_follow_a_redirect_to_another_host(monkeypatch):
    from injester import net

    monkeypatch.setenv("MYAPI_KEY", "k3y-value")
    assert secrets.get("MYAPI_KEY") == "k3y-value"
    seen = {}

    def handler(request):
        seen[request.url.host] = request.headers.get("x-api-key")
        if request.url.host == "api.test":
            return httpx.Response(302, headers={"location": "https://cdn.other/file"})
        return httpx.Response(200, json=[])

    f = net.Fetcher(2)
    f._client = httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
        event_hooks={"request": [f._keep_keys_home]},
    )
    f.get("https://api.test/data", headers={"X-Api-Key": "k3y-value"})
    assert seen == {"api.test": "k3y-value", "cdn.other": None}


def test_curl_redirects_drop_key_headers(monkeypatch):
    from injester import net

    monkeypatch.setenv("MYAPI_KEY", "k3y-value")
    secrets.get("MYAPI_KEY")
    sent = []

    class R:
        def __init__(self, url, status, location=None):
            self.url, self.status_code = url, status
            self.headers = {"location": location} if location else {}

        def close(self): ...

    class Session:
        def get(self, url, params=None, headers=None, allow_redirects=True, **kw):
            sent.append((url, dict(headers or {}), allow_redirects))
            if "api.test" in url:
                return R(url, 302, "https://cdn.other/f")
            return R(url, 200)

    f = net.Fetcher(3)
    f._curl = Session()
    r = f._curl_get("https://api.test/d", None, {"X-Api-Key": "k3y-value"}, None)
    assert r.status_code == 200
    assert sent[0][1] == {"X-Api-Key": "k3y-value"} and sent[0][2] is False
    assert sent[1][0] == "https://cdn.other/f" and sent[1][1] == {}
