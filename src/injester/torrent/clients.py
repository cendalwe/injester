"""The user's own torrent clients. inJester only hands them a link.

qBittorrent  Web UI API on this machine (save folder + progress), or its command line
KTorrent     its DBus interface (it picks the folder itself), or its command line

Links reach a client as a single argument (never through a shell), after
magnet.parse has checked them. The Web UI must be on this machine: inJester
doesn't send downloads to remote clients.
"""

from __future__ import annotations

import ipaddress
import platform
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from injester import secrets
from injester.torrent.magnet import Link

CATEGORY = "injester"  # so the client's own list shows what inJester sent
DEFAULT_URL = "http://localhost:8080"
USER_ENV, PASSWORD_ENV = "QBITTORRENT_USER", "QBITTORRENT_PASSWORD"
KT_SERVICE = "org.kde.ktorrent"
CHOICES = ("auto", "qbittorrent", "ktorrent")


class ClientError(Exception):
    """No usable client, or a client refused the link; the message says what to do."""


@dataclass
class Sent:
    client: str  # "qBittorrent", "KTorrent"
    folder: str  # where the files go ("" when the client decides)
    tracked: bool  # can /torrents show progress?
    note: str = ""


@dataclass
class Status:
    hash: str
    name: str = ""
    progress: float | None = None  # 0..1
    size: int | None = None
    speed: int | None = None  # bytes/s
    eta: int | None = None  # seconds
    state: str = ""
    folder: str = ""


def _detached(cmd: list[str]) -> None:
    """Start a GUI client (or hand the link to the running one) without waiting."""
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if platform.system() == "Windows":
        kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED | NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(cmd, **kwargs)  # noqa: S603 - a list, never a shell
    except OSError as exc:
        raise ClientError(f"Couldn't start {Path(cmd[0]).name}: {exc}") from exc


