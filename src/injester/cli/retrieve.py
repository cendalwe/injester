"""search -> pick -> download, and get by code. Shared by the CLI and the shell."""

from __future__ import annotations

from pathlib import Path

import httpx
import typer
from rich.console import Console
from rich.markup import escape
from rich.prompt import Confirm, Prompt
from rich.table import Table

from injester import health, iterate, settings
from injester.catalog import loader
from injester.catalog.models import Item, Source, placeholders, safe_part
from injester.export import outdir, writers
from injester.iterate import ASK
from injester.net import LEVELS, Blocked, level_ready
from injester.search.lexical import Hit, search
from injester.sources import dispatch
from injester.sources.common import SourceError
from injester.sources.files import human

console = Console()
PAGE_SIZE = 5


class RetrieveError(Exception):
    """A user-facing failure: shown as one red line, never a traceback. Keys never show."""

    def __init__(self, *args: object):
        from injester import secrets

        super().__init__(*(secrets.redact(str(a)) for a in args))


def ask_out_root(cwd: Path) -> Path:
    console.print(f"\nNo output folder is set for {cwd}.")
    console.print("  [bold]1[/] create ./out here\n  [bold]2[/] type another folder")
    console.print("  [dim]Tip: /init saves a target for this project so you're not asked again.[/]")
    choice = Prompt.ask("Choose", choices=["1", "2"], default="1")
    if choice == "1":
        return cwd / "out"
    return Path(Prompt.ask("Folder path").strip().lstrip("@"))


def check_format(fmt: str) -> None:
    if fmt not in writers.FORMATS:
        raise RetrieveError(f"Unknown format {fmt!r}. Available now: {', '.join(writers.FORMATS)}")


ASK_HINT = "one value, a range like 2021..2026, or a list like 2021,2023"


def ask_value(name: str) -> str:
    """Ask for a value; the answer may be a range or a list."""
    while True:
        answer = Prompt.ask(f"Value for [bold]{name}[/] [dim]({ASK_HINT})[/]").strip()
        try:
            return iterate.answer_to_spec(answer)
        except iterate.IterateError as exc:
            console.print(f"[yellow]{escape(str(exc))}[/]")


def run_label(item: Item, run: dict, varying: list[str]) -> str:
    """The values of a run that differ from the route's defaults (symbol-AAPL), so runs of
    one route with different values are saved apart. Varying values of a range are left to
    iterate.label; names that look like keys never go into a file name."""
    from injester.packs.verify import SECRET_NAME

    order = placeholders(item.source.url_template(item.route))
    order += [k for k in run if k not in order]
    keys = [
        k
        for k in order
        if k in run
        and k not in varying
        and not SECRET_NAME.search(k)
        and str(run[k]) != str(item.route.params.get(k, ""))
    ]
    return iterate.label(run, keys)


def fill_placeholders(item: Item, params: dict | None) -> dict:
    """Defaults from the route, then the user's -p values; ask for anything missing
    and for every value set to "?" (ask every run)."""
    merged = {**item.route.params, **(params or {})}
    for name in placeholders(item.source.url_template(item.route)):
        if not name:
            raise RetrieveError("Name the {} placeholder in sources.toml, e.g. {year}")
        if merged.get(name) in (None, ""):
            merged[name] = ASK
    for name, value in merged.items():
        if isinstance(value, str) and value.strip() == ASK:
            merged[name] = ask_value(name)
    return merged


def ask_yes_no(question: str) -> bool:
    """A question that must be answered with yes or no (y/n also work)."""
    while True:
        answer = Prompt.ask(f"{question} [bold](yes/no)[/]").strip().lower()
        if answer in ("yes", "y"):
            return True
        if answer in ("no", "n"):
            return False
        console.print("Please type yes or no.")


def confirm_level(needed: int, why: str = "", yes: bool = False) -> bool:
    """Ask before running above the user's fetch level setting."""
    current = settings.fetch_level()
    lv = LEVELS[needed]
    if why:
        console.print(f"[yellow]{why}[/]")
    console.print(
        f"This requires fetch level [bold]{needed}[/] ([bold]{lv.name}[/]: {lv.summary}). "
        f"Your setting is {current}."
    )
    if yes:
        console.print("[dim]--yes given: proceeding.[/]")
        return True
    return ask_yes_no("Are you sure you want to proceed?")


