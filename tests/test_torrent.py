import sys
import types

import pytest

import injester.torrent as torrent
from injester.catalog import user_sources
from injester.catalog.models import Item, Route, Source
from injester.cli import retrieve, setup
from injester.cli.retrieve import RetrieveError
from injester.sources import dispatch
from injester.sources.common import SourceError, fill_url
from injester.torrent import clients, config, ledger, magnet

H = "3c59e02f750569249a71ec1444b1d974e4d97899"
KEPLER = (
    f"magnet:?xt=urn:btih:{H}&dn=kepler-ffi_footprints"
    "&tr=https%3A%2F%2Facademictorrents.com%2Fannounce.php"
)


# ---- links -------------------------------------------------------------------


def test_parse_magnet_hex_and_base32():
    link = magnet.parse(KEPLER)
    assert (link.kind, link.info_hash, link.name) == ("magnet", H, "kepler-ffi_footprints")
    assert link.trackers == ["https://academictorrents.com/announce.php"]
    b32 = "magnet:?xt=urn:btih:HRM6AL3QKVUSSSTRBRCKTW5UZ5HU5GEX"
    assert len(magnet.parse(b32).info_hash) == 40


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("--profile=/tmp/x", "start with '-'"),  # would be read as a client option
        (f"magnet:?xt=urn:btih:{H} --webui-port=1", "spaces"),
        (f"magnet:?xt=urn:btih:{H}\n--x", "spaces"),
        ("magnet:?dn=no-hash", "no BitTorrent hash"),
        ("magnet:?xt=urn:btih:abc", "40 hex"),
        ("https://example.org/page.html", "must point to a .torrent"),
        ("/nowhere/file.torrent", "doesn't exist"),
        ("file:///etc/passwd", "Use a magnet"),
    ],
)
def test_bad_links_are_refused(text, error):
    with pytest.raises(magnet.LinkError, match=error):
        magnet.parse(text)


def test_torrent_file_and_url(tmp_path):
    f = tmp_path / "data.torrent"
    f.write_bytes(b"d4:infod4:name1:xee")
    assert magnet.parse(str(f)).kind == "file"
    assert magnet.parse("https://academictorrents.com/download/x.torrent").kind == "url"
    assert magnet.looks_like(KEPLER) and not magnet.looks_like("https://x.org/a.csv")


# ---- the gate ------------------------------------------------------------------


def test_off_until_setup(tmp_path):
    with pytest.raises(SourceError, match="injester setup torrent"):
        torrent.send(KEPLER, tmp_path / "x")
    with pytest.raises(RetrieveError, match="injester setup torrent"):
        retrieve.run_get(KEPLER, None, tmp_path, "csv")


def test_a_hand_edited_or_old_acceptance_doesnt_count():
    from injester import settings

    settings.set_option("addons", "torrent", "true")
    assert not config.accepted()
    settings.set_option("addons", "torrent", '"accepted 2020-01-01 (notice 0)"')
    assert not config.accepted()


def test_setup_needs_yes(monkeypatch):
    monkeypatch.setattr(setup.subprocess, "call", lambda cmd: pytest.fail("must not install"))
    assert setup.run_torrent(answer=lambda: "y") == 1
    assert setup.run_torrent(answer=lambda: "sure") == 1
    assert not config.accepted()


def test_setup_installs_and_accepts(monkeypatch):
    calls = []
    monkeypatch.setattr(setup.subprocess, "call", lambda cmd: calls.append(cmd) or 0)
    monkeypatch.setattr(clients, "report", lambda: [("qBittorrent", "not found")])
    assert setup.run_torrent(answer=lambda: " YES ") == 0
    assert setup.TORRENT_REQ in calls[0] and config.accepted()


def test_magnets_cant_sneak_into_web_sources():
    with pytest.raises(SourceError, match='type = "torrent"'):
        fill_url("{link}", {"link": KEPLER})
    with pytest.raises(SourceError, match="isn't a web link"):
        fill_url("file:///{p}", {"p": "etc/passwd"})
    assert fill_url("https://x.org/{y}", {"y": "2024"})[0] == "https://x.org/2024"


def test_remote_web_ui_is_refused():
    assert clients.is_local("http://127.0.0.1:8080") and clients.is_local("http://[::1]:8080")
    assert clients.is_local("http://localhost:8080")
    for url in (
        "http://192.168.0.9:8080",
        "https://seedbox.example.com",
        "http://localhost.evil.io",
        "http://localhost@evil.io:8080",
    ):
        assert not clients.is_local(url)
        with pytest.raises(clients.ClientError, match="isn't on this machine"):
            clients.QbitApi(url)


# ---- clients -------------------------------------------------------------------


