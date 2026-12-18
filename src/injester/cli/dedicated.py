"""/gsheets, /kaggle, /huggingface, /publicapis and /openbb: one command each, without
adding a source first.

Both run through the same pipeline as /get (duplicate handling, change history,
integrity scores). With --save they also become one of your sources.
"""

from __future__ import annotations

from pathlib import Path

import typer
from rich.markup import escape
from rich.prompt import Prompt
from rich.table import Table

from injester.catalog import user_sources
from injester.catalog.models import Item, Route, Source, safe_part
from injester.cli.retrieve import (
    FormatOpt,
    KeepOpt,
    OutOpt,
    RetrieveError,
    YesOpt,
    console,
    download,
)
from injester.sources.common import SourceError


def _numbers(answer: str, count: int) -> list[int] | None:
    """'1,3' -> [0, 2]; None when the answer isn't a list of numbers in range."""
    try:
        picked = [int(x) - 1 for x in answer.replace(" ", "").split(",") if x]
    except ValueError:
        return None
    if not picked or any(not 0 <= n < count for n in picked):
        return None
    return list(dict.fromkeys(picked))


def _save(place: str, default_sid: str, default_route: str, source: dict, route: dict) -> Item:
    """Add the run as one of your sources and return it as an item."""
    from injester.cli.add import name_slug, parse_place

    group, sid, rname = parse_place(place, name_slug(default_sid), name_slug(default_route))
    ids, _ = user_sources.existing_ids_and_codes()
    try:
        if sid in ids:
            code = user_sources.add_route(sid, rname, {"type": source["type"], **route})
        else:
            body = {**source, **({"group": group} if group else {})}
            code = user_sources.append(sid, body, {rname: route})
    except ValueError as exc:
        raise RetrieveError(str(exc)) from exc
    saved = next(s for s in user_sources.load().sources if s.id == sid)
    console.print(f"[green]Saved[/] as [bold]{code}[/]: /get {saved.path}/{rname} runs it again.")
    return Item(saved, saved.routes[rname])


# ---- /gsheets ------------------------------------------------------------------------


def choose_tabs(tabs, wanted: str | None, link_gid: str | None, yes: bool) -> str:
    """The route's `tab` value: gids separated by commas, or "all"."""
    from injester.sources import gsheets

    if wanted:
        try:
            return ",".join(t.gid for t in gsheets.pick(tabs, wanted, link_gid))
        except SourceError as exc:
            raise RetrieveError(str(exc)) from exc
    if link_gid is not None:
        return link_gid
    if len(tabs) == 1 or yes:
        return "all"
    while True:
        answer = Prompt.ask("Which tabs? [dim](all, or numbers like 1,3)[/]", default="all").strip()
        if answer.lower() in ("all", "a", ""):
            return "all"
        picked = _numbers(answer, len(tabs))
        if picked is not None:
            return ",".join(tabs[n].gid for n in picked)
        console.print("[yellow]Type all, or numbers from the list.[/]")


def run_gsheets(
    link: str,
    tab: str | None = None,
    out: Path | None = None,
    fmt: str = "csv",
    yes: bool = False,
    keep: bool = False,
    save: str | None = None,
) -> Path | None:
    from injester import settings
    from injester.net import Fetcher
    from injester.sources import gsheets

    try:
        sheet = gsheets.parse(link)
        with Fetcher(settings.fetch_level()) as net, console.status("Reading the sheet…"):
            title, tabs = gsheets.tabs(sheet, net)
    except SourceError as exc:
        raise RetrieveError(str(exc)) from exc
    table = Table(title=f"“{escape(title)}”", title_justify="left", box=None)
    for col in ("#", "tab", "gid"):
        table.add_column(col, style="dim" if col == "gid" else "")
    for n, t in enumerate(tabs, start=1):
        mark = " [green]← in the link[/]" if t.gid == sheet.gid else ""
        table.add_row(str(n), escape(t.name) + mark, t.gid)
    console.print(table)
    chosen = choose_tabs(tabs, tab, sheet.gid, yes)
    url = link.strip() if gsheets.is_sheet(link) else f"{gsheets.BASE}/{sheet.id}/edit"
    names = [t.name for t in tabs if chosen == "all" or t.gid in chosen.split(",")]
    rname = safe_part(names[0] if len(names) == 1 else "tabs", "sheet")
    route = {"url": url, "tab": chosen}
    if save:
        item = _save(save, title, rname, {"type": "gsheets", "name": title}, route)
    else:
        r = Route(name=rname, title=title, url=url, tab=chosen)
        src = Source(
            code="gsheets",
            id=safe_part(title, "sheet"),
            name=title,
            type="gsheets",
            routes={rname: r},
        )
        item = Item(src, r)
    return download(item, out, fmt, None, yes, None, keep)


