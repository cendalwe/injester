"""The interactive shell: welcome panel, '>' input bar, '/' command menu, '@' file mentions."""

from __future__ import annotations

import os
import shlex
import shutil
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import CompleteEvent, Completer, Completion, PathCompleter
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import FileHistory, InMemoryHistory
from prompt_toolkit.styles import Style
from rich.align import Align
from rich.console import Group
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from injester import net, paths, project, settings
from injester._meta import __version__
from injester.catalog import loader, user_sources
from injester.cli import retrieve
from injester.cli.retrieve import RetrieveError
from injester.export import outdir, writers
from injester.ui.banner import pick_logo, wordmark

console = retrieve.console


def short(path: Path | None) -> str:
    """A path for display, with the home folder shown as ~."""
    if path is None:
        return "—"
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except ValueError:
        return str(path)


@dataclass(frozen=True)
class Command:
    name: str
    usage: str
    help: str


COMMANDS = [
    Command("help", "/help", "Show commands and tips"),
    Command("search", "/search <words>", "Find datasets (or just type the words)"),
    Command(
        "get",
        "/get <code> [route] [key=value…]",
        "Download by code, e.g. /get PA0001 gdp (or /get magnet:?… with the torrent add-on)",
    ),
    Command(
        "add",
        "/add <url> [--to group/source/name]",
        "Add your own source (saved locally), e.g. --to USA/bls/qcew",
    ),
    Command("gsheets", "/gsheets <link> [--tab name|all]", "A public Google Sheet, a CSV per tab"),
    Command(
        "kaggle", "/kaggle <owner/slug | words>", "Download a Kaggle dataset, or search Kaggle"
    ),
    Command(
        "huggingface",
        "/huggingface <owner/name | words>",
        "Download a Hugging Face dataset, or search the Hub (/hf)",
    ),
    Command(
        "publicapis",
        "/publicapis [words] [--free]",
        "Search the public-apis list of 2,500+ free APIs (/papi)",
    ),
    Command(
        "openbb",
        "/openbb [command | words] [key=value…]",
        "Run an OpenBB command, or find one (add-on)",
    ),
    Command("torrents", "/torrents [clear]", "What you sent to your torrent client (add-on)"),
    Command("setup", "/setup browser|torrent|openbb", "Install an optional add-on"),
    Command("sources", "/sources [edit]", "Your sources as a tree, or open sources.toml"),
    Command("browse", "/browse", "Walk your downloads (arrows or h j k l) and check files"),
    Command("check", "/check @file", "Sanity-check a saved file (empty, damaged, garbled?)"),
    Command("export", "/export <group|source|all> [@file]", "Share your sources as a pack"),
    Command(
        "import",
        "/import <@pack | URL | owner/repo> [--to group]",
        "Add sources from a pack; /import --update <source> or -a",
    ),
    Command(
        "discover",
        "/discover <owner/repo | URL>",
        "Use a repo's packs this session, without importing",
    ),
    Command(
        "health", "/health [source] | /health ping <source>", "Integrity scores, and what they mean"
    ),
    Command("verify", "/verify @file", "Check a .injester.toml pack before you share it"),
    Command("target", "/target [@folder]", "Show or set where files are saved (this session)"),
    Command("init", "/init [@folder]", "Save a target for this project in injester.toml"),
    Command("format", "/format [csv|json]", "Show or set the output format"),
    Command("level", "/level [1-5]", "Show or set the fetch level (how hard inJester tries)"),
    Command("prefs", "/prefs [sync keep|exact] [history on|off]", "Show or change settings"),
    Command("clear", "/clear", "Clear the screen"),
    Command("exit", "/exit", "Leave inJester (or press Ctrl-D)"),
]
ALIASES = {
    "hf": "huggingface",
    "papi": "publicapis",
    "public-apis": "publicapis",
    "hugging-face": "huggingface",
    "quit": "exit",
    "q": "exit",
    "h": "help",
    "?": "help",
    "s": "search",
    "out": "target",
    "fetch": "level",
    "ls": "browse",
    "files": "browse",
}