@pytest.fixture
def fake_qbit(monkeypatch):
    """A fake qbittorrentapi module; .up controls whether the Web UI answers."""
    mod = types.ModuleType("qbittorrentapi")
    mod.up, mod.added = True, []

    class APIError(Exception): ...

    class LoginFailed(APIError): ...

    class APIConnectionError(APIError): ...

    class Conflict409Error(APIError): ...

    class Client:
        def __init__(self, host, username=None, password=None, **kw):
            self.host = host

        def auth_log_in(self):
            if not mod.up:
                raise APIConnectionError("down")

        def torrents_create_category(self, name):
            raise Conflict409Error()

        def torrents_add(self, **kw):
            mod.added.append(kw)
            return "Ok."

        def torrents_info(self, torrent_hashes):
            return [
                {
                    "hash": h.upper(),
                    "name": "kepler",
                    "progress": 0.5,
                    "total_size": 2 << 30,
                    "dlspeed": 1 << 20,
                    "eta": 3700,
                    "state": "downloading",
                    "save_path": "/o",
                }
                for h in torrent_hashes
            ]

    for c in (APIError, LoginFailed, APIConnectionError, Conflict409Error, Client):
        setattr(mod, c.__name__, c)
    monkeypatch.setitem(sys.modules, "qbittorrentapi", mod)
    config.accept()
    return mod


def no_programs(monkeypatch, **found):
    monkeypatch.setattr(clients.shutil, "which", lambda n: found.get(n))
    monkeypatch.setattr(clients, "QBIT_PATHS", {})


def test_auto_prefers_the_web_ui(fake_qbit, monkeypatch, tmp_path):
    no_programs(monkeypatch)
    link, sent = torrent.send(KEPLER, tmp_path / "kepler", source="SCI/nasa/kepler")
    assert sent.client == "qBittorrent" and sent.tracked
    assert fake_qbit.added == [
        {"save_path": str(tmp_path / "kepler"), "category": "injester", "urls": KEPLER}
    ]
    [entry] = ledger.entries()
    assert entry["hash"] == H and entry["source"] == "SCI/nasa/kepler"


def test_auto_falls_back_to_running_ktorrent_then_the_qbit_command(
    fake_qbit, monkeypatch, tmp_path
):
    fake_qbit.up = False
    ran = []
    monkeypatch.setattr(clients, "_detached", lambda cmd: ran.append(cmd))
    no_programs(monkeypatch, qbittorrent="/usr/bin/qbittorrent")
    _, sent = torrent.send(KEPLER, tmp_path / "k")
    assert sent.client == "qBittorrent" and not sent.tracked
    assert ran == [
        [
            "/usr/bin/qbittorrent",
            f"--save-path={tmp_path / 'k'}",
            "--category=injester",
            "--skip-dialog=true",
            KEPLER,
        ]
    ]


class FakeKT:
    """KTorrent over DBus: settings, a torrent list, and when a link shows up."""

    def __init__(self, appear_after=1, fail_load=False):
        self.settings = {"useSaveDir": "false", "saveDir": "/home/u/mine", "lastSaveDir": ""}
        self.torrents, self.paths = [], {}
        self.appear_after, self.fail_load, self.polls = appear_after, fail_load, 0
        self.pending = None

    def __call__(self, q, obj, method, *args):
        if obj == "/settings":
            if method.startswith("set"):
                key = method[3].lower() + method[4:]
                self.settings[key] = args[0]
                return ""
            return self.settings.get(method, "false")
        if obj == "/core":
            if method == "dataDir":
                return "/home/u/"
            if method == "loadSilently":
                if self.fail_load:
                    return None
                where = (
                    self.settings["saveDir"] if self.settings["useSaveDir"] == "true" else "/home/u"
                )
                self.pending = (H, where)  # KTorrent reads the setting when the details arrive
                return ""
            if method == "torrents":
                self.polls += 1
                if self.pending and self.polls > self.appear_after:
                    h, where = self.pending
                    self.torrents.append(h)
                    self.paths[h] = where + "/ffi_footprints/"
                    self.pending = None
                return "\n".join(self.torrents)
        if obj.startswith("/torrent/"):
            return {"pathOnDisk": self.paths.get(obj[9:], ""), "name": "ffi_footprints"}.get(
                method, "0"
            )
        return ""


@pytest.fixture
def kt(fake_qbit, monkeypatch):
    fake_qbit.up = False  # so auto picks the running KTorrent
    no_programs(monkeypatch, **{"qdbus-qt6": "/usr/bin/qdbus-qt6"})
    monkeypatch.setattr(clients.KTorrent, "POLL", 0)
    fake = FakeKT()
    monkeypatch.setattr(clients, "_qdbus", fake)
    return fake