def is_local(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# ---- qBittorrent ---------------------------------------------------------------

QBIT_PATHS = {
    "Darwin": ["/Applications/qBittorrent.app/Contents/MacOS/qbittorrent"],
    "Windows": [
        r"C:\Program Files\qBittorrent\qbittorrent.exe",
        r"C:\Program Files (x86)\qBittorrent\qbittorrent.exe",
    ],
}


def qbit_executable() -> str | None:
    for name in ("qbittorrent", "qbittorrent-nox"):
        found = shutil.which(name)
        if found:
            return found
    return next((p for p in QBIT_PATHS.get(platform.system(), []) if Path(p).is_file()), None)


class QbitApi:
    name = "qBittorrent"

    def __init__(self, url: str = DEFAULT_URL):
        if not is_local(url):
            raise ClientError(
                f"[torrent] url = {url} isn't on this machine. inJester only hands links "
                "to a torrent client on your own computer (localhost)."
            )
        try:
            import qbittorrentapi
        except ImportError as exc:
            raise ClientError("The torrent add-on isn't installed: injester setup torrent") from exc
        self._api = qbittorrentapi
        self.client = qbittorrentapi.Client(
            host=url,
            username=secrets.get(USER_ENV) or None,
            password=secrets.get(PASSWORD_ENV) or None,
            REQUESTS_ARGS={"timeout": (3, 15)},
            VERIFY_WEBUI_CERTIFICATE=False,  # localhost only (checked above)
        )
        try:
            self.client.auth_log_in()
        except qbittorrentapi.LoginFailed as exc:
            raise ClientError(
                f"qBittorrent's Web UI refused the login. Put {USER_ENV} and {PASSWORD_ENV} "
                "in .env, or allow clients on localhost without a login in its Web UI settings."
            ) from exc
        except qbittorrentapi.APIConnectionError as exc:
            raise ClientError(f"qBittorrent's Web UI isn't answering at {url}") from exc

    def add(self, link: Link, folder: Path) -> Sent:
        try:
            self.client.torrents_create_category(name=CATEGORY)
        except self._api.Conflict409Error:
            pass  # it exists
        except self._api.APIError:
            pass  # older versions: torrents_add still works without it
        kwargs: dict[str, Any] = {"save_path": str(folder), "category": CATEGORY}
        if link.kind == "file":
            kwargs["torrent_files"] = link.text
        else:
            kwargs["urls"] = link.text
        try:
            answer = self.client.torrents_add(**kwargs)
        except self._api.APIError as exc:
            raise ClientError(f"qBittorrent refused the link: {exc}") from exc
        if isinstance(answer, str) and answer.strip().lower().startswith("fail"):
            raise ClientError("qBittorrent refused the link (is it already in its list?)")
        return Sent(self.name, str(folder), tracked=True)

    def status(self, hashes: list[str]) -> list[Status]:
        if not hashes:
            return []
        out = []
        for t in self.client.torrents_info(torrent_hashes=hashes):
            out.append(
                Status(
                    hash=str(t.get("hash", "")).lower(),
                    name=t.get("name", ""),
                    progress=t.get("progress"),
                    size=t.get("total_size") or t.get("size"),
                    speed=t.get("dlspeed"),
                    eta=t.get("eta"),
                    state=str(t.get("state", "")),
                    folder=t.get("save_path", ""),
                )
            )
        return out


class QbitCli:
    """qBittorrent's command line: hands the link to the running app (or starts it)."""

    name = "qBittorrent"

    def __init__(self, exe: str):
        self.exe = exe

    def add(self, link: Link, folder: Path) -> Sent:
        _detached(
            [
                self.exe,
                f"--save-path={folder}",
                f"--category={CATEGORY}",
                "--skip-dialog=true",
                link.text,
            ]
        )
        return Sent(
            self.name,
            str(folder),
            tracked=False,
            note="Progress shows in qBittorrent (turn on its Web UI to see it in /torrents).",
        )

    def status(self, hashes: list[str]) -> list[Status]:
        return []


# ---- KTorrent ------------------------------------------------------------------


def qdbus_executable() -> str | None:
    return next(
        (p for n in ("qdbus", "qdbus6", "qdbus-qt6", "qdbus-qt5") if (p := shutil.which(n))), None
    )


def _qdbus(qdbus: str, *args: str) -> str | None:
    try:
        done = subprocess.run(  # noqa: S603 - a list, never a shell
            [qdbus, KT_SERVICE, *args], capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def ktorrent_running(qdbus: str | None) -> bool:
    return bool(qdbus) and _qdbus(qdbus, "/core", "dataDir") is not None


class KTorrent:
    """KTorrent has no per-download folder over DBus, only its global "save to"
    setting. inJester switches that setting to the out folder just while KTorrent
    takes the link (until the torrent shows up in its list), then puts the user's
    values back exactly as they were, whatever happens."""

    name = "KTorrent"
    WAIT = 45.0  # seconds to wait for a magnet's details (KTorrent needs them first)
    POLL = 0.5

    def __init__(self, qdbus: str | None, exe: str | None):
        self.qdbus, self.exe = qdbus, exe

    def _q(self, *args: str) -> str | None:
        return _qdbus(self.qdbus, *args) if self.qdbus else None

    def _own_folder(self) -> str:
        if self._q("/settings", "useSaveDir") == "true":
            return self._q("/settings", "saveDir") or ""
        return self._q("/settings", "lastSaveDir") or self._q("/core", "dataDir") or ""

    def _listed(self) -> list[str]:
        return (self._q("/core", "torrents") or "").lower().split()

    def add(self, link: Link, folder: Path) -> Sent:
        if not ktorrent_running(self.qdbus):
            if not self.exe:
                raise ClientError("KTorrent isn't running and its program wasn't found.")
            _detached([self.exe, "--silent", link.text])
            where = self._own_folder()
            return Sent(
                self.name,
                where,
                tracked=False,
                note="KTorrent was starting, so it saves to its own folder"
                + (f" ({where})" if where else "")
                + ". With KTorrent already open, inJester sends it to your out folder.",
            )
        before = self._listed()
        if link.info_hash and link.info_hash in before:
            at = self._q(f"/torrent/{link.info_hash}", "pathOnDisk") or ""
            raise ClientError(f"That torrent is already in KTorrent ({at or 'its own folder'}).")
        new = self._load_into(link, folder, before)
        if not new:
            where = self._own_folder()
            return Sent(
                self.name,
                where,
                tracked=True,
                note="KTorrent is still fetching this torrent's details, so it'll save to its "
                f"own folder ({where or 'see Settings › Downloads'}), not {folder}.",
            )
        at = _path(self._q(f"/torrent/{new}", "pathOnDisk"))
        inside = bool(at) and (Path(at) == folder or folder in Path(at).parents)
        note = ""
        if not inside:
            note = f"KTorrent saved it to {at}, not {folder}."
        elif self._q("/settings", "useCompletedDir") == "true":
            done = self._q("/settings", "completedDir") or ""
            note = f"KTorrent moves finished downloads to {done} (Settings › Downloads)."
        return Sent(self.name, str(folder) if inside else at, tracked=True, note=note)

    def _load_into(self, link: Link, folder: Path, before: list[str]) -> str:
        """Load with KTorrent's save folder set to ours; the hash that appeared, or ""."""
        use = self._q("/settings", "useSaveDir")
        old = self._q("/settings", "saveDir")
        if use is None or old is None:
            raise ClientError("Couldn't read KTorrent's settings over DBus.")
        try:
            self._q("/settings", "setSaveDir", str(folder))
            self._q("/settings", "setUseSaveDir", "true")
            if self._q("/core", "loadSilently", link.text, "") is None:
                raise ClientError("KTorrent didn't take the link.")
            end = time.monotonic() + self.WAIT
            while time.monotonic() < end:
                fresh = [h for h in self._listed() if h not in before]
                if link.info_hash in fresh or (fresh and not link.info_hash):
                    return link.info_hash or fresh[0]
                time.sleep(self.POLL)
            return ""
        finally:  # always give the user their settings back
            self._q("/settings", "setSaveDir", old)
            self._q("/settings", "setUseSaveDir", use)

    def status(self, hashes: list[str]) -> list[Status]:
        if not ktorrent_running(self.qdbus):
            return []
        listed = self._listed()
        out = []
        for h in hashes:
            if h not in listed:
                continue
            path = f"/torrent/{h}"
            done = _num(self._q(path, "bytesDownloaded"))
            total = _num(self._q(path, "totalSize"))
            out.append(
                Status(
                    hash=h,
                    name=self._q(path, "name") or "",
                    progress=(done / total) if done is not None and total else None,
                    size=total,
                    speed=_num(self._q(path, "downloadSpeed")),
                    state="in KTorrent",
                    folder=_path(self._q(path, "pathOnDisk")),
                )
            )
        return out


def _path(text: str | None) -> str:
    """A path a client reported (KTorrent uses "/" and a trailing "/"), in this OS's form."""
    return str(Path(text)) if text and text.strip() else ""


def _num(text: str | None) -> int | None:
    try:
        return int(text) if text is not None else None
    except ValueError:
        return None


# ---- picking one ---------------------------------------------------------------


def detect(choice: str = "auto", url: str = DEFAULT_URL):
    """The client to use. auto: a running one first (qBittorrent's Web UI, then
    KTorrent), then an installed one (qBittorrent, then KTorrent)."""
    if choice not in CHOICES:
        raise ClientError(f"[torrent] client must be one of {', '.join(CHOICES)}")
    qdbus, kt_exe, qb_exe = qdbus_executable(), shutil.which("ktorrent"), qbit_executable()
    api_problem = None
    if choice in ("auto", "qbittorrent"):
        try:
            return QbitApi(url)
        except ClientError as exc:
            api_problem = exc
            if not is_local(url):
                raise
    if choice in ("auto", "ktorrent") and ktorrent_running(qdbus):
        return KTorrent(qdbus, kt_exe)
    if choice in ("auto", "qbittorrent") and qb_exe:
        return QbitCli(qb_exe)
    if choice in ("auto", "ktorrent") and kt_exe:
        return KTorrent(qdbus, kt_exe)
    wanted = {"auto": "qBittorrent or KTorrent", "qbittorrent": "qBittorrent"}.get(
        choice, "KTorrent"
    )
    raise ClientError(
        f"No torrent client found: install {wanted}."
        + (f" ({api_problem})" if api_problem and choice == "qbittorrent" else "")
    )


def report() -> list[tuple[str, str]]:
    """What setup and doctor show: each client and how inJester would reach it."""
    from injester.torrent import config

    url = config.url()
    rows = []
    try:
        QbitApi(url)
        rows.append(("qBittorrent", f"Web UI at {url}: ready (save folder + progress)"))
    except ClientError as exc:
        exe = qbit_executable()
        if exe:
            why = "" if "isn't installed" in str(exc) else f" ({exc})"
            rows.append(
                ("qBittorrent", f"command line ({exe}); turn on its Web UI for progress{why}")
            )
        else:
            rows.append(("qBittorrent", "not found"))
    qdbus, kt = qdbus_executable(), shutil.which("ktorrent")
    if ktorrent_running(qdbus):
        rows.append(("KTorrent", "running (DBus): saves into your out folder"))
    elif kt:
        rows.append(("KTorrent", f"installed ({kt}): saves into out when it's already open"))
    else:
        rows.append(("KTorrent", "not found"))
    return rows