def run_level(item: Item, override: int | None, yes: bool) -> int:
    """The level for this run: --level, else the source's own, else the setting."""
    setting = settings.fetch_level()
    if item.kind == "torrent":
        return setting  # the torrent client fetches, not inJester: levels don't apply
    saved = item.route.fetch_level or item.source.fetch_level
    if override is not None:
        level = override
        if level > setting and level != saved and not confirm_level(level, yes=yes):
            raise RetrieveError("Not run.")
    else:
        level = saved or setting
        discovered = item.source.origin is not None and not item.source.local
        if discovered and level > setting and not confirm_level(level, yes=yes):
            raise RetrieveError("Not run.")  # never confirmed at import: ask now
    problem = level_ready(level)
    if problem:
        raise RetrieveError(problem)
    return level


def blocked_message(exc: Blocked, item: Item) -> str:
    msg = str(exc)
    if exc.level >= 5:
        return msg + " Even the highest fetch level didn't get through."
    nxt = exc.level + 1
    msg += (
        f"\nA higher fetch level may get through:  /get {item.source.code} "
        f"{item.route.name} --level {nxt}"
    )
    if item.source.local:
        msg += f"\nor keep it: add  fetch_level = {nxt}  to this source in sources.toml"
    return msg


def confirm_large(yes: bool, many: bool = False):
    """Ask before a large download. With many runs, "a" answers yes to all the rest."""
    state = {"all": yes}

    def ask(size: int) -> bool:
        if state["all"]:
            return True
        if not many:
            return Confirm.ask(f"This download is [bold]{human(size)}[/]. Continue?", default=False)
        answer = Prompt.ask(
            f"This download is [bold]{human(size)}[/]. Continue? "
            "[bold]y[/]es · [bold]n[/]o · [bold]a[/]ll the rest",
            choices=["y", "n", "a"],
            default="n",
        )
        if answer == "a":
            state["all"] = True
        return answer in ("y", "a")

    return ask


class Skipped(Exception):
    """This run was saved before and the user kept the old file."""

    def __init__(self, path: Path):
        super().__init__(str(path))
        self.path = path


class Existing:
    """What to do when a run was already saved: ask, replace (--yes) or keep (--keep).
    With many runs, "all" and "none" answer for the rest."""

    def __init__(self, yes: bool = False, keep: bool = False, many: bool = False):
        self.mode = "keep" if keep else "replace" if yes else "ask"
        self.many = many

    def replace(self, path: Path) -> bool:
        if self.mode != "ask":
            return self.mode == "replace"
        console.print(
            f"[yellow]{escape(path.name)} already exists in {escape(str(path.parent))}.[/]"
        )
        if not self.many:
            answer = Prompt.ask(
                "Replace it? Type [bold]YES[/] to replace, Enter keeps it",
                default="",
                show_default=False,
            )
            return answer.strip().lower() == "yes"
        answer = (
            Prompt.ask(
                "Replace it? [bold]yes[/] · [bold]no[/] · [bold]all[/] (replace the rest) · "
                "[bold]none[/] (keep the rest)",
                default="no",
            )
            .strip()
            .lower()
        )
        if answer in ("all", "none"):
            self.mode = "replace" if answer == "all" else "keep"
        return answer in ("yes", "all")


def _report_sync(where: Path, stats) -> None:
    from injester.sources.files import human

    for note in stats.notes:
        console.print(f"[yellow]{escape(note)}[/]")
    if stats.unchanged:
        console.print(f"[green]Already up to date[/] {where}  [dim](nothing written)[/]")
    else:
        parts = []
        if stats.updated:
            n = len(stats.updated)
            parts.append(f"{n} file{'s' if n > 1 else ''} changed" if where.is_dir() else "changed")
        if stats.added:
            parts.append(f"{len(stats.added)} new")
        if stats.removed:
            parts.append(f"{len(stats.removed)} removed (not in the new download)")
        parts.append(human(stats.total))
        console.print(f"[green]Updated[/] {where}  [dim]{', '.join(parts)}[/]")
        if stats.updated and settings.history_on() and not stats.notes:
            console.print(
                "[dim]Both versions are in the change history: /check @file reports it.[/]"
            )
    if stats.kept:
        names = ", ".join(p.name for p in stats.kept[:3]) + ("…" if len(stats.kept) > 3 else "")
        console.print(
            f"[dim]Kept {len(stats.kept)} file(s) the new download doesn't have ({escape(names)}). "
            "/prefs sync exact makes the folder match the download exactly (deletes them).[/]"
        )


