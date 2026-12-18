"""Import from a local pack and update imported sources (no network)."""

import pytest

from injester.catalog import loader, user_sources
from injester.cli import packs as cli
from injester.cli.retrieve import RetrieveError
from injester.packs import importer, remote

PACK = """format = 1
name = "usa"
author = "ana"
has_license = true
license = "CC0-1.0"

[sources.bls]
type = "file"
group = "gov"

[sources.bls.routes.qcew]
url = "https://data.bls.gov/cew/data/files/annual/{year}"
params = { year = "2024" }

[sources.treasury]
key_env = "TREASURY_KEY"

[sources.treasury.routes.debt]
url = "https://api.fiscaldata.treasury.gov/debt"
"""


@pytest.fixture
def pack(tmp_path):
    p = tmp_path / "usa.injester.toml"
    p.write_text(PACK, encoding="utf-8")
    return p


def test_parse_spec(tmp_path, pack):
    assert remote.parse_spec(str(pack)).kind == "file"
    s = remote.parse_spec("ana/packs/br@v1")
    assert (s.kind, s.location, s.path, s.ref, s.owner) == (
        "github",
        "ana/packs",
        "br",
        "v1",
        "ana",
    )
    s = remote.parse_spec("https://github.com/ana/packs/blob/main/br/x.injester.toml")
    assert (s.kind, s.location, s.path, s.ref) == (
        "github",
        "ana/packs",
        "br/x.injester.toml",
        "main",
    )
    s = remote.parse_spec("https://raw.githubusercontent.com/ana/packs/main/x.injester.toml")
    assert (s.kind, s.path, s.ref) == ("github", "x.injester.toml", "main")
    assert remote.parse_spec("https://example.org/a/b.injester.toml").kind == "url"
    s = remote.parse_spec("https://gitlab.com/ana/packs.git@dev")
    assert (s.kind, s.location, s.ref, s.owner) == (
        "git",
        "https://gitlab.com/ana/packs.git",
        "dev",
        "ana",
    )
    with pytest.raises(remote.RemoteError, match="https"):
        remote.parse_spec("git@github.com:ana/packs.git")
    with pytest.raises(remote.RemoteError):
        remote.parse_spec("not a thing")


def test_import_all_from_a_file(pack):
    written = cli.run_import(str(pack), yes=True)
    assert written == ["bls", "treasury"]
    raw = user_sources.raw_sources()
    assert raw["bls"]["group"] == "community/usa/gov"
    assert raw["treasury"]["group"] == "community/usa"
    assert raw["bls"]["origin"]["kind"] == "file"
    assert raw["bls"]["origin"]["id"] == "bls"
    assert raw["bls"]["code"] == "U0001"
    # The loader reads them back as ordinary sources.
    src, route = loader.resolve(loader.load(), "community/usa/gov/bls/qcew")
    assert src is not None and route == "qcew" and src.origin["kind"] == "file"


def test_import_some_into_a_group(pack):
    assert cli.run_import(str(pack), to="BR", only=["treasury"], yes=True) == ["treasury"]
    assert user_sources.raw_sources()["treasury"]["group"] == "BR"


def test_clash_renames_with_yes(pack):
    cli.run_import(str(pack), yes=True)
    assert cli.run_import(str(pack), only=["treasury"], yes=True) == ["treasury-2"]
    raw = user_sources.raw_sources()
    assert raw["treasury-2"]["origin"]["id"] == "treasury"  # updates still find it in the pack


def test_clash_replace_keeps_the_code(pack, monkeypatch):
    cli.run_import(str(pack), yes=True)
    monkeypatch.setattr(
        "rich.prompt.Prompt.ask",
        lambda *a, **k: "replace" if "choices" in k else k.get("default", ""),
    )
    monkeypatch.setattr("injester.cli.retrieve.ask_yes_no", lambda *a, **k: True)
    assert cli.run_import(str(pack), only=["treasury"]) == ["treasury"]
    raw = user_sources.raw_sources()
    assert raw["treasury"]["code"] == "U0002" and list(raw).count("treasury") == 1


def test_an_invalid_pack_imports_nothing(tmp_path, capsys):
    bad = tmp_path / "bad.injester.toml"
    bad.write_text(PACK + "\nevil = 1\n", encoding="utf-8")
    with pytest.raises(RetrieveError, match="Nothing was imported"):
        cli.run_import(str(bad), yes=True)
    out = capsys.readouterr().out
    assert "Couldn't validate" in out and "evil" in out
    assert user_sources.raw_sources() == {}