def gsheets_cmd(
    link: str = typer.Argument(..., help="A Google Sheets link (or its id)"),
    tab: str = typer.Option(
        None, "--tab", "-t", help="A tab name or gid, several with commas, or all"
    ),
    save: str = typer.Option(
        None, "--save", help="Also keep it as one of your sources: group/source/name"
    ),
    out: Path = OutOpt,
    fmt: str = FormatOpt,
    yes: bool = YesOpt,
    keep: bool = KeepOpt,
) -> None:
    """Download a public Google Sheet: each tab becomes a CSV."""
    try:
        run_gsheets(link, tab, out, fmt, yes, keep, save)
    except RetrieveError as exc:
        console.print(f"[red]{escape(str(exc))}[/]")
        raise typer.Exit(1) from exc


# ---- /kaggle ------------------------------------------------------------------------


def _kaggle_item(ref: str, file: str | None, save: str | None) -> Item:
    owner, slug = ref.split("/", 1)
    route = {"dataset": ref, **({"file": file} if file else {})}
    if save:
        return _save(save, slug, file or slug, {"type": "kaggle", "name": slug}, route)
    rname = safe_part(slug, "dataset")
    r = Route(name=rname, title=slug, dataset=ref, file=file)
    src = Source(
        code="kaggle",
        id=safe_part(f"{owner}-{slug}", "dataset"),
        name=f"Kaggle · {ref}",
        type="kaggle",
        routes={rname: r},
    )
    return Item(src, r)


def results_table(results: list[dict]) -> Table:
    from injester import health
    from injester.sources.files import human

    known = health.scores()
    table = Table(title="Kaggle datasets", title_justify="left")
    for col, just in (
        ("#", "right"),
        ("dataset", "left"),
        ("title", "left"),
        ("size", "right"),
        ("downloads", "right"),
        ("updated", "left"),
        ("license", "left"),
        ("health", "right"),
    ):
        table.add_column(col, justify=just, style="dim" if col in ("license", "updated") else "")
    for n, d in enumerate(results, start=1):
        sc = known.get(f"kaggle:{d['ref'].lower()}")
        table.add_row(
            str(n),
            escape(d["ref"]),
            escape(d["title"][:50]),
            human(d["bytes"]),
            f"{d['downloads']:,}",
            d["updated"],
            escape(d["license"][:24]),
            f"[{health.style(sc)}]{health.shown(sc)}[/]",
        )
    return table


def run_kaggle(
    text: str,
    file: str | None = None,
    out: Path | None = None,
    fmt: str = "csv",
    yes: bool = False,
    keep: bool = False,
    save: str | None = None,
) -> Path | None:
    """A dataset (owner/slug or link) downloads; words search Kaggle and you pick one."""
    from injester import settings
    from injester.net import Fetcher
    from injester.sources import kaggle

    if kaggle.looks_like_dataset(text):
        try:
            ref = kaggle.handle(text)
        except SourceError as exc:
            raise RetrieveError(str(exc)) from exc
        return download(_kaggle_item(ref, file, save), out, fmt, None, yes, None, keep)
    page = 1
    while True:
        try:
            with Fetcher(settings.fetch_level()) as net, console.status("Searching Kaggle…"):
                results = kaggle.search(text, net, page)
        except SourceError as exc:
            raise RetrieveError(str(exc)) from exc
        if not results:
            raise RetrieveError(
                f"Kaggle has no datasets for {text!r}" + (" on this page." if page > 1 else ".")
            )
        console.print(results_table(results))
        if yes:
            console.print("[dim]Run one with /kaggle <owner/slug>.[/]")
            return None
        answer = (
            Prompt.ask(
                "Download which? [dim](a number, n for the next page, Enter to stop)[/]", default=""
            )
            .strip()
            .lower()
        )
        if not answer:
            return None
        if answer == "n":
            page += 1
            continue
        picked = _numbers(answer, len(results))
        if picked is None or len(picked) != 1:
            console.print("[yellow]Type one number from the list.[/]")
            continue
        ref = results[picked[0]]["ref"]
        return download(_kaggle_item(ref, file, save), out, fmt, None, yes, None, keep)