def _meta(item: Item, values: dict) -> dict[str, str]:
    """What the change history records about where a version came from."""
    from injester import secrets

    shown = ", ".join(f"{k}={v}" for k, v in values.items() if v not in (None, ""))
    return {
        "source": f"{item.source.code} · {item.source.name}",
        "dataset": f"{item.route.name} · {item.route.label}",
        "values": secrets.redact(shown),
        "url": secrets.redact(item.source.url_template(item.route) or health.key(item)),
    }


def download(
    item: Item,
    out: Path | None,
    fmt: str,
    params: dict | None = None,
    yes: bool = False,
    level: int | None = None,
    keep: bool = False,
) -> Path:
    """Run one dataset; ranges and lists in its params run it once per value."""
    check_format(fmt)
    level = run_level(item, level, yes)
    problem = outdir.configured(out, Path.cwd()).problem
    if problem:
        console.print(f"[yellow]⚠ {escape(problem)}[/]")
    values = fill_placeholders(item, params)
    try:
        runs, varying = iterate.combinations(values, item.route.each)
    except iterate.IterateError as exc:
        raise RetrieveError(str(exc)) from exc
    root = outdir.resolve_root(out, Path.cwd(), ask_out_root)
    fixed = run_label(item, runs[0], varying)  # the same for every run
    if len(runs) == 1:
        try:
            return _run_one(
                item, runs[0], root, fmt, level, confirm_large(yes), Existing(yes, keep), fixed
            )
        except Skipped as exc:
            console.print(f"[dim]Kept {exc.path} (already saved; --yes replaces it).[/]")
            return exc.path

    console.print(
        f"[bold]{len(runs)} runs[/] of {item.source.name} · {item.route.label}  "
        f"[dim]({', '.join(varying)})[/]"
    )
    confirm = confirm_large(yes, many=True)
    existing = Existing(yes, keep, many=True)
    base = None
    if dispatch.is_file_type(item):
        base = (
            item.kind != "torrent"
            and outdir.existing_run_folder(root, item, ranged=True, label=fixed)
        ) or outdir.target_file(root, item, "", label=fixed)
        if item.kind != "torrent":
            outdir.mark_range(base)
    saved, skipped, failed = 0, 0, []
    for n, run in enumerate(runs, start=1):
        what = iterate.describe(run, varying)
        console.print(f"[bold cyan]{what}[/]  [dim]({n}/{len(runs)})[/]")
        try:
            _run_one(
                item,
                run,
                root,
                fmt,
                level,
                confirm,
                existing,
                # a file range's folder carries the fixed values; each run's, the varying
                iterate.label(run, varying)
                if base is not None
                else "_".join(x for x in (fixed, iterate.label(run, varying)) if x),
                base,
                quiet=n > 1,
            )
            saved += 1
        except Skipped:
            skipped += 1
        except RetrieveError as exc:
            console.print(f"[red]{escape(str(exc))}[/]")
            failed.append(f"{what} ({str(exc).splitlines()[0][:60]})")
        except KeyboardInterrupt:
            console.print("[dim]Stopped.[/]")
            failed.append(f"{len(runs) - n + 1} not run (stopped)")
            break
    verb = "sent" if item.kind == "torrent" else "saved"
    summary = f"[green]{saved} {verb}[/]"
    if skipped:
        summary += f", [dim]{skipped} kept (already saved)[/]"
    summary += f", [red]{len(failed)} failed[/]" if failed else ""
    console.print(summary + (": " + escape("; ".join(failed)) if failed else ""))
    if saved == 0 and skipped == 0:
        raise RetrieveError("Nothing was saved.")
    return base or root / item.source.folder


