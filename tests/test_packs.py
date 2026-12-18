"""Source packs: the verifier and export."""

import pytest

from injester.catalog import user_sources
from injester.packs import export
from injester.packs.verify import license_status, load, looks_like_text, verify

GOOD = b"""
format = 1
name = "usa"
has_license = true
license = "CC0-1.0"

[sources.bls]
type = "file"
name = "Portal da Transparencia"
group = "gov"

[sources.bls.routes.qcew]
url = "https://data.bls.gov/cew/data/files/annual/{year}"
params = { year = "2021..2024" }

[sources.treasury]
type = "api"
key_env = "TREASURY_KEY"
auth = { type = "header", name = "X-Api-Key" }

[sources.treasury.routes.debt]
url = "https://api.fiscaldata.treasury.gov/debt"
fetch_level = 3
"""


def test_a_good_pack_verifies():
    assert verify(GOOD) == []
    pack = load(GOOD)
    assert list(pack["sources"]) == ["bls", "treasury"]
    assert license_status(pack) == "License: CC0-1.0"


def _pack(body: str, header: str = 'format = 1\nname = "x"\n') -> bytes:
    return (header + body).encode()


ROUTE = '\n[sources.s.routes.r]\nurl = "https://example.org/data"\n'


@pytest.mark.parametrize(
    ("data", "words"),
    [
        (b"format = 1\x00", "control character"),
        (b"\xff\xfe junk", "not UTF-8"),
        (b"format = 1\nname = [", "not valid TOML"),
        (_pack("[sources.s]" + ROUTE, header='name = "x"\n'), "format: missing"),
        (_pack("[sources.s]" + ROUTE, header="format = 9\n"), "version 9"),
        (_pack("evil = 1\n[sources.s]" + ROUTE), "evil: unknown key"),
        (_pack(""), "no sources"),
        (_pack('[sources.s]\ncode = "U0001"' + ROUTE), "codes are local"),
        (_pack("[sources.s]\nrunme = true" + ROUTE), "sources.s.runme: unknown key"),
        (_pack("[sources.s]\n"), "no routes"),
        (_pack("[sources.s]" + ROUTE + "shell = 1\n"), "routes.r.shell: unknown key"),
        (_pack("[sources.s]" + ROUTE + 'fetch_level = "3"\n'), "should be a whole number"),
        (_pack("[sources.s]" + ROUTE + "convert = 1\n"), "should be true or false"),
        (
            _pack('[sources."../etc"]' + ROUTE.replace("s.routes", '"../etc".routes')),
            "safe source id",
        ),
        (_pack('[sources.s]\ngroup = "a/../b"' + ROUTE), "safe group"),
        (
            _pack('[sources.s]\n\n[sources.s.routes.r]\nurl = "file:///etc/passwd"\n'),
            "not an http(s) link",
        ),
        (
            _pack('[sources.s]\n\n[sources.s.routes.r]\nurl = "magnet:?xt=urn:btih:x"\n'),
            "not an http(s) link",
        ),
        (_pack('[sources.s]\ntype = "shell"' + ROUTE), "type: should be one of"),
        (_pack("[sources.s]" + ROUTE + "fetch_level = 9\n"), "fetch_level: should be 1 to 5"),
        (_pack('[sources.s]\nkey_env = "my key"' + ROUTE), "isn't an environment variable name"),
        (_pack('[sources.s]\nauth = { type = "magic" }' + ROUTE), "auth.type"),
        (
            _pack("[sources.s]" + ROUTE + 'params = { api_key = "sk-live-123" }\n'),
            "looks like a key",
        ),
        (_pack('[sources.s]\n\n[sources.s.routes.r]\nurl = "https://x.org/{0!r}"\n'), "plain name"),
        (_pack('[sources.s]\n\n[sources.s.routes.r]\nurl = "https://x.org/{year"\n'), "broken"),
        (_pack("[sources.s]" + ROUTE + 'params = { year = "2026..2020" }\n'), "params.year"),
        (_pack("[sources.s]" + ROUTE + 'file = "../../x.csv"\n'), "not a path"),
        (
            _pack('[sources.s]\ntype = "kaggle"\n\n[sources.s.routes.r]\ndataset = "nope"\n'),
            "owner/slug",
        ),
        (_pack('[sources.s]\n\n[sources.s.routes.r]\ntitle = "no url"\n'), "needs a url"),
        (_pack("[sources.s]" + ROUTE + "each = [{ a = [1] }]\n"), "each[0]"),
        # Route-level copies of the source rules: a route can't slip past them.
        (_pack("[sources.s]" + ROUTE + 'type = "shell"\n'), "routes.r.type: should be one of"),
        (_pack("[sources.s]" + ROUTE + "fetch_level = 0\n"), "routes.r.fetch_level"),
        (_pack("[sources.s]" + ROUTE + 'key_env = "a b"\n'), "routes.r.key_env"),
        (_pack("[sources.s]" + ROUTE + 'auth = { type = "magic" }\n'), "routes.r.auth.type"),
        (_pack("[sources.s]" + ROUTE + 'auth = { type = "bearer", cmd = "x" }\n'), "unknown key"),
        (_pack("[sources.s]" + ROUTE + 'auth = { key_env = "lower" }\n'), "auth.key_env"),
        (_pack('[sources.s]\nauth = "basic"' + ROUTE), 'should be "none" or a table'),
        (_pack("[sources.s]" + ROUTE + 'transform = "eval"\n'), "transform: should be one of"),
        (_pack("[sources.s]" + ROUTE + 'file = "a\\\\b.csv"\n'), "not a path"),
        (
            _pack('[sources.s]\nbase_url = "https://x.org"\n\n[sources.s.routes.r]\npath = "x"\n'),
            "should start with /",
        ),
        (_pack('[sources.s]\nbase_url = "ftp://x.org"' + ROUTE), "base_url: not an http(s) link"),
        (
            _pack(
                '[sources.s]\ntype = "gsheets"\n\n[sources.s.routes.r]\nurl = "https://e.vil/x"\n'
            ),
            "not a Google Sheets link",
        ),
        (
            _pack(
                '[sources.s]\ntype = "openbb"\n\n[sources.s.routes.r]\ncommand = "__class__.x"\n'
            ),
            "needs an OpenBB command",
        ),
        (_pack("[sources.s]\nroutes = 1\n"), "no routes"),
        (_pack("sources = 1\n"), "sources: should be a table"),
        (_pack("[sources]\ns = 1\n"), "sources.s: should be a table"),
        (_pack("[sources.s.routes]\nr = 1\n"), "routes.r: should be a table"),
    ],
)
def test_every_rule_rejects_its_bad_example(data, words):
    errors = verify(data)
    assert errors, "should not verify"
    assert any(words in e for e in errors), errors