def kaggle_cmd(
    what: list[str] = typer.Argument(..., help="owner/slug, a kaggle.com link, or search words"),
    file: str = typer.Option(None, "--file", help="Keep only this file of the dataset"),
    save: str = typer.Option(
        None, "--save", help="Also keep it as one of your sources: group/source/name"
    ),
    out: Path = OutOpt,
    fmt: str = FormatOpt,
    yes: bool = YesOpt,
    keep: bool = KeepOpt,
) -> None:
    """Search Kaggle, or download a Kaggle dataset."""
    try:
        run_kaggle(" ".join(what), file, out, fmt, yes, keep, save)
    except RetrieveError as exc:
        console.print(f"[red]{escape(str(exc))}[/]")
        raise typer.Exit(1) from exc


# ---- /huggingface --------------------------------------------------------------------


def _hf_item(ref: str, file: str | None, save: str | None) -> Item:
    owner, name = ref.split("/", 1)
    route = {"dataset": ref, **({"file": file} if file else {})}
    if save:
        return _save(save, name, file or name, {"type": "huggingface", "name": name}, route)
    rname = safe_part(name, "dataset")
    r = Route(name=rname, title=name, dataset=ref, file=file)
    src = Source(
        code="huggingface",
        id=safe_part(f"{owner}-{name}", "dataset"),
        name=f"Hugging Face · {ref}",
        type="huggingface",
        routes={rname: r},
    )
    return Item(src, r)


def hf_table(results: list[dict]) -> Table:
    from injester import health

    known = health.scores()
    table = Table(title="Hugging Face datasets", title_justify="left")
    for col, just in (
        ("#", "right"),
        ("dataset", "left"),
        ("about", "left"),
        ("rows", "left"),
        ("downloads", "right"),
        ("likes", "right"),
        ("updated", "left"),
        ("license", "left"),
        ("health", "right"),
    ):
        table.add_column(
            col, justify=just, style="dim" if col in ("license", "updated", "rows") else ""
        )
    for n, d in enumerate(results, start=1):
        sc = known.get(f"huggingface:{d['ref'].lower()}")
        ref = escape(d["ref"]) + (" [yellow]🔒[/]" if d.get("gated") else "")
        table.add_row(
            str(n),
            ref,
            escape(d["title"][:40]),
            escape(d["rows"]),
            f"{d['downloads']:,}",
            f"{d['likes']:,}",
            d["updated"],
            escape(d["license"][:20]),
            f"[{health.style(sc)}]{health.shown(sc)}[/]",
        )
    return table