def test_ktorrent_saves_into_out_and_gets_its_settings_back(kt, tmp_path):
    _, sent = torrent.send(KEPLER, tmp_path / "k")
    assert sent.client == "KTorrent" and sent.folder == str(tmp_path / "k") and not sent.note
    assert kt.paths[H].startswith(str(tmp_path / "k"))
    assert kt.settings == {"useSaveDir": "false", "saveDir": "/home/u/mine", "lastSaveDir": ""}
    [s] = clients.KTorrent("/usr/bin/qdbus-qt6", None).status([H])
    assert s.folder == str(tmp_path / "k" / "ffi_footprints")


def test_ktorrent_slow_details_still_restores(kt, tmp_path, monkeypatch):
    monkeypatch.setattr(clients.KTorrent, "WAIT", 0)
    _, sent = torrent.send(KEPLER, tmp_path / "k")
    assert "still fetching" in sent.note
    assert kt.settings["useSaveDir"] == "false" and kt.settings["saveDir"] == "/home/u/mine"


def test_ktorrent_refusing_still_restores(kt, tmp_path):
    kt.fail_load = True
    with pytest.raises(SourceError, match="didn't take"):
        torrent.send(KEPLER, tmp_path / "k")
    assert kt.settings["useSaveDir"] == "false" and kt.settings["saveDir"] == "/home/u/mine"


def test_ktorrent_already_has_it(kt, tmp_path):
    kt.torrents, kt.paths[H] = [H], "/home/u/ffi_footprints/"
    with pytest.raises(SourceError, match="already in KTorrent .*/home/u/ffi_footprints"):
        torrent.send(KEPLER, tmp_path / "k")


def test_no_client_found(fake_qbit, monkeypatch, tmp_path):
    fake_qbit.up = False
    no_programs(monkeypatch)
    with pytest.raises(SourceError, match="No torrent client found"):
        torrent.send(KEPLER, tmp_path / "x")


# ---- where users meet it -------------------------------------------------------


def test_get_magnet_sends_to_out_torrents(fake_qbit, monkeypatch, tmp_path, capsys):
    no_programs(monkeypatch)
    retrieve.run_get(KEPLER, None, tmp_path, "csv")
    assert fake_qbit.added[0]["save_path"] == str(tmp_path / "torrents" / "kepler-ffi_footprints")
    out = capsys.readouterr().out
    assert "Sent to qBittorrent" in out and "your own IP" in out


def test_torrent_source_with_a_range_sends_one_per_value(fake_qbit, monkeypatch, tmp_path):
    no_programs(monkeypatch)
    item = Item(
        Source(code="U0003", id="nasa", name="NASA", type="torrent", local=True),
        Route(name="kepler", url="magnet:?xt=urn:btih:{h}"),
    )
    hashes = [H, "a" * 40]
    retrieve.download(item, tmp_path, "csv", {"h": f"[{','.join(hashes)}]"})
    assert [a["urls"] for a in fake_qbit.added] == [f"magnet:?xt=urn:btih:{h}" for h in hashes]
    assert all("U0003-nasa" in a["save_path"] for a in fake_qbit.added)


def test_torrent_source_is_gated_even_from_the_catalog(tmp_path):
    item = Item(
        Source(code="U0003", id="nasa", name="NASA", type="torrent", local=True),
        Route(name="kepler", url=KEPLER),
    )
    with pytest.raises(SourceError, match="injester setup torrent"):
        dispatch.fetch_files(item, {}, tmp_path / "x", None, [])


def test_add_magnet_saves_without_probing(fake_qbit, monkeypatch):
    from injester.cli import add

    monkeypatch.setattr(add, "probe", lambda *a, **k: pytest.fail("no HTTP probe for torrents"))
    code = add.run_add(KEPLER, place="SCI/nasa/kepler_ffi")
    src = next(s for s in user_sources.load().sources if s.code == code)
    assert src.type == "torrent" and src.path == "SCI/nasa"
    assert src.routes["kepler_ffi"].url == KEPLER


def test_add_magnet_is_gated():
    from injester.cli import add

    with pytest.raises(RetrieveError, match="injester setup torrent"):
        add.run_add(KEPLER, place="SCI/nasa/kepler_ffi")


def test_torrents_table(fake_qbit, monkeypatch, tmp_path):
    no_programs(monkeypatch)
    assert "Nothing sent" in retrieve.torrents_table()
    torrent.send(KEPLER, tmp_path / "k")
    retrieve.console.print(retrieve.torrents_table())
    table = retrieve.torrents_table()
    cells = [c for col in table.columns for c in col._cells]
    assert "50%" in cells and "2.0 GB" in cells and any("1h01m" in c for c in cells)


def test_magnet_name_cant_climb_out(fake_qbit, monkeypatch, tmp_path):
    no_programs(monkeypatch)
    retrieve.run_get(f"magnet:?xt=urn:btih:{H}&dn=..", None, tmp_path, "csv")
    assert fake_qbit.added[0]["save_path"] == str(tmp_path / "torrents" / "torrent")
