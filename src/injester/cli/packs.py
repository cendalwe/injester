"""export, verify, import and discover: share sources as `*.injester.toml` packs."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.markup import escape

from injester.cli.retrieve import RetrieveError, console
from injester.packs.verify import SUFFIX


def ping_sources(sources) -> None:
    """One light request per route of new sources, to start their integrity scores."""
    from injester import health
    from injester.catalog.models import Item

    items = [Item(s, r) for s in sources for r in s.routes.values()]
    if not items:
        return
    with console.status(f"Checking {len(items)} route(s)…"):
        results = health.ping(items)
    counts: dict[str, int] = {}
    for outcome in results.values():
        name = outcome or "not checked"
        counts[name] = counts.get(name, 0) + 1
    summary = ", ".join(f"{n} {k}" for k, n in counts.items())
    console.print(f"[dim]Checked: {summary}. /health shows the scores.[/]")


def show_errors(name: str, errors: list[str]) -> None:
    console.print(
        f"[red]Couldn't validate {escape(name)}, so nothing was imported. "
        "Please fix it and try again.[/]"
    )
    for e in errors:
        console.print(f"  [red]✗[/] {escape(e)}")


# ---- export ------------------------------------------------------------------------


def run_export(
    what: str,
    out: Path | None = None,
    name: str = "",
    author: str = "",
    description: str = "",
    homepage: str = "",
    force: bool = False,
) -> Path:
    from injester.packs import export

    header = export.Header(
        name=name or export.default_name(what),
        description=description,
        author=author,
        homepage=homepage,
    )
    try:
        path, count = export.export(what, out, header, force)
    except export.ExportError as exc:
        raise RetrieveError(str(exc)) from exc
    console.print(f"[green]Exported[/] {count} source(s) → {path}")
    console.print(
        "[dim]Keys stay in your .env; only key_env names are in the pack. "
        "Set has_license and license in it before you share it.[/]"
    )
    return path


def export_cmd(
    what: str = typer.Argument(..., help="A group (USA), a source (USA/bls or U0001), or all"),
    out: Path = typer.Option(None, "--out", "-o", help=f"File to write (ends in {SUFFIX})"),
    name: str = typer.Option("", "--name", help="The pack's name"),
    author: str = typer.Option("", "--author", help="Who made it"),
    description: str = typer.Option("", "--description", help="One line about it"),
    homepage: str = typer.Option("", "--homepage", help="Where it lives, e.g. a repo URL"),
    force: bool = typer.Option(False, "--force", help="Replace the file if it exists"),
) -> None:
    """Write your sources as a shareable pack (no codes, no keys)."""
    try:
        run_export(what, out, name, author, description, homepage, force)
    except RetrieveError as exc:
        console.print(f"[red]{escape(str(exc))}[/]")
        raise typer.Exit(1) from exc


# ---- verify ------------------------------------------------------------------------


def run_verify(file: Path) -> bool:
    from injester.packs.verify import load, verify

    try:
        data = file.read_bytes()
    except OSError as exc:
        raise RetrieveError(f"Can't read {file}: {exc.strerror or exc}") from exc
    errors = verify(data)
    if errors:
        console.print(f"[red]✗ {escape(file.name)} isn't a valid pack[/]")
        for e in errors:
            console.print(f"  [red]✗[/] {escape(e)}")
        return False
    from injester.packs.verify import license_status

    pack = load(data)
    n = len(pack["sources"])
    console.print(f"[green]✓ {escape(file.name)} is a valid pack[/]  [dim]{n} source(s)[/]")
    console.print(f"  [dim]{escape(license_status(pack))}[/]")
    if not file.name.endswith(SUFFIX):
        console.print(f"  [yellow]! name it <name>{SUFFIX} so inJester finds it in a repo[/]")
    return True


def verify_cmd(file: Path = typer.Argument(..., help=f"A {SUFFIX} pack")) -> None:
    """Check a pack the way import will, before you publish it. Exits 1 when invalid."""
    try:
        ok = run_verify(file)
    except RetrieveError as exc:
        console.print(f"[red]{escape(str(exc))}[/]")
        raise typer.Exit(1) from exc
    if not ok:
        raise typer.Exit(1)


# ---- import ------------------------------------------------------------------------


def _valid(founds) -> list:
    """The verified packs, as (found, parsed); every invalid one is explained."""
    from injester.packs.verify import load, verify

    ok = []
    for f in founds:
        errors = verify(f.data)
        if errors:
            show_errors(f.display, errors)
        else:
            ok.append((f, load(f.data)))
    return ok


def preview_table(pack: dict, setting: int):
    from rich.table import Table

    from injester.packs import importer

    table = Table(box=None, padding=(0, 2), header_style="dim")
    for col in ("#", "source", "type", "routes", "hosts", "level", "keys"):
        table.add_column(col)
    for n, (sid, s) in enumerate(pack["sources"].items(), start=1):
        r = importer.row(sid, s)
        level = "" if r.level is None else str(r.level)
        if r.level and r.level > setting:
            level = f"[bold yellow]{r.level} ↑[/]"
        name = escape(sid) + (f" [dim]{escape(r.name)}[/]" if r.name != sid else "")
        table.add_row(
            str(n),
            name,
            r.kind,
            str(r.routes),
            escape(", ".join(r.hosts)),
            level,
            escape(", ".join(r.keys)),
        )
    return table


def _pick(names: list[str], question: str, yes: bool) -> list[str]:
    """Numbers like 1,3 or 'all' (Enter) or 'none'."""
    from rich.prompt import Prompt

    if yes or len(names) == 1 and question.startswith("Import which"):
        return names
    while True:
        answer = Prompt.ask(f"{question} [dim](all, none, or numbers like 1,3)[/]", default="all")
        a = answer.strip().lower()
        if a in ("all", "a", ""):
            return names
        if a in ("none", "n"):
            return []
        try:
            picked = [names[int(x) - 1] for x in a.replace(" ", "").split(",") if x]
        except (ValueError, IndexError):
            console.print("[yellow]Type all, none, or numbers from the list.[/]")
            continue
        return list(dict.fromkeys(picked))


def run_import(
    text: str,
    to: str | None = None,
    only: list[str] | None = None,
    yes: bool = False,
    cwd: Path | None = None,
) -> list[str]:
    """Preview, choose and merge. Returns the local ids written."""
    from rich.prompt import Prompt

    from injester import settings
    from injester.catalog import user_sources
    from injester.cli.retrieve import ask_yes_no
    from injester.packs import importer, remote
    from injester.packs.verify import license_status

    try:
        spec = remote.parse_spec(text, cwd)
        founds = remote.fetch(spec)
    except remote.RemoteError as exc:
        raise RetrieveError(str(exc)) from exc
    packs = _valid(founds)
    if not packs:
        raise RetrieveError("Nothing was imported.")
    if len(packs) > 1:
        console.print(f"[bold]{len(packs)} packs[/] in {escape(text)}:")
        for n, (f, p) in enumerate(packs, start=1):
            console.print(
                f"  {n}  {escape(f.origin.get('path') or f.display)}  "
                f"[dim]{escape(p.get('name', ''))}, {len(p['sources'])} source(s)[/]"
            )
        labels = [str(n) for n in range(1, len(packs) + 1)]
        chosen = set(_pick(labels, "Import from which packs?", yes))
        packs = [pk for n, pk in enumerate(packs, start=1) if str(n) in chosen]
    setting = settings.fetch_level()
    written: list[str] = []
    for found, pack in packs:
        console.print(
            f"\n[bold]{escape(pack.get('name', found.display))}[/]"
            + (f" by {escape(pack['author'])}" if pack.get("author") else "")
            + f"  [dim]{escape(remote.describe(found.origin))}[/]"
        )
        if pack.get("description"):
            console.print(f"[dim]{escape(pack['description'])}[/]")
        console.print(f"[dim]{escape(license_status(pack))}[/]")
        console.print(preview_table(pack, setting))
        sids = list(pack["sources"])
        if only:
            sids = [s for s in sids if s in only]
        else:
            sids = _pick(sids, "Import which sources?", yes)
        if not sids:
            console.print("[dim]Nothing chosen from this pack.[/]")
            continue
        group = (
            to
            if to is not None
            else (
                f"community/{spec.owner}"
                if yes
                else Prompt.ask("Put them under which group?", default=f"community/{spec.owner}")
            )
        )
        high = [s for s in sids if (importer.row(s, pack["sources"][s]).level or 0) > setting]
        if high and not yes:
            console.print(
                f"[yellow]{', '.join(high)} ask(s) for a fetch level above your setting "
                f"({setting}). It will be used without asking each run.[/]"
            )
            if not ask_yes_no("Import them anyway?"):
                sids = [s for s in sids if s not in high]
        taken = set(user_sources.raw_sources())
        for sid in sids:
            source = pack["sources"][sid]
            local_id, code = sid, None
            if sid in taken:
                existing = user_sources.raw_sources()[sid]
                action = (
                    "rename"
                    if yes
                    else Prompt.ask(
                        f"You already have a source {sid!r}. Skip, rename, or replace it?",
                        choices=["skip", "rename", "replace"],
                        default="rename",
                    )
                )
                if action == "skip":
                    continue
                if action == "rename":
                    local_id = importer.free_id(sid, taken)
                else:
                    code = existing.get("code")
                    user_sources.remove(sid)
            origin = {**found.origin, "id": sid}
            try:
                code = importer.write(
                    local_id,
                    source,
                    importer.target_group(group, source.get("group", "")),
                    origin,
                    code=code,
                )
            except ValueError as exc:
                raise RetrieveError(f"Couldn't add {local_id}: {exc}") from exc
            taken.add(local_id)
            written.append(local_id)
            where = importer.target_group(group, source.get("group", ""))
            shown = f"{where}/{local_id}" if where else local_id
            console.print(f"[green]Imported[/] {escape(shown)}  [dim]{code}[/]")
    if written:
        new = [src for src in user_sources.load().sources if src.id in written]
        ping_sources(new)
        console.print("[dim]Run them with /get <group/source/route>; /sources shows the tree.[/]")
    return written


def run_update(selector: str = "", every: bool = False, yes: bool = False) -> int:
    """injester import --update <source|group>  or  --update -a. Returns how many changed."""
    from rich.prompt import Prompt

    from injester.cli.retrieve import ask_yes_no
    from injester.packs import importer, remote
    from injester.packs.verify import load, verify

    if not every and not selector:
        raise RetrieveError("Name a source or group to update, or use -a for every import.")
    mine = importer.imported("" if every else selector)
    if not mine:
        what = "imported sources" if every else f"imported sources matching {selector!r}"
        raise RetrieveError(f"No {what}. Only sources added with injester import have an origin.")
    by_origin: dict[tuple, list[str]] = {}
    for sid, s in mine.items():
        o = s["origin"]
        key = (o.get("kind"), o.get("repo") or o.get("url") or o.get("path"), o.get("ref", ""))
        by_origin.setdefault(key, []).append(sid)
    changed = 0
    for sids in by_origin.values():
        origin = mine[sids[0]]["origin"]
        console.print(f"\n[bold]{escape(remote.describe({**origin, 'commit': ''}))}[/]")
        try:
            spec = remote.spec_of(origin)
            if spec.kind in ("github", "git"):
                wanted = {mine[sid]["origin"].get("path", "") for sid in sids}
                repo = remote.Spec(spec.kind, spec.location, "", spec.ref)
                founds = remote.fetch(repo, only=wanted)
            else:
                founds = remote.fetch(spec)
        except remote.RemoteError as exc:
            console.print(f"[yellow]{escape(str(exc))} Your copies stay as they are.[/]")
            continue
        by_path = {f.origin.get("path", f.origin.get("url")): f for f in founds}
        for sid in sids:
            local = mine[sid]
            o = local["origin"]
            found = by_path.get(o.get("path", o.get("url")))
            pack, commit = None, ""
            if found is not None:
                errors = verify(found.data)
                if errors:
                    show_errors(found.display, errors)
                    continue
                pack, commit = load(found.data), found.origin.get("commit", "")
            change = importer.plan_update(sid, local, pack, commit)
            label = f"{local.get('group', '') + '/' if local.get('group') else ''}{sid}"
            if change.new is None:
                gone = "the pack is gone" if found is None else "it's no longer in the pack"
                console.print(f"[yellow]{escape(label)}: {gone}; your copy stays as it is.[/]")
                continue
            if change.same:
                importer.record_commit(change)
                console.print(f"[green]{escape(label)}: up to date[/]")
                continue
            console.print(f"[bold]{escape(label)}[/]: {len(change.lines)} change(s)")
            for line in change.lines:
                console.print(f"  {escape(line)}")
            for r in change.risky:
                console.print(f"  [bold yellow]⚠ {escape(r)}[/]")
            if change.edited:
                console.print("  [yellow]You edited this source since you imported it.[/]")
                if yes:
                    console.print("  [dim]--yes keeps your version when you edited it.[/]")
                    continue
                answer = Prompt.ask(
                    "  Keep mine, or take theirs?", choices=["mine", "theirs"], default="mine"
                )
                if answer == "mine":
                    continue
            elif not yes and not ask_yes_no("  Apply this update?"):
                continue
            try:
                importer.apply_update(change)
            except ValueError as exc:
                console.print(f"[red]{escape(label)}: {escape(str(exc))}[/]")
                continue
            changed += 1
            console.print(f"  [green]Updated[/] {escape(label)}  [dim]{change.code}[/]")
    return changed


def import_cmd(
    source: str = typer.Argument(
        None, help="A pack file or folder, a URL, or owner/repo\\[/path]\\[@ref]"
    ),
    to: str = typer.Option(None, "--to", "-t", help="The group to put them under"),
    only: str = typer.Option(None, "--only", help="Comma-separated source ids to take"),
    update: bool = typer.Option(
        False, "--update", "-u", help="Update the imported source or group named, or all with -a"
    ),
    every: bool = typer.Option(False, "-a", "--all", help="With --update: every imported source"),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Don't ask (takes all; renames on clashes)"
    ),
) -> None:
    """Import sources from a pack, or update the ones you imported."""
    try:
        if update or every:
            run_update(source or "", every, yes)
        elif source:
            run_import(source, to, only.split(",") if only else None, yes)
        else:
            raise RetrieveError(
                "Usage: injester import <pack | URL | owner/repo>, "
                "or --update <source>, or --update -a"
            )
    except RetrieveError as exc:
        console.print(f"[red]{escape(str(exc))}[/]")
        raise typer.Exit(1) from exc


# ---- discover ------------------------------------------------------------------------


def run_discover(text: str, cwd: Path | None = None, session: bool = True) -> None:
    from injester import settings
    from injester.catalog.models import Item
    from injester.packs import discover, remote

    try:
        found = discover.discover(text, cwd)
    except remote.RemoteError as exc:
        raise RetrieveError(str(exc)) from exc
    for name, errors in found.invalid.items():
        console.print(f"[red]✗ {escape(name)} can't be used:[/]")
        for e in errors:
            console.print(f"  [red]✗[/] {escape(e)}")
    if not found.sources:
        raise RetrieveError(f"No usable sources in {text}.")
    note = " (already found this session)" if found.cached else ""
    valid = found.packs - len(found.invalid)
    console.print(
        f"[bold]{len(found.sources)} source(s)[/] from {valid} pack(s) in {escape(text)}{note}"
    )
    setting = settings.fetch_level()
    from rich.table import Table

    from injester import health
    from injester.packs import importer

    known = health.scores()
    table = Table(box=None, padding=(0, 2), header_style="dim")
    for col in ("code", "path", "type", "routes", "hosts", "level", "keys", "health"):
        table.add_column(col)
    for s in found.sources:
        scores = [known.get(health.key(Item(s, r))) for r in s.routes.values()]
        rated = [x.percent for x in scores if x is not None]
        shown = f"{min(rated)}%" if rated else "—"
        r = importer.row(s.id, importer_dict(s))
        level = "" if r.level is None else str(r.level)
        if r.level and r.level > setting:
            level = f"[bold yellow]{r.level} ↑[/]"
        table.add_row(
            s.code,
            escape(s.path),
            r.kind,
            str(r.routes),
            escape(", ".join(r.hosts)),
            level,
            escape(", ".join(r.keys)),
            shown,
        )
    console.print(table)
    if session:
        console.print(
            "[dim]For this session only: /search finds them, /get <code> runs them. "
            f"To keep them: /import {escape(text)}[/]"
        )
    else:
        console.print(
            f"[dim]To keep them: injester import {escape(text)}. Or open the shell "
            "(injester) and /discover there to use them without importing.[/]"
        )


def importer_dict(source) -> dict:
    """The parts of a Source that the preview row reads."""
    return {
        "name": source.name,
        "type": source.type,
        "base_url": source.base_url,
        "fetch_level": source.fetch_level,
        "key_env": source.key_env,
        "auth": source.auth,
        "routes": {
            n: {
                "url": r.url or source.url_template(r),
                "fetch_level": r.fetch_level,
                "key_env": r.key_env,
                "auth": r.auth,
            }
            for n, r in source.routes.items()
        },
    }


def discover_cmd(
    repo: str = typer.Argument(..., help="owner/repo\\[/path]\\[@ref], a repo URL, or a folder"),
) -> None:
    """List the packs in a repo without importing them."""
    try:
        run_discover(repo, session=False)
    except RetrieveError as exc:
        console.print(f"[red]{escape(str(exc))}[/]")
        raise typer.Exit(1) from exc