def run_huggingface(
    text: str,
    file: str | None = None,
    out: Path | None = None,
    fmt: str = "csv",
    yes: bool = False,
    keep: bool = False,
    save: str | None = None,
) -> Path | None:
    """A dataset (owner/name or link) downloads; words search the Hub and you pick one."""
    from injester import settings
    from injester.net import Fetcher
    from injester.sources import huggingface

    if huggingface.looks_like_dataset(text):
        try:
            ref = huggingface.handle(text)
        except SourceError as exc:
            raise RetrieveError(str(exc)) from exc
        return download(_hf_item(ref, file, save), out, fmt, None, yes, None, keep)
    page_url: str | None = None
    page = 1
    while True:
        try:
            with Fetcher(settings.fetch_level()) as net, console.status("Searching Hugging Face…"):
                results, next_url = huggingface.search(text, net, page_url)
        except SourceError as exc:
            raise RetrieveError(str(exc)) from exc
        if not results:
            raise RetrieveError(
                f"Hugging Face has no datasets for {text!r}"
                + (" on this page." if page > 1 else ".")
            )
        console.print(hf_table(results))
        if any(d.get("gated") for d in results):
            console.print("[dim]🔒 gated: accept its terms on huggingface.co and set HF_TOKEN.[/]")
        if yes:
            console.print("[dim]Run one with /huggingface <owner/name>.[/]")
            return None
        more = ", n for the next page" if next_url else ""
        answer = (
            Prompt.ask(f"Download which? [dim](a number{more}, Enter to stop)[/]", default="")
            .strip()
            .lower()
        )
        if not answer:
            return None
        if answer == "n":
            if not next_url:
                console.print("[yellow]That was the last page.[/]")
                continue
            page_url, page = next_url, page + 1
            continue
        picked = _numbers(answer, len(results))
        if picked is None or len(picked) != 1:
            console.print("[yellow]Type one number from the list.[/]")
            continue
        ref = results[picked[0]]["ref"]
        return download(_hf_item(ref, file, save), out, fmt, None, yes, None, keep)


def huggingface_cmd(
    what: list[str] = typer.Argument(
        ..., help="owner/name, a huggingface.co/datasets link, or search words"
    ),
    file: str = typer.Option(None, "--file", help="Keep only this file of the dataset"),
    save: str = typer.Option(
        None, "--save", help="Also keep it as one of your sources: group/source/name"
    ),
    out: Path = OutOpt,
    fmt: str = FormatOpt,
    yes: bool = YesOpt,
    keep: bool = KeepOpt,
) -> None:
    """Search Hugging Face, or download a Hugging Face dataset."""
    try:
        run_huggingface(" ".join(what), file, out, fmt, yes, keep, save)
    except RetrieveError as exc:
        console.print(f"[red]{escape(str(exc))}[/]")
        raise typer.Exit(1) from exc


# ---- /publicapis --------------------------------------------------------------------

PUBLICAPIS_CODE = "PA0029"
PUBLICAPIS_PAGE = 10


def _publicapis_item(route: str) -> Item:
    from injester.catalog import loader

    src = loader.find(loader.load(), PUBLICAPIS_CODE)
    if src is None or route not in src.routes:
        raise RetrieveError(f"The catalog has no {PUBLICAPIS_CODE} {route}; update inJester.")
    return Item(src, src.routes[route])


def publicapis_table(rows: list[dict], start: int, total: int, title: str) -> Table:
    console.print(f"{title} · {start + 1}-{start + len(rows)} of {total:,}")
    table = Table()
    for col, just in (
        ("#", "right"),
        ("API", "left"),
        ("category", "left"),
        ("auth", "left"),
        ("https", "left"),
        ("cors", "left"),
        ("description", "left"),
    ):
        wrap = {"no_wrap": True, "overflow": "ellipsis"} if col == "description" else {}
        table.add_column(col, justify=just, style="dim" if col in ("https", "cors") else "", **wrap)
    for n, r in enumerate(rows, start=start + 1):
        auth = "[green]none[/]" if r["auth"] == "none" else escape(r["auth"])
        table.add_row(
            str(n),
            escape(r["name"]),
            escape(r["category"]),
            auth,
            r["https"],
            r["cors"],
            escape(r["description"][:70]),
        )
    return table


def _publicapis_details(r: dict) -> None:
    from rich.panel import Panel

    auth = "none: call it right away" if r["auth"] == "none" else f"{r['auth']} (a key or sign-in)"
    body = (
        f"{escape(r['description'])}\n\n"
        f"[dim]category[/] {escape(r['category'])}\n"
        f"[dim]auth[/]     {escape(auth)}\n"
        f"[dim]https[/]    {r['https']}    [dim]cors[/] {r['cors']}\n"
        f"[dim]link[/]     [link={r['url']}]{escape(r['url'])}[/]"
    )
    console.print(Panel(body, title=escape(r["name"]), title_align="left", expand=False))
    console.print(
        "[dim]The link is the API's home or docs page. When you have one of its endpoints:[/]\n"
        f"  /add <endpoint url> --to apis/{safe_part(r['name'].lower())}/<dataset>"
        + (
            "\n[dim]It needs a key: /add asks for it (docs/keys.md).[/]"
            if r["auth"] != "none"
            else ""
        )
    )


