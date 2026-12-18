"""injester setup browser / torrent: optional add-ons.

browser: Scrapling's fetchers plus the browsers they drive.

Playwright's Chromium draws JavaScript pages (levels 1-3); Patchright's patched
Chromium powers StealthyFetcher (levels 4-5).
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from rich.console import Console
from rich.markup import escape

from injester.catalog.user_sources import tomllib

BROWSER_REQ = "scrapling[fetchers]>=0.5"
TORRENT_REQ = "qbittorrent-api>=2024.1"
# Packages each add-on (re)installs; an older add-on they replace is listed too.
REPLACES = {
    BROWSER_REQ: {"scrapling", "playwright"},
    TORRENT_REQ: {"qbittorrent-api"},
}
console = Console()


def _receipt() -> dict | None:
    """uv's record of how this tool was installed, if inJester runs as a uv tool."""
    file = Path(sys.prefix) / "uv-receipt.toml"
    if not file.is_file():
        return None
    try:
        with file.open("rb") as f:
            return tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return None


def _req_text(r: dict) -> str:
    """A receipt entry back to a requirement: name[extras]specifier (or name @ url)."""
    extras = f"[{','.join(r['extras'])}]" if r.get("extras") else ""
    if r.get("url"):
        return f"{r['name']}{extras} @ {r['url']}"
    return f"{r['name']}{extras}{r.get('specifier') or ''}"


def install_command(req: str = BROWSER_REQ) -> list[str]:
    """The command that adds an add-on to the environment inJester runs in,
    keeping the other add-ons already installed."""
    uv = shutil.which("uv")
    receipt = _receipt()
    if uv and receipt:
        reqs = receipt.get("tool", {}).get("requirements", [])
        me = next((r for r in reqs if r.get("name") == "injester"), {})
        # Reinstall the tool with the add-on recorded, so `uv tool upgrade` keeps it.
        if me.get("editable"):
            target = ["--editable", me["editable"]]
        elif me.get("directory"):
            target = [me["directory"]]
        else:
            target = ["injester" + (me.get("specifier") or "")]
        drop = REPLACES.get(req, set()) | {"injester"}
        keep = [_req_text(r) for r in reqs if r.get("name") and r["name"] not in drop]
        withs = [w for text in keep for w in ("--with", text)]
        return [uv, "tool", "install", *target, *withs, "--with", req, "--reinstall"]
    if uv:
        return [uv, "pip", "install", "--python", sys.executable, req]
    return [sys.executable, "-m", "pip", "install", req]


def run(dry_run: bool = False) -> int:
    """injester setup browser."""
    steps = [
        ("Installing Scrapling's fetchers (Playwright, Patchright, curl_cffi)", install_command()),
        (
            "Downloading Chromium for JavaScript pages (about 130 MB, once)",
            [sys.executable, "-m", "playwright", "install", "chromium"],
        ),
        (
            "Downloading the stealth Chromium for levels 4-5 (about 130 MB, once)",
            [sys.executable, "-m", "patchright", "install", "chromium"],
        ),
    ]
    for title, cmd in steps:
        console.print(f"[bold]{title}[/]\n[dim]$ {escape(' '.join(cmd))}[/]")
        if dry_run:
            continue
        code = subprocess.call(cmd)
        if code != 0:
            console.print(f"[red]That step failed (exit {code}).[/] Nothing else was changed.")
            return code
    if not dry_run:
        console.print("[green]Browsers are ready.[/] JavaScript pages and fetch levels 4-5 work.")
    return 0


def run_torrent(dry_run: bool = False, answer=None) -> int:
    """injester setup torrent: the notice, the user's yes, the package, the check."""
    import injester.torrent as torrent
    from injester.torrent import clients, config

    console.print(f"[bold]Torrent add-on[/]\n\n{escape(torrent.NOTICE)}\n")
    ask = answer or (lambda: console.input("Type [bold]yes[/] to accept and install: "))
    if ask().strip().lower() != "yes":
        console.print("Not installed. Nothing was changed.")
        return 1
    cmd = install_command(TORRENT_REQ)
    console.print(
        f"[bold]Installing qbittorrent-api (talks to qBittorrent's Web UI)[/]\n"
        f"[dim]$ {escape(' '.join(cmd))}[/]"
    )
    if not dry_run:
        code = subprocess.call(cmd)
        if code != 0:
            console.print(f"[red]That step failed (exit {code}).[/] Nothing else was changed.")
            return code
        config.accept()
    for name, how in clients.report():
        console.print(f"  {name}: {escape(how)}")
    if not dry_run:
        console.print(
            "[green]Torrents are on.[/] Send one with [bold]/get magnet:?…[/] "
            "or save it with [bold]/add magnet:?… --to SCI/nasa/kepler[/]; "
            "[bold]/torrents[/] shows progress."
        )
    return 0


def run_openbb(dry_run: bool = False, answer=None) -> int:
    """injester setup openbb: the notice, the user's yes, OpenBB in its own environment."""
    import injester.openbb_addon as openbb

    console.print(f"[bold]OpenBB add-on[/]\n\n{escape(openbb.NOTICE)}\n")
    ask = answer or (lambda: console.input("Type [bold]yes[/] to accept and install: "))
    if ask().strip().lower() != "yes":
        console.print("Not installed. Nothing was changed.")
        return 1
    if not openbb.python_ok():
        console.print(f"[red]{escape(openbb.NO_PYTHON)}[/]")
        return 1
    for title, cmd in openbb.install_steps():
        console.print(f"[bold]{title}[/]\n[dim]$ {escape(' '.join(cmd))}[/]")
        if dry_run:
            continue
        code = subprocess.call(cmd)
        if code != 0:
            hint = f" {openbb.NO_PYTHON}" if "venv" in cmd else ""
            console.print(f"[red]That step failed (exit {code}).[/]{escape(hint)}")
            return code
    if dry_run:
        return 0
    openbb.accept()
    console.print("[bold]Checking OpenBB (the first start builds its index, once)…[/]")
    try:
        found = openbb.commands()
    except Exception as exc:  # noqa: BLE001 - any failure: report it, keep the install
        console.print(f"[yellow]OpenBB is installed but didn't answer: {escape(str(exc))}[/]")
        return 1
    providers = sorted({p for ps in found.values() for p in ps})
    console.print(
        f"[green]OpenBB is on:[/] {len(found):,} commands from {len(providers)} providers. "
        "[bold]/openbb <words>[/] finds a command; "
        "[bold]/openbb fred.economy.fred_series symbol=GDP[/] runs one."
    )
    return 0
