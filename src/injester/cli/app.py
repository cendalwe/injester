"""Command-line entry point."""

from __future__ import annotations

import platform
import sys

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from injester import paths
from injester._meta import DISPLAY_NAME, SERVER_URL, __version__
from injester.cli.retrieve import browse_cmd, check_cmd, get_cmd, health_cmd, search_cmd

app = typer.Typer(
    name="injester",
    help="Ingest anything: scrape, fetch and search online data into usable files.",
    no_args_is_help=False,
    add_completion=False,
    pretty_exceptions_show_locals=False,  # a crash must never print request headers/keys
)
console = Console()


def _version_callback(value: bool) -> None:
    if value:
        console.print(f"{DISPLAY_NAME} {__version__}")
        raise typer.Exit()


@app.callback(invoke_without_command=True)
def root(
    ctx: typer.Context,
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        callback=_version_callback,
        is_eager=True,
        help="Show the version and exit.",
    ),
) -> None:
    """Run without a command to open the interactive shell."""
    if ctx.invoked_subcommand is None:
        from injester.cli.shell import Shell

        shell = Shell()
        if sys.stdin.isatty() and sys.stdout.isatty():
            shell.run()
        else:
            console.print(shell.welcome())


setup_app = typer.Typer(help="Install optional add-ons.", no_args_is_help=True)
app.add_typer(setup_app, name="setup")


@setup_app.command("browser")
def setup_browser(
    dry_run: bool = typer.Option(False, "--dry-run", help="Show the commands without running"),
) -> None:
    """Install the browsers: JavaScript pages and fetch levels 4-5 (Scrapling + Chromium)."""
    from injester.cli.setup import run

    raise typer.Exit(run(dry_run))


@setup_app.command("torrent")
def setup_torrent(
    dry_run: bool = typer.Option(False, "--dry-run", help="Show the commands without running"),
) -> None:
    """Hand magnet links to your own qBittorrent / KTorrent (open data only)."""
    from injester.cli.setup import run_torrent

    raise typer.Exit(run_torrent(dry_run))


@setup_app.command("openbb")
def setup_openbb(
    dry_run: bool = typer.Option(False, "--dry-run", help="Show the commands without running"),
) -> None:
    """OpenBB's data providers, through OpenBB in its own environment (credits and licenses)."""
    from injester.cli.setup import run_openbb

    raise typer.Exit(run_openbb(dry_run))


@app.command()
def torrents(
    clear: bool = typer.Option(False, "--clear", help="Drop finished ones from this list"),
) -> None:
    """What inJester sent to your torrent client, with progress."""
    from injester.cli.retrieve import torrents_table

    console.print(torrents_table(clear))


@app.command()
def level(
    value: int = typer.Argument(None, min=1, max=5, help="New level, 1 (polite) to 5 (maximum)"),
) -> None:
    """Show or set the fetch level: how hard inJester tries to get pages."""
    from injester.cli.shell import Shell

    Shell().handle(f"/level {value}" if value else "/level")


@app.command()
def prefs(
    name: str = typer.Argument(None, help="sync or history"),
    value: str = typer.Argument(None, help="sync: keep|exact · history: on|off"),
) -> None:
    """Show or change settings (what a re-download keeps, change history)."""
    from injester.cli.shell import Shell

    Shell().handle(" ".join(x for x in ("/prefs", name, value) if x))