def take_place(args: list[str]) -> tuple[list[str], str | None]:
    """Pull --to group/source/name (or -t) out of a command's words."""
    rest: list[str] = []
    place: str | None = None
    it = iter(args)
    for word in it:
        if word in ("--to", "-t"):
            place = next(it, "")
            if not place:
                raise RetrieveError("--to needs a place, e.g. --to USA/bls/qcew")
        elif word.startswith("--to="):
            place = word.split("=", 1)[1]
        else:
            rest.append(word)
    return rest, place


def take_run_options(args: list[str]) -> tuple[list[str], int | None, bool, bool]:
    """Pull --level N / -l N, --yes / -y and --keep / -k out of a command's words."""
    rest: list[str] = []
    level: int | None = None
    yes = keep = False
    it = iter(args)
    for word in it:
        if word in ("--yes", "-y"):
            yes = True
        elif word in ("--keep", "-k"):
            keep = True
        elif word in ("--level", "-l") or word.startswith("--level="):
            value = word.split("=", 1)[1] if "=" in word else next(it, "")
            level = settings.parse_level(value)
            if level is None:
                raise RetrieveError("--level needs a whole number from 1 to 5")
        else:
            rest.append(word)
    return rest, level, yes, keep


def levels_table(current: int) -> Table:
    table = Table(box=None, show_header=False, padding=(0, 2))
    table.add_column(justify="right")
    table.add_column(style="bold")
    table.add_column()
    for n, lv in net.LEVELS.items():
        mark = "→" if n == current else " "
        default = "  (default)" if n == settings.DEFAULT_LEVEL else ""
        style = "bold magenta" if n == current else ""
        table.add_row(
            f"[{style}]{mark} {n}[/]" if style else f"{mark} {n}", lv.name, lv.summary + default
        )
    return table


def level_badge() -> Text | None:
    """A small reminder when the fetch level isn't the default."""
    level, problem = settings.level_and_problem()
    if problem:
        return Text(f"⚠ {problem}", style="yellow")
    if level == settings.DEFAULT_LEVEL:
        return None
    style = "bold yellow" if level > settings.DEFAULT_LEVEL else "bold cyan"
    return Text.assemble(
        ("level ", "dim"), (net.describe(level), style), ("   /level to change", "dim")
    )


def _lookup(name: str) -> Command | None:
    name = ALIASES.get(name, name)
    return next((c for c in COMMANDS if c.name == name), None)


# ---- completion ---------------------------------------------------------------


class ShellCompleter(Completer):
    """'/' at the start lists commands; '@' anywhere completes files and folders."""

    def __init__(self, cwd: Callable[[], Path], sources: Callable[[], list] | None = None):
        self._cwd = cwd
        self._sources = sources or loader.load

    def get_completions(self, document: Document, event: CompleteEvent) -> Iterable[Completion]:
        text = document.text_before_cursor
        word = document.get_word_before_cursor(WORD=True)

        if word.startswith("@"):
            yield from self._paths(word)
            return

        if text.startswith("/") and " " not in text:
            typed = text[1:].lower()
            for cmd in COMMANDS:
                if cmd.name.startswith(typed):
                    yield Completion(
                        "/" + cmd.name,
                        start_position=-len(text),
                        display=cmd.usage,
                        display_meta=cmd.help,
                    )
            return

        parts = text.split()
        if len(parts) >= 1 and parts[0] in ("/format",) and (len(parts) == 1 or word):
            for fmt in writers.FORMATS:
                if fmt.startswith(word):
                    yield Completion(fmt, start_position=-len(word))
        elif parts and parts[0] == "/get":
            yield from self._get_args(parts, word, text.endswith(" "))
        elif parts and parts[0] == "/sources" and len(parts) <= 2:
            if "edit".startswith(word):
                yield Completion("edit", start_position=-len(word), display_meta="open in editor")

    def _paths(self, word: str) -> Iterable[Completion]:
        partial = word[1:]
        base = self._cwd()
        inner = PathCompleter(expanduser=True, get_paths=lambda: [str(base)])
        doc = Document(partial, len(partial))
        show_hidden = Path(partial).name.startswith(".") or partial.endswith("/.")
        for c in inner.get_completions(doc, CompleteEvent()):
            full = partial[: len(partial) + c.start_position] + c.text
            if not show_hidden and Path(full).name.startswith("."):
                continue
            shown = full + ("/" if (base / Path(full).expanduser()).is_dir() else "")
            yield Completion("@" + full, start_position=-len(word), display=shown)

    def _get_args(self, parts: list[str], word: str, after_space: bool) -> Iterable[Completion]:
        sources = self._sources()
        n = len(parts) if after_space else len(parts) - 1  # index of the arg being typed
        if n == 1:
            low = word.lower()
            for s in sources:
                if s.code.lower().startswith(low):
                    yield Completion(s.code, start_position=-len(word), display_meta=s.name)
            for s in sources:  # your sources by path: USA/bls/qcew
                if not s.local or not low or s.code.lower().startswith(low):
                    continue
                for r in s.routes.values():
                    path = f"{s.path}/{r.name}"
                    if path.lower().startswith(low) or f"{s.id}/{r.name}".startswith(low):
                        yield Completion(
                            path, start_position=-len(word), display_meta=f"{s.code} {r.name}"
                        )
        elif n == 2:
            source = loader.find(sources, parts[1])
            for r in source.routes.values() if source else ():
                if r.name.startswith(word):
                    yield Completion(r.name, start_position=-len(word), display_meta=r.title)