def test_torrents_may_use_magnets_and_placeholders_with_keys_are_fine():
    ok = _pack(
        '[sources.t]\ntype = "torrent"\n\n[sources.t.routes.r]\nurl = "magnet:?xt=urn:btih:{h}"\n'
        'params = { h = "abc", api_key = "{key}" }\n'
    )
    assert verify(ok) == []


def test_all_errors_are_listed_at_once():
    bad = _pack('[sources.s]\ntype = "shell"\nkey_env = "x y"' + ROUTE + "fetch_level = 9\n")
    assert len(verify(bad)) == 3


def test_license_statuses():
    assert "none is in the file" in license_status({"has_license": True})
    assert license_status({}).startswith("No license stated")
    assert "isn't set to true" in license_status({"license": "MIT"})


def test_garbage_is_spotted_in_the_first_chunk():
    assert looks_like_text('format = 1\nname = "olá'.encode()[:-1])  # cut mid-character
    assert not looks_like_text(bytes(range(256)))


# ---- export --------------------------------------------------------------------


SOURCES = """
[sources.bls]
code = "U0001"
type = "file"
group = "USA/gov"

[sources.bls.routes.qcew]
url = "https://data.bls.gov/cew/data/files/annual/{year}"
params = { year = "2024" }

[sources.treasury]
code = "U0002"
group = "USA"
key_env = "TREASURY_KEY"

[sources.treasury.routes.debt]
url = "https://api.fiscaldata.treasury.gov/debt"

[sources.wiki]
code = "U0003"
type = "table"

[sources.wiki.routes.gdp]
url = "https://en.wikipedia.org/wiki/GDP"
"""


@pytest.fixture
def mine(tmp_path):
    user_sources.ensure_file()
    user_sources.path().write_text(SOURCES, encoding="utf-8")
    return tmp_path


def test_export_a_group_is_clean_and_verifies(mine):
    path, n = export.export("USA", cwd=mine)
    assert path == mine / "usa.injester.toml" and n == 2  # file names are lowercase
    text = path.read_text(encoding="utf-8")
    assert "U0001" not in text and "code" not in text
    assert verify(text.encode()) == []
    pack = load(text.encode())
    assert pack["sources"]["bls"]["group"] == "gov"  # relative to USA
    assert "group" not in pack["sources"]["treasury"]
    assert pack["has_license"] is False and "wiki" not in pack["sources"]