@app.command()
def doctor() -> None:
    """Show install details and the folders inJester uses."""
    table = Table(show_header=False, box=None)
    table.add_row("version", __version__)
    table.add_row("python", f"{platform.python_version()} ({sys.executable})")
    table.add_row("platform", f"{platform.system()} {platform.machine()}")
    table.add_row("server", SERVER_URL)
    table.add_row("config", str(paths.config_dir()))
    table.add_row("cache", str(paths.cache_dir()))
    table.add_row("state", str(paths.state_dir()))
    from injester import history

    if history.available():
        size = history.size_on_disk() if history.repo_dir().is_dir() else 0
        from injester.sources.files import human

        table.add_row("history", f"{history.repo_dir()} ({human(size)}, local git)")
    else:
        table.add_row("history", "off: git isn't installed (needed for change reports)")
    from injester import net, settings
    from injester.catalog import user_sources

    table.add_row("sources", str(user_sources.path()))
    lvl, problem = settings.level_and_problem()
    table.add_row("fetch level", f"{net.describe(lvl)} ({settings.level_origin()})")
    if problem:
        table.add_row("", f"[yellow]{problem}[/]")
    missing = "not installed (injester setup browser)"
    table.add_row("level 3", "ready (curl_cffi)" if net.curl_available() else "needs curl_cffi")
    table.add_row(
        "levels 4-5", "ready (Scrapling StealthyFetcher)" if net.stealth_available() else missing
    )
    table.add_row("js pages", "ready (Playwright)" if net.playwright_available() else missing)
    from injester.torrent import config as torrent_config

    if torrent_config.accepted():
        from injester.torrent import clients

        for name, how in clients.report():
            table.add_row(f"torrents: {name}", escape(how))
    else:
        table.add_row("torrents", "off (add-on: injester setup torrent)")
    import injester.openbb_addon as openbb

    if openbb.accepted() and openbb.installed():
        table.add_row("openbb", f"ready ({openbb.env_dir()})")
    elif openbb.accepted():
        table.add_row("openbb", "accepted, not installed: injester setup openbb")
    else:
        table.add_row("openbb", "off (add-on: injester setup openbb)")
    console.print(table)


@app.command()
def init(
    target: str = typer.Argument("out", help="Output folder, absolute or relative to here."),
) -> None:
    """Save an output target for this project in ./injester.toml."""
    from pathlib import Path

    from injester import project

    try:
        file = project.init(Path.cwd(), target)
    except FileExistsError:
        console.print("[red]injester.toml already exists here.[/] Edit it to change the target.")
        raise typer.Exit(1) from None
    console.print(f"[green]Created[/] {file}  →  target = [bold]{target}[/]")


@app.command()
def add(
    target: str = typer.Argument(..., help="A URL (use {year}-style placeholders) or owner/slug"),
    source_id: str = typer.Option(None, "--id", help="Source id (asked if omitted)"),
    route: str = typer.Option(None, "--name", help="Dataset name (asked if omitted)"),
    level: int = typer.Option(
        None, "--level", "-l", min=1, max=5, help="Start at this fetch level (asks if above yours)"
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask before raising the level"),
    to: str = typer.Option(
        None, "--to", "-t", help="Where to save it: group/source/name, e.g. USA/bls/qcew"
    ),
) -> None:
    """Add your own source to sources.toml (kept on this machine only)."""
    from injester.cli.add import run_add
    from injester.cli.retrieve import RetrieveError

    try:
        run_add(target, source_id, route, level, yes, to)
    except RetrieveError as exc:
        console.print(f"[red]{escape(str(exc))}[/]")
        raise typer.Exit(1) from exc


@app.command()
def sources(edit: bool = typer.Option(False, "--edit", help="Open sources.toml in an editor")):
    """List your own sources (or edit sources.toml)."""
    from injester.cli.shell import Shell

    Shell().handle("/sources edit" if edit else "/sources")


app.command("search")(search_cmd)
app.command("get")(get_cmd)
app.command("check")(check_cmd)
app.command("browse")(browse_cmd)
app.command("health")(health_cmd)


def _dedicated():
    from injester.cli import dedicated

    return dedicated


app.command("gsheets")(_dedicated().gsheets_cmd)
app.command("kaggle")(_dedicated().kaggle_cmd)
app.command("huggingface")(_dedicated().huggingface_cmd)
app.command("hf", hidden=True)(_dedicated().huggingface_cmd)
app.command("publicapis")(_dedicated().publicapis_cmd)
app.command("public-apis", hidden=True)(_dedicated().publicapis_cmd)
app.command("openbb")(_dedicated().openbb_cmd)


def _packs():
    from injester.cli import packs

    return packs


app.command("export")(_packs().export_cmd)
app.command("verify")(_packs().verify_cmd)
app.command("import")(_packs().import_cmd)
app.command("discover")(_packs().discover_cmd)


def main() -> None:
    app()