def open_in_editor(file: Path) -> None:
    """Open a file in $VISUAL / $EDITOR, else a sensible default for the OS."""
    import subprocess

    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
    if not editor:
        if os.name == "nt":
            editor = "notepad"
        else:
            editor = next((e for e in ("nano", "vim", "vi") if shutil.which(e)), "vi")
    try:
        subprocess.call([*shlex.split(editor, posix=os.name != "nt"), str(file)])
    except OSError as exc:
        raise RetrieveError(f"Couldn't open {editor}: {exc}. The file is {file}") from exc


# ---- the shell ----------------------------------------------------------------


@dataclass
class Shell:
    cwd: Path = field(default_factory=Path.cwd)
    out: Path | None = None  # session override from /target
    fmt: str = "csv"
    _choice: outdir.Choice | None = field(default=None, repr=False)
    _sources: list | None = field(default=None, repr=False)

    def sources(self, refresh: bool = False) -> list:
        """Catalog + your sources, read once per prompt (never per keystroke)."""
        if refresh or self._sources is None:
            self._sources = loader.load()
        return self._sources

    # -- rendering

    def target_choice(self, refresh: bool = True) -> outdir.Choice:
        """Where files go now. The toolbar uses the cached value (refresh=False),
        so a keystroke never touches the disk."""
        if refresh or self._choice is None:
            self._choice = outdir.configured(self.out, self.cwd)
        return self._choice

    def warn_problem(self) -> None:
        choice = self.target_choice()
        if choice.problem:
            console.print(f"[yellow]⚠ {escape(choice.problem)}[/]")

    def welcome(self) -> Panel:
        choice = self.target_choice()
        rows = Table.grid(padding=(0, 1))
        rows.add_column(style="dim")
        rows.add_column()
        rows.add_row("folder", short(self.cwd))
        rows.add_row("target", Text.assemble(short(choice.path), (f"  {choice.origin}", "dim")))
        badge = level_badge()
        if badge is not None:
            rows.add_row("fetch", badge)
        info = Group(
            Text.assemble(wordmark(), (f"  v{__version__}", "dim")),
            Text("ingest anything · scrape · fetch · search", style="italic"),
            Text(""),
            rows,
        )
        logo, side_by_side = pick_logo(console.width, console.encoding)
        if side_by_side:
            top = Table.grid(padding=(0, 3))
            top.add_column(no_wrap=True)
            top.add_column(vertical="middle")
            top.add_row(logo, info)
        else:
            top = Group(Align.center(logo), Text(""), info)
        sep = ("  ·  ", "dim")
        tips = Text.assemble(
            ("type a keyword", "bold"),
            (" to search", ""),
            sep,
            ("/", "bold cyan"),
            (" commands", ""),
            sep,
            ("@", "bold cyan"),
            (" files", ""),
            sep,
            ("/init", "bold cyan"),
            (" save target", ""),
        )
        parts = [top, Text(""), tips]
        for problem in user_sources.load().problems[:3]:
            parts += [Text(f"⚠ {problem}", style="yellow")]
        if choice.problem:
            parts += [Text(""), Text(f"⚠ {choice.problem}", style="yellow")]
        return Panel(Group(*parts), border_style="magenta", padding=(1, 2))

    def help_table(self) -> Table:
        table = Table(box=None, show_header=False, padding=(0, 2))
        table.add_column(style="bold cyan")
        table.add_column()
        for cmd in COMMANDS:
            table.add_row(cmd.usage, cmd.help)
        table.add_row("", "")
        table.add_row("gdp", "Plain words search, same as /search gdp")
        table.add_row("@path", "Mention a file or folder, e.g. /target @data/raw")
        return table

    # -- input handling

    def _split(self, line: str) -> list[str]:
        try:
            parts = shlex.split(line, posix=os.name != "nt")
        except ValueError as exc:
            raise RetrieveError(f"Couldn't read that line: {exc}") from exc
        return [p.strip('"') for p in parts] if os.name == "nt" else parts

    def _path_arg(self, token: str) -> Path:
        p = Path(token.lstrip("@")).expanduser()
        return p if p.is_absolute() else (self.cwd / p)

    def handle(self, line: str) -> bool:
        """Run one line. Returns False when the shell should exit."""
        line = line.strip()
        if not line:
            return True
        try:
            if not line.startswith("/"):
                retrieve.run_search(line, self.out, self.fmt)
                return True
            name, *args = self._split(line[1:]) or [""]
            cmd = _lookup(name.lower())
            if cmd is None:
                close = [c.name for c in COMMANDS if c.name.startswith(name[:1].lower())]
                hint = f" Did you mean /{close[0]}?" if close else ""
                console.print(f"[yellow]Unknown command /{name}.[/]{hint} Type /help.")
                return True
            return getattr(self, f"cmd_{cmd.name}")(args)
        except RetrieveError as exc:
            console.print(f"[red]{escape(str(exc))}[/]")
        except KeyboardInterrupt:
            console.print("[dim]Cancelled.[/]")
        return True

    # -- commands (each returns False only to exit)

    def cmd_help(self, args: list[str]) -> bool:
        console.print(self.help_table())
        return True

    def cmd_search(self, args: list[str]) -> bool:
        if not args:
            raise RetrieveError("Usage: /search <words>   (or just type the words)")
        args, level, yes, keep = take_run_options(args)
        retrieve.run_search(" ".join(args), self.out, self.fmt, yes, level, keep)
        return True

    def cmd_get(self, args: list[str]) -> bool:
        args, level, yes, keep = take_run_options(args)
        if not args:
            raise RetrieveError("Usage: /get <code> [route] [key=value…] [--level N] [--keep]")
        code, rest = args[0], args[1:]
        route = rest[0] if rest and "=" not in rest[0] else None
        params = retrieve.parse_params(rest[1:] if route else rest)
        retrieve.run_get(code, route, self.out, self.fmt, params, yes, level, keep)
        return True

    def cmd_add(self, args: list[str]) -> bool:
        from injester.cli.add import run_add

        args, level, yes, _keep = take_run_options(args)
        args, place = take_place(args)
        if not args:
            raise RetrieveError(
                "Usage: /add <url> [--to group/source/name]   or   /add <kaggle owner/slug>"
            )
        run_add(" ".join(args), level=level, yes=yes, place=place)
        self.sources(refresh=True)
        return True

    def cmd_torrents(self, args: list[str]) -> bool:
        console.print(retrieve.torrents_table(clear=bool(args) and args[0] == "clear"))
        return True

    def cmd_setup(self, args: list[str]) -> bool:
        from injester.cli import setup

        which = args[0].lower() if args else ""
        if which == "browser":
            setup.run()
        elif which == "torrent":
            setup.run_torrent()
        elif which == "openbb":
            setup.run_openbb()
        else:
            raise RetrieveError("Usage: /setup browser, /setup torrent or /setup openbb")
        console.print("[dim]Restart inJester to use a newly installed add-on.[/]")
        return True

    def cmd_sources(self, args: list[str]) -> bool:
        if args and args[0] == "edit":
            open_in_editor(user_sources.ensure_file())
            self.sources(refresh=True)
            return True
        loaded = user_sources.load()
        if not loaded.sources:
            console.print(
                "You have no sources yet. Add one with [bold]/add <url> --to group/source/name[/]."
            )
        else:
            console.print(retrieve.sources_tree(loaded.sources))
        console.print(f"[dim]{user_sources.path()}  ·  /sources edit to change it[/]")
        for problem in loaded.problems:
            console.print(f"[yellow]⚠ {escape(problem)}[/]")
        return True

    def cmd_target(self, args: list[str]) -> bool:
        if args:
            self.out = self._path_arg(args[0])
            console.print(f"Target for this session: [bold]{self.out}[/]")
            console.print("[dim]Use /init to save it for this project.[/]")
        else:
            choice = self.target_choice()
            console.print(f"Target: [bold]{choice.path or '—'}[/]  [dim]{choice.origin}[/]")
            if choice.file:
                console.print(f"[dim]Set in {choice.file}[/]")
            self.warn_problem()
        return True

    def cmd_browse(self, args: list[str]) -> bool:
        retrieve.run_browse(self.out, self.cwd)
        return True

    def cmd_check(self, args: list[str]) -> bool:
        if not args:
            raise RetrieveError("Usage: /check @file   (or /browse to pick one)")
        from injester.check import check

        path = retrieve.find_file(" ".join(args), self.cwd, self.target_choice().path)
        retrieve.show_report(check(path))
        retrieve.offer_changes(path, self.cwd)
        return True

    def cmd_export(self, args: list[str]) -> bool:
        from injester.cli import packs

        force = "--force" in args
        args = [a for a in args if a != "--force"]
        if not args:
            raise RetrieveError("Usage: /export <group | group/source | all> [@file] [--force]")
        out = self._path_arg(args[1]) if len(args) > 1 else None
        packs.run_export(args[0], out, force=force)
        return True

    def cmd_import(self, args: list[str]) -> bool:
        from injester.cli import packs

        yes = any(a in ("--yes", "-y") for a in args)
        every = any(a in ("-a", "--all") for a in args)
        to = None
        if "--to" in args:
            i = args.index("--to")
            if i + 1 >= len(args):
                raise RetrieveError("--to needs a group, e.g. --to community/ana")
            to = args[i + 1]
            args = args[:i] + args[i + 2 :]
        update = "--update" in args or "-u" in args
        rest = [a for a in args if a not in ("--yes", "-y", "-a", "--all", "--update", "-u")]
        if update or every:
            packs.run_update(rest[0] if rest else "", every, yes)
        elif rest:
            packs.run_import(rest[0], to, yes=yes, cwd=self.cwd)
        else:
            raise RetrieveError(
                "Usage: /import <@pack | URL | owner/repo> [--to group], "
                "/import --update <source|group>, or /import --update -a"
            )
        return True

    def cmd_discover(self, args: list[str]) -> bool:
        from injester.cli import packs

        if not args:
            raise RetrieveError("Usage: /discover <owner/repo[/path][@ref] | repo URL>")
        packs.run_discover(args[0], cwd=self.cwd)
        self.sources(refresh=True)
        return True

    @staticmethod
    def _take(args: list[str], *flags: str) -> tuple[list[str], str | None]:
        """Remove `--flag value` from args; returns (rest, value)."""
        for flag in flags:
            if flag in args:
                i = args.index(flag)
                if i + 1 >= len(args):
                    raise RetrieveError(f"{flag} needs a value")
                return args[:i] + args[i + 2 :], args[i + 1]
        return args, None

    def cmd_gsheets(self, args: list[str]) -> bool:
        from injester.cli import dedicated

        args, _level, yes, keep = take_run_options(args)
        args, tab = self._take(args, "--tab", "-t")
        args, save = self._take(args, "--save", "--to")
        if not args:
            raise RetrieveError("Usage: /gsheets <sheet link> [--tab name|gid|all] [--save g/s/n]")
        dedicated.run_gsheets(args[0], tab, self.out, self.fmt, yes, keep, save)
        if save:
            self.sources(refresh=True)
        return True

    def cmd_huggingface(self, args: list[str]) -> bool:
        from injester.cli import dedicated

        args, _level, yes, keep = take_run_options(args)
        args, file = self._take(args, "--file")
        args, save = self._take(args, "--save", "--to")
        if not args:
            raise RetrieveError(
                "Usage: /huggingface <owner/name | huggingface.co link | search words>"
            )
        dedicated.run_huggingface(" ".join(args), file, self.out, self.fmt, yes, keep, save)
        if save:
            self.sources(refresh=True)
        return True

    def cmd_publicapis(self, args: list[str]) -> bool:
        from injester.cli import dedicated

        args, _level, yes, keep = take_run_options(args)
        free = "--free" in args
        args = [a for a in args if a != "--free"]
        dedicated.run_publicapis(" ".join(args), free, self.out, self.fmt, yes, keep)
        return True

    def cmd_kaggle(self, args: list[str]) -> bool:
        from injester.cli import dedicated

        args, _level, yes, keep = take_run_options(args)
        args, file = self._take(args, "--file")
        args, save = self._take(args, "--save", "--to")
        if not args:
            raise RetrieveError("Usage: /kaggle <owner/slug | kaggle.com link | search words>")
        dedicated.run_kaggle(" ".join(args), file, self.out, self.fmt, yes, keep, save)
        if save:
            self.sources(refresh=True)
        return True

    def cmd_openbb(self, args: list[str]) -> bool:
        from injester.cli import dedicated

        args, _level, yes, keep = take_run_options(args)
        args, save = self._take(args, "--save", "--to")
        dedicated.run_openbb(args, None, self.out, self.fmt, yes, keep, save)
        if save:
            self.sources(refresh=True)
        return True

    def cmd_health(self, args: list[str]) -> bool:
        ping = bool(args) and args[0] in ("ping", "--ping")
        rest = args[1:] if ping else args
        retrieve.run_health(" ".join(rest), ping=ping)
        return True

    def cmd_verify(self, args: list[str]) -> bool:
        from injester.cli import packs

        if not args:
            raise RetrieveError("Usage: /verify @file.injester.toml")
        packs.run_verify(self._path_arg(args[0]))
        return True

    def cmd_init(self, args: list[str]) -> bool:
        if args:
            target = self._path_arg(args[0])
        elif self.out is not None:
            target = self.out
        else:
            target = self.cwd / "out"
        try:
            rel = target.relative_to(self.cwd)
            value = rel.as_posix() or "."
        except ValueError:
            value = str(target)
        existing = project.find(self.cwd)
        if existing and existing.root == self.cwd.resolve():
            raise RetrieveError(f"{existing.file} already exists. Edit it to change the target.")
        file = project.init(self.cwd, value)
        self.out = None  # the project file is now the source of truth
        console.print(f"[green]Created[/] {file}  →  target = [bold]{value}[/]")
        return True

    def cmd_format(self, args: list[str]) -> bool:
        if args:
            retrieve.check_format(args[0].lower())
            self.fmt = args[0].lower()
        console.print(
            f"Format: [bold]{self.fmt}[/]  [dim]available: {', '.join(writers.FORMATS)}[/]"
        )
        return True

    def cmd_level(self, args: list[str]) -> bool:
        if args:
            level = settings.parse_level(args[0])
            if level is None:
                raise RetrieveError("The fetch level is a whole number from 1 to 5, e.g. /level 3")
            try:
                file = settings.set_fetch_level(level)
            except ValueError as exc:
                raise RetrieveError(str(exc)) from exc
            console.print(
                f"Fetch level set to [bold]{net.describe(level)}[/]  [dim]saved in {file}[/]"
            )
            if os.environ.get(settings.ENV_LEVEL):
                console.print(
                    f"[yellow]{settings.ENV_LEVEL} is set and wins over the file this session.[/]"
                )
        level, problem = settings.level_and_problem()
        if problem:
            console.print(f"[yellow]⚠ {escape(problem)}[/]")
        console.print(levels_table(level))
        console.print(
            "[dim]Sources can keep their own level (fetch_level in sources.toml); "
            "/get … --level N for one run.\n"
            "You are responsible for how you crawl the URLs you add.[/]"
        )
        return True

    def cmd_prefs(self, args: list[str]) -> bool:
        if args:
            self._set_pref(args)
        choice = self.target_choice()
        sync = settings.sync_mode()
        sync_help = {
            "keep": "a re-download keeps files the new one no longer has",
            "exact": "a re-download makes the folder match exactly (deletes the rest)",
        }[sync]
        table = Table(box=None, show_header=False, padding=(0, 2))
        table.add_column(style="dim")
        table.add_column()
        table.add_row("format", f"{self.fmt}   (/format)")
        table.add_row("csv", "delimiter ','  encoding utf-8")
        table.add_row("target", f"{choice.path or '—'}   ({choice.origin})")
        table.add_row("fetch level", f"{net.describe(settings.fetch_level())}   (/level)")
        table.add_row("sync", f"{sync}: {sync_help}   (/prefs sync keep|exact)")
        history_text = "on" if settings.history_on() else "off"
        table.add_row(
            "history",
            f"{history_text}: versions of re-downloaded files, for /check"
            "   (/prefs history on|off)",
        )
        table.add_row("config", str(paths.config_dir() / "config.toml"))
        console.print(table)
        return True

    def _set_pref(self, args: list[str]) -> None:
        name, value = args[0].lower(), (args[1].lower() if len(args) > 1 else "")
        try:
            if name == "sync" and value in settings.SYNC_MODES:
                file = settings.set_sync_mode(value)
                if value == "exact":
                    console.print(
                        "[yellow]sync = exact: when you replace a download, files the new "
                        "download doesn't have are deleted from its folder.[/]"
                    )
            elif name == "history" and value in ("on", "off"):
                file = settings.set_history(value == "on")
            else:
                raise RetrieveError("Usage: /prefs sync keep|exact   or   /prefs history on|off")
        except ValueError as exc:
            raise RetrieveError(str(exc)) from exc
        console.print(f"[dim]Saved in {file}[/]")

    def cmd_clear(self, args: list[str]) -> bool:
        console.clear()
        return True

    def cmd_exit(self, args: list[str]) -> bool:
        return False

    # -- loop

    def _message(self) -> FormattedText:
        width = shutil.get_terminal_size((80, 20)).columns
        return FormattedText([("class:rule", "─" * width + "\n"), ("class:prompt", "> ")])

    def _toolbar(self) -> FormattedText:
        try:
            choice = self.target_choice(refresh=False)
            where = short(choice.path) if choice.path else "not set"
        except Exception:  # the toolbar must never break the input line
            where = "?"
        return FormattedText(
            [
                ("class:key", " / "),
                ("class:tb", "commands  "),
                ("class:key", " @ "),
                ("class:tb", "files  "),
                ("class:key", " ↑↓ "),
                ("class:tb", "history  "),
                ("class:key", " ctrl-d "),
                ("class:tb", f"exit   ·  {self.fmt}  ·  target: {where} "),
                *self._level_segment(),
            ]
        )

    def _level_segment(self) -> list[tuple[str, str]]:
        try:
            level = settings.fetch_level()
        except Exception:
            return []
        if level == settings.DEFAULT_LEVEL:
            return []
        return [("class:tb", " ·  "), ("class:level", f"level {level} ")]

    def run(self) -> None:
        paths.ensure_dirs()
        try:
            history = FileHistory(str(paths.state_dir() / "history"))
        except OSError:
            history = InMemoryHistory()
        style = Style.from_dict(
            {
                "rule": "#5f5f87",
                "prompt": "bold #d75fd7",
                "bottom-toolbar": "noreverse #8a8a8a bg:default",
                "tb": "#8a8a8a",
                "key": "bold #d7af5f",
                "level": "bold #d7af5f",
                "completion-menu.completion": "bg:#262626 #d0d0d0",
                "completion-menu.completion.current": "bg:#5f005f #ffffff bold",
                "completion-menu.meta.completion": "bg:#1c1c1c #8a8a8a",
                "completion-menu.meta.completion.current": "bg:#5f005f #ffffff",
            }
        )
        session: PromptSession[str] = PromptSession(
            history=history,
            completer=ShellCompleter(lambda: self.cwd, self.sources),
            complete_while_typing=True,
            bottom_toolbar=self._toolbar,
            style=style,
            reserve_space_for_menu=8,
        )
        console.print(self.welcome())
        while True:
            self.target_choice()  # re-read injester.toml once per prompt
            self.sources(refresh=True)  # and sources.toml
            try:
                line = session.prompt(self._message)
            except KeyboardInterrupt:
                continue
            except EOFError:
                break
            if not self.handle(line):
                break
        console.print("[dim]Bye.[/]")