def run_publicapis(
    text: str = "",
    free: bool = False,
    out: Path | None = None,
    fmt: str = "csv",
    yes: bool = False,
    keep: bool = False,
) -> Path | None:
    """Words search the public-apis list (live from GitHub); no words lists its categories.
    Pick a number for an API's details, or save the results as a table."""
    from injester import settings
    from injester.net import Fetcher
    from injester.sources import publicapis

    try:
        with Fetcher(settings.fetch_level()) as net, console.status("Reading public-apis…"):
            rows = publicapis.load(net)
    except SourceError as exc:
        raise RetrieveError(str(exc)) from exc
    if not text.strip():
        console.print(
            f"[bold]public-apis[/]: {len(rows):,} APIs in "
            f"{len(publicapis.categories(rows))} categories"
        )
        table = Table()
        table.add_column("category")
        table.add_column("APIs", justify="right")
        for cat, n in publicapis.categories(rows):
            table.add_row(escape(cat), str(n))
        console.print(table)
        console.print(
            "[dim]Search with /publicapis <words> (a category name works too), "
            "or save everything with /get PA0029 all.[/]"
        )
        return None
    hits = publicapis.select(rows, query=text, auth="none" if free else None)
    if not hits:
        raise RetrieveError(
            f"public-apis has no {'keyless ' if free else ''}APIs for {text!r}. "
            "/publicapis with no words lists the categories."
        )
    title = f"[bold]public-apis[/]: {escape(repr(text))}" + (" (no key needed)" if free else "")
    start = 0
    while True:
        page = hits[start : start + PUBLICAPIS_PAGE]
        console.print(publicapis_table(page, start, len(hits), title))
        if yes:
            console.print("[dim]Save these with /get PA0029 search query=<words>.[/]")
            return None
        more = start + PUBLICAPIS_PAGE < len(hits)
        answer = (
            Prompt.ask(
                "[dim]A number for details"
                + (", n for the next page" if more else "")
                + (", p for the previous" if start else "")
                + f", s to save all {len(hits):,} as a table, Enter to stop[/]",
                default="",
            )
            .strip()
            .lower()
        )
        if not answer:
            return None
        if answer == "n" and more:
            start += PUBLICAPIS_PAGE
            continue
        if answer == "p" and start:
            start -= PUBLICAPIS_PAGE
            continue
        if answer == "s":
            item = _publicapis_item("search")
            params = {"query": text, **({"auth": "none"} if free else {})}
            return download(item, out, fmt, params, yes, None, keep)
        picked = _numbers(answer, len(hits))
        if picked is None or len(picked) != 1:
            console.print("[yellow]Type one number from the list, n, p or s.[/]")
            continue
        _publicapis_details(hits[picked[0]])


def publicapis_cmd(
    what: list[str] = typer.Argument(None, help="Search words; none lists the categories"),
    free: bool = typer.Option(False, "--free", help="Only APIs that need no key"),
    out: Path = OutOpt,
    fmt: str = FormatOpt,
    yes: bool = YesOpt,
    keep: bool = KeepOpt,
) -> None:
    """Search the public-apis list of 2,500+ free APIs by keyword."""
    try:
        run_publicapis(" ".join(what or []), free, out, fmt, yes, keep)
    except RetrieveError as exc:
        console.print(f"[red]{escape(str(exc))}[/]")
        raise typer.Exit(1) from exc


# ---- /openbb (add-on) ------------------------------------------------------------------


def _openbb_item(command: str, params: dict, save: str | None) -> Item:
    last = command.rsplit(".", 1)[-1]
    if save:
        route = {"command": command, **({"params": params} if params else {})}
        return _save(save, "openbb", last, {"type": "openbb", "name": "OpenBB"}, route)
    rname = safe_part(last, "data")
    r = Route(name=rname, title=command, command=command)
    src = Source(
        code="openbb",
        id=safe_part(command.replace(".", "-"), "command"),
        name=f"OpenBB · {command}",
        type="openbb",
        routes={rname: r},
    )
    return Item(src, r)