def test_export_by_path_code_and_all(mine):
    path, n = export.export("USA/gov/bls", cwd=mine)
    assert n == 1 and "group" not in load(path.read_bytes())["sources"]["bls"]
    assert export.export("U0003", cwd=mine)[1] == 1
    path, n = export.export("all", cwd=mine)
    assert path.name == "my-sources.injester.toml" and n == 3
    assert load(path.read_bytes())["sources"]["bls"]["group"] == "USA/gov"


def test_export_refuses_to_overwrite_and_unknown_names(mine):
    export.export("USA", cwd=mine)
    with pytest.raises(export.ExportError, match="already exists"):
        export.export("USA", cwd=mine)
    assert export.export("USA", cwd=mine, force=True)[1] == 2
    with pytest.raises(export.ExportError, match="Your groups: USA, USA/gov"):
        export.export("nope", cwd=mine)


def test_export_never_writes_a_key_value(mine, monkeypatch):
    monkeypatch.setenv("TREASURY_KEY", "s3cr3t-value")
    text = (
        user_sources.path()
        .read_text(encoding="utf-8")
        .replace("treasury.gov/debt", "treasury.gov/debt?token=s3cr3t-value")
    )
    user_sources.path().write_text(text, encoding="utf-8")
    with pytest.raises(export.ExportError, match="holds a key value"):
        export.export("USA", cwd=mine)
    assert not (mine / "usa.injester.toml").exists()
    (mine / ".env").write_text("OTHER=another-secret\n", encoding="utf-8")
    user_sources.path().write_text(SOURCES.replace("GDP", "GDP?k=another-secret"), encoding="utf-8")
    monkeypatch.chdir(mine)
    with pytest.raises(export.ExportError, match="wiki"):
        export.export("all", cwd=mine)


def test_export_finds_a_key_inside_each_rows(mine, monkeypatch):
    """I26: a key value hidden in a list (each = [...] rows) is found too."""
    monkeypatch.setenv("TREASURY_KEY", "s3cr3t-value")
    text = (
        user_sources.path()
        .read_text(encoding="utf-8")
        .replace(
            'url = "https://api.fiscaldata.treasury.gov/debt"',
            'url = "https://api.fiscaldata.treasury.gov/debt"\n'
            'each = [{ series = "1" }, { series = "s3cr3t-value" }]',
        )
    )
    user_sources.path().write_text(text, encoding="utf-8")
    with pytest.raises(export.ExportError, match=r"each\[1\]"):
        export.export("USA", cwd=mine)
    assert not (mine / "usa.injester.toml").exists()


def test_export_finds_the_key_an_auth_table_names(mine, monkeypatch):
    """I26: the variable named by auth.key_env (not only key_env) counts as a key."""
    monkeypatch.setenv("WIKI_TOKEN", "wiki-token-value")
    text = SOURCES.replace(
        'type = "table"',
        'type = "table"\nauth = { type = "header", name = "X-T", key_env = "WIKI_TOKEN" }',
    ).replace("GDP", "GDP?t=wiki-token-value")
    user_sources.path().write_text(text, encoding="utf-8")
    with pytest.raises(export.ExportError, match="holds a key value"):
        export.export("U0003", cwd=mine)


def test_verify_command(mine):
    from typer.testing import CliRunner

    from injester.cli.app import app

    path, _ = export.export("USA", cwd=mine)
    res = CliRunner().invoke(app, ["verify", str(path)])
    assert res.exit_code == 0 and "valid pack" in res.output
    path.write_text(path.read_text(encoding="utf-8") + "\nevil = 1\n", encoding="utf-8")
    res = CliRunner().invoke(app, ["verify", str(path)])
    assert res.exit_code == 1 and "evil" in res.output


def test_the_published_schema_matches_the_verifier():
    import json
    from pathlib import Path

    from injester.packs.verify import schema

    published = Path(__file__).parent.parent / "docs" / "pack-schema.json"
    assert json.loads(published.read_text(encoding="utf-8")) == schema(), (
        "regenerate docs/pack-schema.json"
    )


def test_a_value_asked_on_every_run_is_a_valid_pack_value(mine):
    """params = { year = "?" } works in sources.toml, so packs (and exports) accept it too."""
    text = user_sources.path().read_text(encoding="utf-8")
    user_sources.path().write_text(text.replace('year = "2024"', 'year = "?"'), encoding="utf-8")
    path, n = export.export("USA", cwd=mine)
    assert n == 2
    exported = path.read_text(encoding="utf-8")
    assert 'year = "?"' in exported and verify(exported.encode()) == []
    bad = exported.replace('year = "?"', 'year = "2024..2020"')
    assert any("params.year" in e for e in verify(bad.encode()))