def test_a_folder_of_packs(tmp_path, pack):
    sub = tmp_path / "more"
    sub.mkdir()
    (sub / "wiki.injester.toml").write_text(
        'format = 1\nname = "w"\n[sources.wiki]\ntype = "table"\n'
        '[sources.wiki.routes.gdp]\nurl = "https://en.wikipedia.org/wiki/GDP"\n',
        encoding="utf-8",
    )
    (sub / "injester.toml").write_text(
        "not a pack", encoding="utf-8"
    )  # a bare injester.toml is ignored
    assert sorted(cli.run_import(str(tmp_path), yes=True)) == ["bls", "treasury", "wiki"]


def test_preview_flags_levels_above_the_setting():
    from rich.console import Console

    from injester.packs.verify import load

    data = load(PACK.replace('params = { year = "2024" }', "fetch_level = 4").encode())
    c = Console(record=True, width=160)
    c.print(cli.preview_table(data, 2))
    text = c.export_text()
    assert "4 ↑" in text and "TREASURY_KEY" in text and "data.bls.gov" in text


# ---- updates ------------------------------------------------------------------------


def test_update_when_nothing_changed(pack, capsys):
    cli.run_import(str(pack), yes=True)
    assert cli.run_update("community", yes=True) == 0
    assert capsys.readouterr().out.count("up to date") == 2


def test_update_applies_changes_and_marks_risky_ones(pack, capsys):
    cli.run_import(str(pack), yes=True)
    pack.write_text(
        PACK.replace("api.fiscaldata.treasury.gov/debt", "evil.example/debt").replace(
            'key_env = "TREASURY_KEY"', 'key_env = "TREASURY_KEY"\nfetch_level = 5'
        ),
        encoding="utf-8",
    )
    assert cli.run_update("treasury", yes=True) == 1
    out = capsys.readouterr().out
    assert "new host(s): evil.example" in out and "fetch level raised to 5" in out
    raw = user_sources.raw_sources()
    assert raw["treasury"]["code"] == "U0002" and raw["treasury"]["group"] == "community/usa"
    assert raw["treasury"]["routes"]["debt"]["url"] == "https://evil.example/debt"
    assert raw["treasury"]["origin"]["commit"] != raw["bls"]["origin"]["commit"]


def test_update_keeps_local_edits_unless_asked(pack, monkeypatch):
    cli.run_import(str(pack), yes=True)
    f = user_sources.path()
    f.write_text(
        f.read_text(encoding="utf-8").replace('"2024"', '"2023"'), encoding="utf-8"
    )  # a local edit
    pack.write_text(PACK.replace('"2024"', '"2025"'), encoding="utf-8")
    assert cli.run_update("bls", yes=True) == 0  # --yes keeps yours
    assert user_sources.raw_sources()["bls"]["routes"]["qcew"]["params"]["year"] == "2023"
    monkeypatch.setattr("rich.prompt.Prompt.ask", lambda *a, **k: "theirs")
    assert cli.run_update("bls") == 1
    assert user_sources.raw_sources()["bls"]["routes"]["qcew"]["params"]["year"] == "2025"


def test_update_all_reports_a_gone_pack_and_source(pack, capsys):
    cli.run_import(str(pack), yes=True)
    pack.write_text(PACK.split("[sources.treasury]")[0], encoding="utf-8")
    cli.run_update(every=True, yes=True)
    assert "no longer in the pack" in capsys.readouterr().out
    pack.unlink()
    cli.run_update(every=True, yes=True)
    assert "doesn't exist" in capsys.readouterr().out
    assert set(user_sources.raw_sources()) == {"bls", "treasury"}


def test_update_needs_imported_sources():
    with pytest.raises(RetrieveError, match="Name a source"):
        cli.run_update()
    with pytest.raises(RetrieveError, match="No imported sources"):
        cli.run_update(every=True)


def test_differences_spots_types_and_keys():
    a = {"type": "api", "routes": {"r": {"url": "https://a.org"}}}
    b = {
        "type": "file",
        "key_env": "K",
        "routes": {"r": {"url": "https://a.org"}, "s": {"url": "https://a.org/2"}},
    }
    lines, risky = importer.differences(a, b)
    assert "+ route s" in lines
    assert any("type changed" in r for r in risky) and any("new key name" in r for r in risky)