def _run_one(
    item: Item,
    values: dict,
    root: Path,
    fmt: str,
    level: int,
    confirm,
    existing: Existing | None = None,
    label: str = "",
    base: Path | None = None,
    quiet: bool = False,
) -> Path:
    """One request (or one download) with plain values. An earlier save of the same
    run is kept, or updated in place, never duplicated (torrents excepted)."""
    from injester.export import sync

    existing = existing or Existing()
    if dispatch.is_file_type(item):
        if base is not None:
            folder = base / label
        else:
            folder = (
                item.kind != "torrent" and outdir.existing_run_folder(root, item, label=label)
            ) or outdir.target_file(root, item, "", label=label)
        old = folder if item.kind != "torrent" and outdir.has_files(folder) else None
        if old is not None and not existing.replace(old):
            raise Skipped(old)
        notes: list[str] = []
        with sync.staging() as staged:
            try:
                files = dispatch.fetch_files(
                    item, values, staged if old else folder, confirm, notes, level
                )
            except Blocked as exc:
                _remove_if_empty(folder)
                raise RetrieveError(blocked_message(exc, item)) from exc
            except SourceError as exc:
                _remove_if_empty(folder)
                _health(item, health.outcome_of_error(exc))
                raise RetrieveError(str(exc)) from exc
            if item.kind != "torrent":
                _health(item, health.outcome_of_files(files))
            if old is not None:
                stats = sync.sync_dir(old, staged, _meta(item, values))
        for note in notes:
            console.print(f"[dim]{note}[/]")
        if old is not None:
            _report_sync(old, stats)
        else:
            for f in files:
                console.print(f"[green]Saved[/] {f}  [dim]{human(f.stat().st_size)}[/]")
        if item.kind == "torrent":
            return folder
        if fmt != "csv" and not quiet:
            console.print(f"[dim]File sources keep their own format; --format {fmt} is ignored.[/]")
        return folder

    old_file = outdir.existing_file(root, item, fmt, label)
    if old_file is not None and not existing.replace(old_file):
        raise Skipped(old_file)
    lv = f" (fetch level {level})" if level != settings.DEFAULT_LEVEL else ""
    notes = []
    with console.status(f"Requesting {item.source.name} · {item.route.label}{lv}…"):
        try:
            rows = dispatch.fetch_rows(item, values, level, notes)
        except Blocked as exc:
            raise RetrieveError(blocked_message(exc, item)) from exc
        except SourceError as exc:
            _health(item, health.outcome_of_error(exc))
            raise RetrieveError(str(exc)) from exc
        except httpx.HTTPError as exc:
            _health(item, "error")
            raise RetrieveError(f"Request failed: {exc}") from exc
        except (KeyError, IndexError, ValueError, TypeError) as exc:
            _health(item, "corrupt")  # the answer no longer has the expected shape
            raise RetrieveError(f"Request failed: {exc}") from exc
    for note in notes:
        console.print(f"[dim]{note}[/]")
    _health(item, "ok" if rows else "empty")
    if not rows:
        raise RetrieveError("The source answered, but with no rows.")
    if old_file is not None:
        with sync.staging() as staged:
            fresh = staged / old_file.name
            writers.write(rows, fresh, fmt)
            stats = sync.replace_file(old_file, fresh, _meta(item, values))
        _report_sync(old_file, stats)
        return old_file
    path = outdir.target_file(root, item, fmt, label=label)
    writers.write(rows, path, fmt)
    console.print(f"[green]Saved[/] {len(rows):,} rows → {path}")
    return path


def _health(item: Item, outcome: str | None) -> None:
    if outcome is not None:
        health.record(health.key(item), outcome)


def _remove_if_empty(folder: Path) -> None:
    try:
        folder.rmdir()
    except OSError:
        pass