def openbb_table(rows: list[tuple[str, list[str]]], title: str) -> Table:
    table = Table(title=title, title_justify="left")
    table.add_column("#", justify="right")
    table.add_column("command")
    table.add_column("providers", style="dim")
    for n, (cmd, providers) in enumerate(rows, start=1):
        table.add_row(str(n), escape(cmd), escape(", ".join(providers)))
    return table


def _providers_table(found: dict[str, list[str]]) -> Table:
    count: dict[str, int] = {}
    for cmd in found:
        top = cmd.split(".", 1)[0]
        count[top] = count.get(top, 0) + 1
    table = Table(title=f"OpenBB: {len(found):,} commands", title_justify="left")
    table.add_column("group")
    table.add_column("commands", justify="right")
    for top, n in sorted(count.items()):
        table.add_row(escape(top), str(n))
    return table


def run_openbb(
    words: list[str],
    params: dict | None = None,
    out: Path | None = None,
    fmt: str = "csv",
    yes: bool = False,
    keep: bool = False,
    save: str | None = None,
) -> Path | None:
    """No words: OpenBB's command groups. A command (oecd.gdp_nominal): run it and save rows.
    Other words: find commands and pick one."""
    from injester import openbb_addon
    from injester.cli.retrieve import parse_params

    params = dict(params or {})
    params.update(parse_params([w for w in words if "=" in w]))
    words = [w for w in words if "=" not in w]
    try:
        openbb_addon.require()
        if len(words) == 1 and openbb_addon.valid(words[0]):
            item = _openbb_item(words[0], params, save)
            return download(item, out, fmt, None if save else params, yes, None, keep)
        with console.status("Asking OpenBB for its commands…"):
            found = openbb_addon.commands()
    except SourceError as exc:
        raise RetrieveError(str(exc)) from exc
    if not words:
        console.print(_providers_table(found))
        console.print("[dim]/openbb <words> finds a command, e.g. /openbb treasury rates[/]")
        return None
    hits = openbb_addon.search(found, " ".join(words))
    if not hits:
        raise RetrieveError(f"OpenBB has no command matching {' '.join(words)!r}.")
    shown = hits[:50]
    more = f" (first 50 of {len(hits)})" if len(hits) > 50 else ""
    console.print(openbb_table(shown, f"OpenBB commands{more}"))
    if yes:
        console.print("[dim]Run one with /openbb <command> key=value…[/]")
        return None
    while True:
        answer = Prompt.ask("Run which? [dim](a number, Enter to stop)[/]", default="").strip()
        if not answer:
            return None
        picked = _numbers(answer, len(shown))
        if picked is not None and len(picked) == 1:
            break
        console.print("[yellow]Type one number from the list.[/]")
    command = shown[picked[0]][0]
    extra = Prompt.ask(
        f"Options for {command} [dim](key=value …, e.g. start_date=2024-01-01; Enter for none)[/]",
        default="",
    )
    params.update(parse_params(extra.split()))
    item = _openbb_item(command, params, save)
    return download(item, out, fmt, None if save else params, yes, None, keep)


def openbb_cmd(
    words: list[str] = typer.Argument(
        None, help="A command (oecd.gdp_nominal), words to find one, or nothing for the list"
    ),
    param: list[str] = typer.Option(None, "--param", "-p", help="An option: key=value"),
    save: str = typer.Option(
        None, "--save", help="Also keep it as one of your sources: group/source/name"
    ),
    out: Path = OutOpt,
    fmt: str = FormatOpt,
    yes: bool = YesOpt,
    keep: bool = KeepOpt,
) -> None:
    """Run an OpenBB command and save its rows (add-on: injester setup openbb)."""
    from injester.cli.retrieve import parse_params

    try:
        run_openbb(words or [], parse_params(param or []), out, fmt, yes, keep, save)
    except RetrieveError as exc:
        console.print(f"[red]{escape(str(exc))}[/]")
        raise typer.Exit(1) from exc