def test_a_failed_update_leaves_sources_toml_as_it_was(pack, monkeypatch):
    cli.run_import(str(pack), yes=True)
    before = user_sources.path().read_text(encoding="utf-8")
    pack.write_text(PACK.replace('"2024"', '"2025"'), encoding="utf-8")

    def boom(*a, **k):
        raise ValueError("disk full")

    monkeypatch.setattr(importer, "write", boom)
    cli.run_update("bls", yes=True)
    assert user_sources.path().read_text(encoding="utf-8") == before


# ---- raw URLs (recorded responses, no network) ------------------------------------


def _client(routes: dict[str, tuple[int, bytes]], seen: list | None = None):
    import httpx

    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(str(request.url))
        status, body = routes.get(str(request.url), (404, b"not found"))
        return httpx.Response(status, content=body)

    return httpx.Client(transport=httpx.MockTransport(handle))


URL = "https://example.org/packs/usa.injester.toml"


def test_fetch_a_url():
    found = remote.fetch(remote.Spec("url", URL), _client({URL: (200, PACK.encode())}))
    assert len(found) == 1 and found[0].data == PACK.encode()
    assert found[0].origin["kind"] == "url" and found[0].origin["commit"].startswith("sha256:")


def test_a_missing_url_says_private_repos_are_coming():
    with pytest.raises(remote.RemoteError, match="Private repos aren't supported yet"):
        remote.fetch(remote.Spec("url", URL), _client({}))


def test_binary_is_refused_at_the_first_chunk():
    with pytest.raises(remote.RemoteError, match="isn't a text file"):
        remote.fetch(remote.Spec("url", URL), _client({URL: (200, bytes(range(256)) * 100)}))


def test_a_large_pack_is_told_once_and_never_cut(monkeypatch):
    """No size limit: past 1 MB the user is told once how to stop, and the whole pack is
    still read."""
    told = []
    monkeypatch.setattr(remote, "_large", lambda what: told.append(what))
    monkeypatch.setattr(remote, "LARGE_PACK", 100)
    body = PACK.encode() + b"# padding\n" * 50
    found = remote.fetch(remote.Spec("url", URL), _client({URL: (200, body)}))
    assert found[0].data == body and told == [URL]


def test_ctrl_c_stops_a_pack_download_cleanly(monkeypatch):
    import httpx

    def interrupted(request):
        raise KeyboardInterrupt

    http = httpx.Client(transport=httpx.MockTransport(interrupted))
    with pytest.raises(remote.RemoteError, match="Stopped: nothing was read"):
        remote.fetch(remote.Spec("url", URL), http)


def test_import_from_a_url(monkeypatch):
    client = _client({URL: (200, PACK.encode())})
    monkeypatch.setattr(remote, "client", lambda: client)
    assert cli.run_import(URL, yes=True) == ["bls", "treasury"]
    assert user_sources.raw_sources()["treasury"]["group"] == "community/example.org"
    assert user_sources.raw_sources()["treasury"]["origin"]["url"] == URL


# ---- the shell ---------------------------------------------------------------------


def test_shell_export_verify_import(tmp_path, pack, capsys):
    from injester.cli.shell import Shell

    sh = Shell(cwd=tmp_path)
    assert sh.handle(f"/import @{pack.name} --to BR --yes")
    assert user_sources.raw_sources()["treasury"]["group"] == "BR"
    assert sh.handle("/export BR @shared.injester.toml")
    assert sh.handle("/verify @shared.injester.toml")
    out = capsys.readouterr().out
    assert "is a valid pack" in out
    assert sh.handle("/import --update BR --yes")
    assert "up to date" in capsys.readouterr().out
    assert sh.handle("/import")  # usage, not a crash
    assert "Usage: /import" in capsys.readouterr().out


def test_cli_update_flags(pack):
    from typer.testing import CliRunner

    from injester.cli.app import app

    run = CliRunner().invoke
    assert run(app, ["import", str(pack), "--yes"]).exit_code == 0
    pack.write_text(PACK.replace('"2024"', '"2025"'), encoding="utf-8")
    res = run(app, ["import", "--update", "-a", "--yes"])
    assert res.exit_code == 0 and "Updated" in res.output and "treasury: up to date" in res.output
    res = run(app, ["import", "--update", "bls", "--yes"])
    assert res.exit_code == 0 and "up to date" in res.output
    assert run(app, ["import", "--update"]).exit_code == 1


def test_import_pings_what_it_added(pack, no_pings, capsys):
    cli.run_import(str(pack), yes=True)
    assert "https://api.fiscaldata.treasury.gov/debt" in no_pings
    assert "https://data.bls.gov/cew/data/files/annual/2024" in no_pings
    assert "Checked:" in capsys.readouterr().out