def _page_table(hits: list[Hit], page: int, size: int) -> Table:
    pages = max(1, -(-len(hits) // size))
    table = Table(title=f"Results · page {page + 1}/{pages}", title_justify="left")
    table.add_column("#", justify="right", style="bold")
    table.add_column("match", justify="right")
    table.add_column("code")
    table.add_column("dataset")
    table.add_column("source", style="dim")
    table.add_column("health", justify="right")
    known = health.scores()
    for n, hit in enumerate(hits[page * size : (page + 1) * size], start=1):
        src = hit.item.source
        source = f"{src.path} · yours" if src.local else src.name
        sc = known.get(health.key(hit.item))
        table.add_row(
            str(n),
            f"{hit.score:.0f}%",
            hit.item.ref,
            hit.item.route.label,
            source,
            f"[{health.style(sc)}]{health.shown(sc)}[/]",
        )
    return table


def pick(hits: list[Hit], size: int = PAGE_SIZE) -> Item | None:
    page, pages = 0, max(1, -(-len(hits) // size))
    while True:
        console.print(_page_table(hits, page, size))
        shown = len(hits[page * size : (page + 1) * size])
        answer = (
            Prompt.ask(
                f"[bold]1-{shown}[/] pick · [bold]n[/]ext · [bold]p[/]revious · [bold]q[/]uit",
                default="1",
            )
            .strip()
            .lower()
        )
        if answer == "q":
            return None
        if answer == "n":
            if page == pages - 1:
                console.print("[dim]Already on the last page.[/]")
            page = min(page + 1, pages - 1)
        elif answer == "p":
            if page == 0:
                console.print("[dim]Already on the first page.[/]")
            page = max(page - 1, 0)
        elif answer.isdigit() and 1 <= int(answer) <= shown:
            return hits[page * size + int(answer) - 1].item
        else:
            console.print("[yellow]Type a number, n, p or q.[/]")


def routes_table(source: Source) -> Table:
    table = Table(title=f"{source.code} · {source.name}", title_justify="left")
    table.add_column("route", style="bold")
    table.add_column("dataset")
    for r in source.routes.values():
        table.add_row(r.name, r.label)
    return table


def sources_tree(sources: list[Source], title: str = "Your sources"):
    """group > source (code, types) > datasets."""
    from rich.tree import Tree

    root = Tree(f"[bold]{title}[/]")
    groups: dict[str, Tree] = {}
    for src in sorted(sources, key=lambda s: (s.group == "", s.group.lower(), s.id)):
        label = src.group or "(no group)"
        if label not in groups:
            groups[label] = root.add(f"[bold magenta]{label}[/]")
        kinds = ", ".join(sorted({src.route_type(r) for r in src.routes.values()}))
        node = groups[label].add(f"[bold]{src.id}[/]  [cyan]{src.code}[/]  [dim]{kinds}[/]")
        for r in src.routes.values():
            title_ = f"  [dim]{r.title}[/]" if r.title and r.title != r.name else ""
            node.add(f"{r.name}{title_}")
    return root


def parse_params(pairs: list[str]) -> dict[str, str]:
    out = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not key:
            raise RetrieveError(f"Expected key=value, got {pair!r}")
        out[key] = value
    return out


def run_search(
    query: str,
    out: Path | None,
    fmt: str,
    yes: bool = False,
    level: int | None = None,
    keep: bool = False,
) -> Path | None:
    check_format(fmt)
    hits = search(query, loader.items(loader.load()))
    if not hits:
        raise RetrieveError(f"No matches for {query!r}. Try a broader word.")
    item = pick(hits)
    return download(item, out, fmt, yes=yes, level=level, keep=keep) if item else None


def run_get(
    code: str,
    route: str | None,
    out: Path | None,
    fmt: str,
    params: dict | None = None,
    yes: bool = False,
    level: int | None = None,
    keep: bool = False,
) -> Path | None:
    check_format(fmt)
    from injester.torrent import magnet

    if magnet.looks_like(code):
        return run_torrent(code, out)
    sources = loader.load()
    source, from_path = loader.resolve(sources, code)
    if source is None:
        group = loader.in_group(sources, code)
        if group:
            console.print(sources_tree(group, f"Your sources in {code.strip('/')}"))
            return None
        raise RetrieveError(f"Unknown source: {code}")
    if route is None and from_path:
        route = from_path
    if route is None:
        console.print(routes_table(source))
        return None
    if route not in source.routes:
        console.print(routes_table(source))
        raise RetrieveError(f"Unknown route: {route}")
    return download(Item(source, source.routes[route]), out, fmt, params, yes, level, keep)


def run_torrent(link: str, out: Path | None) -> Path | None:
    """/get magnet:?… : hand one link to the user's torrent client."""
    import injester.torrent as torrent
    from injester.torrent import magnet

    try:
        torrent.require()
        parsed = magnet.parse(link)
    except (SourceError, magnet.LinkError) as exc:
        raise RetrieveError(str(exc)) from exc
    root = outdir.resolve_root(out, Path.cwd(), ask_out_root)
    folder = root / "torrents" / safe_part(parsed.label, "torrent")
    try:
        _, sent = torrent.send(parsed.text, folder)
    except SourceError as exc:
        raise RetrieveError(str(exc)) from exc
    where = f" → {sent.folder}" if sent.folder else ""
    console.print(
        f"[green]Sent to {sent.client}[/]{escape(where)}  [dim]({escape(parsed.label)})[/]"
    )
    if sent.note:
        console.print(f"[dim]{escape(sent.note)}[/]")
    console.print(f"[dim]{torrent.IP_NOTE} /torrents shows progress.[/]")
    return Path(sent.folder) if sent.folder else None


def torrents_table(clear: bool = False) -> Table | str:
    """What inJester sent, with progress from the client when it can tell."""
    from injester.torrent import clients, config, ledger

    items = ledger.entries()
    if not items:
        return "Nothing sent to a torrent client yet. /get magnet:?… sends one."
    by_client: dict[str, list[str]] = {}
    for e in items:
        by_client.setdefault(e.get("client", ""), []).append(e.get("hash", ""))
    status: dict[str, clients.Status] = {}
    try:
        client = clients.detect(config.client(), config.url())
        for s in client.status([h for h in by_client.get(client.name, []) if h]):
            status[s.hash] = s
    except clients.ClientError:
        pass
    if clear:
        done = {h for h, s in status.items() if s.progress is not None and s.progress >= 1}
        n = ledger.forget(done)
        items = ledger.entries()
        console.print(f"[dim]Cleared {n} finished from this list (your client keeps them).[/]")
    table = Table(title="Sent to your torrent client", title_justify="left")
    for col in ("name", "client", "progress", "size", "speed / eta", "folder"):
        table.add_column(col, justify="right" if col in ("progress", "size") else "left")
    for e in items:
        s = status.get(e.get("hash", ""))
        progress = f"{s.progress:.0%}" if s and s.progress is not None else "[dim]?[/]"
        size = human(s.size) if s and s.size else ""
        speed = ""
        if s and s.speed:
            speed = f"{human(s.speed)}/s"
            if s.eta and s.eta < 8640000:
                speed += f" · {s.eta // 3600}h{s.eta % 3600 // 60:02d}m"
        table.add_row(
            escape(s.name if s and s.name else e.get("name", "")),
            e.get("client", ""),
            progress,
            size,
            speed or (s.state if s else "[dim]see the client[/]"),
            escape(
                (s.folder if s and s.folder else "") or e.get("folder") or "chosen by the client"
            ),
        )
    return table


LEVEL_STYLE = {"ok": "green", "note": "cyan", "warn": "yellow", "bad": "bold red", "dim": "dim"}
LEVEL_MARK = {"ok": "✓", "note": "·", "warn": "!", "bad": "✗", "dim": " "}


def show_report(report) -> None:
    from injester.check import lines

    for n, (level, text) in enumerate(lines(report)):
        style = LEVEL_STYLE[level]
        if n == 0:
            console.print(f"[{style}]{escape(text)}[/]  [dim]{escape(str(report.path))}[/]")
        else:
            console.print(f"  [{style}]{LEVEL_MARK[level]} {escape(text)}[/]")


def find_file(token: str, cwd: Path, target: Path | None) -> Path:
    """A path as typed: absolute, or relative to here, or relative to the output target."""
    p = Path(token.lstrip("@")).expanduser()
    if p.is_absolute():
        return p
    here = cwd / p
    if not here.exists() and target is not None and (target / p).exists():
        return target / p
    return here


def browse_root(out: Path | None, cwd: Path) -> Path:
    """The folder /browse opens: the target, else ./out. Never asks, never creates."""
    choice = outdir.configured(out, cwd)
    if choice.path is None:
        raise RetrieveError(
            "No output target found: no target is set and there is no ./out here. "
            "Set one with /target or /init."
        )
    if not choice.path.is_dir():
        raise RetrieveError(
            f"The output target {choice.path} doesn't exist yet ({choice.origin}): "
            "nothing has been saved there."
        )
    return choice.path


def run_browse(out: Path | None = None, cwd: Path | None = None) -> None:
    import sys

    root = browse_root(out, cwd or Path.cwd())
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise RetrieveError(f"/browse needs an interactive terminal. The target is {root}")
    from injester.ui.browser import browse

    browse(root, cwd or Path.cwd())


def offer_changes(path: Path, cwd: Path, report: bool | None = None) -> Path | None:
    """After a check: if the change history has versions of this file, say so and offer
    a change report (report=None asks; True writes it; False only tells)."""
    from injester import changes, history

    found = changes.summary(path)
    if found is None:
        return None
    console.print(f"[yellow]⚠ This file {escape(found.line())}.[/]")
    if report is None:
        report = ask_yes_no("Do you want a change report?")
    if not report:
        console.print("[dim]A change report lists what was added, removed or edited.[/]")
        return None
    try:
        written = changes.report(path, cwd)
    except (history.HistoryError, OSError) as exc:
        raise RetrieveError(f"Couldn't write the change report: {exc}") from exc
    console.print(f"[green]Change report written[/] {written}")
    return written


def run_check(token: str, out: Path | None = None, report: bool | None = None):
    """Check one file, then offer its change report; returns the check's report."""
    import sys

    from injester.check import check

    path = find_file(token, Path.cwd(), outdir.configured(out, Path.cwd()).path)
    result = check(path)
    show_report(result)
    if report is None and not sys.stdin.isatty():
        report = False  # scripts: never wait for an answer; --report writes it
    offer_changes(path, Path.cwd(), report)
    return result


# ---- Typer commands ---------------------------------------------------------

FormatOpt = typer.Option("csv", "--format", "-f", help="csv or json (more formats in Phase 3).")
OutOpt = typer.Option(None, "--out", "-o", help="Output folder (overrides the project target).")
YesOpt = typer.Option(
    False,
    "--yes",
    "-y",
    help="Don't ask (large downloads, a fetch level above your setting, replacing a saved file).",
)
KeepOpt = typer.Option(
    False, "--keep", "-k", help="Keep files already saved: skip those runs without asking."
)
LevelOpt = typer.Option(
    None, "--level", "-l", min=1, max=5, help="Fetch level for this run, 1 (polite) to 5."
)


def _guard(fn, *args) -> None:
    try:
        fn(*args)
    except RetrieveError as exc:
        console.print(f"[red]{escape(str(exc))}[/]")
        raise typer.Exit(1) from exc


def search_cmd(
    query: list[str] = typer.Argument(..., help="What you're looking for, e.g. gdp"),
    out: Path = OutOpt,
    fmt: str = FormatOpt,
    yes: bool = YesOpt,
    level: int = LevelOpt,
    keep: bool = KeepOpt,
) -> None:
    """Search sources by keyword, pick one, download it."""
    _guard(run_search, " ".join(query), out, fmt, yes, level, keep)


def get_cmd(
    code: str = typer.Argument(..., help="Source code or id, e.g. PA0001"),
    route: str = typer.Argument(None, help="Route name; omit to list routes."),
    out: Path = OutOpt,
    fmt: str = FormatOpt,
    param: list[str] = typer.Option([], "--param", "-p", help="Override a parameter: key=value"),
    yes: bool = YesOpt,
    level: int = LevelOpt,
    keep: bool = KeepOpt,
) -> None:
    """Download a dataset directly by code and route."""
    try:
        params = parse_params(param)
    except RetrieveError as exc:
        raise typer.BadParameter(str(exc)) from exc
    _guard(run_get, code, route, out, fmt, params, yes, level, keep)


def check_cmd(
    path: str = typer.Argument(..., help="The file: absolute, or relative to here or the target"),
    out: Path = OutOpt,
    report: bool = typer.Option(
        None, "--report/--no-report", help="Write the change report without asking (or don't)."
    ),
) -> None:
    """Sanity-check a saved file: empty, damaged, garbled or encrypted? Has it changed?
    Exits 1 when BAD."""
    try:
        verdict = run_check(path, out, report).verdict
    except RetrieveError as exc:
        console.print(f"[red]{escape(str(exc))}[/]")
        raise typer.Exit(1) from exc
    if verdict == "BAD":
        raise typer.Exit(1)


def browse_cmd(out: Path = OutOpt) -> None:
    """Walk the output target with the arrow keys (or h j k l) and check files."""
    _guard(run_browse, out)


# ---- /health ------------------------------------------------------------------------


def health_legend() -> Table:
    table = Table(title="What the health percentages mean", title_justify="left", box=None)
    table.add_column("score", justify="right")
    table.add_column("meaning", style="bold")
    table.add_column("")
    tops = [100] + [floor - 1 for floor, _, _ in health.RANGES[:-1]]
    for (floor, name, text), top in zip(health.RANGES, tops, strict=True):
        table.add_row(f"{floor}–{top}%", name, f"[dim]{text}[/]")
    table.add_row("—", "unknown", "[dim]never fetched or checked on this machine[/]")
    return table


def _recent(sc) -> str:
    marks = {"ok": "[green]●[/]", "empty": "[yellow]○[/]", "corrupt": "[red]✗[/]"}
    marks |= {"error": "[red]●[/]", "gone": "[bold red]⊘[/]"}
    return "".join(marks.get(r[1], "?") for r in sc.outcomes[-10:])


def run_health(what: str = "", ping: bool = False) -> None:
    """Scores of every source you've used, or of one source; ping re-tests it."""
    sources = loader.load()
    if what:
        src, route = loader.resolve(sources, what)
        if src is None:
            raise RetrieveError(f"Unknown source: {what}")
        items = [Item(src, r) for r in src.routes.values() if route in (None, r.name)]
        if not items:
            raise RetrieveError(f"Unknown route: {route}")
        if ping:
            with console.status(f"Checking {len(items)} route(s)…"):
                results = health.ping(items)
            skipped = [i.route.name for i in items if results.get(health.key(i)) is None]
            if skipped:
                console.print(
                    f"[dim]Not checked (needs your values, refused, or not a web link): "
                    f"{', '.join(skipped)}[/]"
                )
    else:
        if ping:
            raise RetrieveError("Name the source to check: /health ping <source>")
        items = loader.items(sources)
    known = health.scores()
    table = Table(title="Integrity scores (this machine)", title_justify="left")
    for col, just in (("code", "left"), ("dataset", "left"), ("health", "right")):
        table.add_column(col, justify=just)
    table.add_column("last outcomes, oldest first")
    shown_any = False
    for item in items:
        sc = known.get(health.key(item))
        if sc is None and not what:
            continue
        shown_any = True
        table.add_row(
            item.ref,
            escape(item.path),
            f"[{health.style(sc)}]{health.shown(sc)}[/]",
            _recent(sc) if sc else "[dim]nothing yet[/]",
        )
    if not what:  # one-off runs (/gsheets, /kaggle) and removed sources: by what was fetched
        listed = {health.key(i) for i in items}
        for k, sc in sorted(known.items()):
            if k not in listed:
                shown_any = True
                table.add_row(
                    "—", escape(k), f"[{health.style(sc)}]{health.shown(sc)}[/]", _recent(sc)
                )
    if shown_any:
        console.print(table)
        console.print("[dim]● ok  ○ empty  ✗ corrupt  [red]●[/] error  ⊘ gone (404/410)[/]")
    else:
        console.print("[dim]No scores yet: they start with your first /get, /add or /import.[/]")
    if not what:
        console.print(health_legend())


def health_cmd(
    what: str = typer.Argument("", help="A source or route; empty for all you've used"),
    ping: bool = typer.Option(False, "--ping", help="Re-test the source now (one light request)"),
) -> None:
    """Integrity scores: how often each source answered with usable data."""
    _guard(run_health, what, ping)
