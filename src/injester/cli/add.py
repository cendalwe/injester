"""/add: look at a URL (or a Kaggle dataset), work out what it is, save it to sources.toml."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote, urlparse

import httpx
from rich.markup import escape
from rich.prompt import Confirm, Prompt
from rich.table import Table

from injester import iterate, secrets, settings
from injester.catalog import user_sources
from injester.catalog.models import placeholders
from injester.cli.retrieve import RetrieveError, ask_yes_no, confirm_level, console
from injester.net import Blocked, Fetcher, level_ready
from injester.sources import browser, kaggle, tables
from injester.sources.common import SourceError, apply_auth
from injester.sources.files import as_fetcher, human

PROBE_BYTES = 8 * 1024 * 1024  # read at most this much to decide what a URL is
FILE_EXTS = (".zip", ".csv", ".tsv", ".txt", ".xlsx", ".xls", ".parquet", ".gz", ".xml")
KAGGLE_HANDLE = re.compile(r"^[\w.-]+/[\w.-]+$")


PAGE_PARAMS = ("pagina", "page", "page_number", "pageNumber", "pg")
AUTH_KINDS = ("header", "bearer", "query", "basic")


class KeyNeeded(Exception):
    """The API answered 401 (or a JSON 403): it wants a key."""

    def __init__(self, status: int, detail: str):
        self.status, self.detail = status, detail
        super().__init__(f"{status}: {detail}" if detail else str(status))


@dataclass
class Found:
    type: str
    route: dict[str, Any] = field(default_factory=dict)
    note: str = ""


def slug(text: str, fallback: str = "data") -> str:
    s = re.sub(r"[^a-z0-9]+", "-", unquote(text).lower()).strip("-")
    return s[:40].strip("-") or fallback


def name_slug(text: str, fallback: str = "data") -> str:
    """A source or dataset name as you typed it, made safe: lower case, keeps _ and -."""
    s = re.sub(r"[^a-z0-9_-]+", "-", unquote(text).strip().lower()).strip("-_")
    return s[:40].strip("-_") or fallback


def clean_group(text: str) -> str:
    """A group label as you typed it (case kept); "/" makes sub-groups, e.g. USA/CA."""
    parts = [re.sub(r"[^\w-]+", "-", p.strip()).strip("-") for p in text.split("/")]
    return "/".join(p for p in parts if p)


def parse_place(text: str, default_sid: str, default_route: str) -> tuple[str | None, str, str]:
    """ "USA/bls/qcew" -> ("USA", "bls", "qcew"). Two parts are
    source/name, one part is just the name. None for the group means "keep it"."""
    parts = [p for p in text.strip().strip("/").split("/") if p.strip()]
    if not parts:
        return None, default_sid, default_route
    if len(parts) == 1:
        return None, default_sid, name_slug(parts[0], default_route)
    group = clean_group("/".join(parts[:-2])) if len(parts) > 2 else None
    return group, name_slug(parts[-2], default_sid), name_slug(parts[-1], default_route)


def same_site(sources, url: str | None):
    """Your source that already has a dataset on this url's site, if any."""
    host = urlparse(url or "").hostname
    if not host:
        return None
    for src in sources:
        if any(urlparse(src.url_template(r)).hostname == host for r in src.routes.values()):
            return src
    return None


def default_source_id(url: str) -> str:
    host = urlparse(url).hostname or ""
    parts = [p for p in host.split(".") if p not in ("www", "en", "pt", "api", "dados")]
    if len(parts) >= 2:
        parts = parts[:-1]  # drop the top-level domain
        if len(parts) >= 2 and parts[-1] in ("gov", "com", "org", "co", "ac", "edu"):
            parts = parts[:-1]
    return slug(parts[-1] if parts else host, "source")


def default_route_name(url: str) -> str:
    path = [re.sub(r"\{[^}]*\}", "", p) for p in urlparse(url).path.split("/")]
    path = [p for p in path if p.strip("_-.")]
    last = path[-1] if path else "data"
    last = re.sub(r"\.(html?|php|aspx?)$", "", last)
    return slug(last)


# ---- detection -----------------------------------------------------------------


def _records_path(data: Any) -> str | None:
    """Find the first list of objects in a JSON answer (up to two levels deep)."""
    if isinstance(data, list):
        return None
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                return k
        for k, v in data.items():
            if isinstance(v, dict):
                for k2, v2 in v.items():
                    if isinstance(v2, list) and v2 and isinstance(v2[0], dict):
                        return f"{k}.{k2}"
    return None


def detect(
    url: str,
    client: Fetcher | httpx.Client,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    auth: tuple[str, str] | None = None,
) -> tuple[Found | None, list[tables.Table], str]:
    """Look at a URL. Returns (what it is, tables if HTML, a message).
    Raises Blocked when the site refuses this fetch level, KeyNeeded for a 401."""
    net = as_fetcher(client)
    try:
        with net.stream(url, params=params or None, headers=headers, auth=auth) as resp:
            status = resp.status
            ctype = resp.headers.get("content-type", "").lower()
            size = int(resp.headers.get("content-length") or 0)
            head = b""
            for chunk in resp.iter_bytes():
                head += chunk
                if len(head) >= PROBE_BYTES or (not _is_texty(ctype, head) and len(head) > 4):
                    break
            final_url = resp.url
            encoding = resp.encoding
            if status == 401 or (status == 403 and "json" in ctype):
                raise KeyNeeded(status, _error_text(head, encoding))
            if status >= 400:
                net.check(resp, head)
    except Blocked:
        raise
    except (SourceError, httpx.HTTPError) as exc:
        raise RetrieveError(f"Couldn't use {url}: {exc}") from exc

    text_start = head[:5000].decode("utf-8", errors="replace").lower()
    path = urlparse(final_url).path.lower()
    is_zip = head[:4] == b"PK\x03\x04"
    if (
        is_zip
        or path.endswith(FILE_EXTS)
        or any(
            t in ctype for t in ("zip", "octet-stream", "csv", "spreadsheet", "excel", "parquet")
        )
    ):
        what = "zip" if is_zip else (ctype.split(";")[0] or "file")
        size_note = f", {human(size)}" if size else ""
        return Found("file", note=f"a {what} download{size_note}"), [], ""

    if "json" in ctype or head.lstrip()[:1] in (b"{", b"["):
        try:
            data = json.loads(head.decode("utf-8", errors="replace"))
        except ValueError:
            return Found("file", note="a JSON file (too large or not parseable here)"), [], ""
        records = _records_path(data)
        route = {"records": records} if records else {}
        n = len(data) if isinstance(data, list) else len(_dig(data, records) or [])
        return Found("api", route, note=f"a JSON API with {n} rows"), [], ""

    if "html" in ctype or b"<html" in head[:2000].lower():
        found = tables.parse_tables(head.decode(encoding or "utf-8", errors="replace"))
        if found:
            return Found("table", note=f"a web page with {len(found)} table(s)"), found, ""
        scripty = text_start.count("<script") >= 1 or "app-root" in text_start
        msg = "The page's HTML has no tables" + (
            "; it's probably drawn by JavaScript." if scripty else "."
        )
        return Found("browser", note=msg), [], msg

    return Found("file", note=f"a {ctype or 'file'} download"), [], ""


def _error_text(head: bytes, encoding: str | None = None) -> str:
    """The message in an API's error answer, shortened."""
    try:
        text = head[:2000].decode(encoding or "utf-8", errors="replace").strip()
    except LookupError:
        text = head[:2000].decode("utf-8", errors="replace").strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            text = " ".join(str(v) for v in data.values() if isinstance(v, str)) or text
    except ValueError:
        pass
    return re.sub(r"\s+", " ", text)[:200]


def _is_texty(ctype: str, head: bytes) -> bool:
    if head[:4] == b"PK\x03\x04":
        return False
    return any(t in ctype for t in ("html", "json", "text", "xml")) or not ctype


def _dig(data: Any, path: str | None) -> Any:
    for part in (path or "").split("."):
        if part and isinstance(data, dict):
            data = data.get(part)
    return data


# ---- the interactive flow ------------------------------------------------------


def _ask_placeholders(url: str) -> tuple[str, dict[str, str]]:
    """Name bare {} placeholders and collect a default value for each."""
    while "{}" in url:
        name = Prompt.ask("The url has a {} placeholder. Name it", default="year")
        url = url.replace("{}", "{" + slug(name, "value").replace("-", "_") + "}", 1)
    params: dict[str, str] = {}
    for name in placeholders(url):
        while True:
            value = Prompt.ask(
                f"Default value for [bold]{{{name}}}[/] "
                "[dim](or ? to ask every run, or a range like 2021..2024)[/]"
            ).strip()
            try:
                params[name] = iterate.answer_to_spec(value) if value != iterate.ASK else value
                break
            except iterate.IterateError as exc:
                console.print(f"[yellow]{escape(str(exc))}[/]")
    return url, params


def sample_values(params: dict[str, Any]) -> dict[str, Any]:
    """One plain value per param, to try the url once: asks for "?" ones."""
    out = {}
    for name, value in params.items():
        if isinstance(value, str) and value.strip() == iterate.ASK:
            out[name] = Prompt.ask(f"A value for [bold]{name}[/] to test the url now").strip()
        elif iterate.is_iterated(value):
            out[name] = iterate.parse_values(value)[0]
        else:
            out[name] = value
    return out


def _pick_table(found: list[tables.Table]) -> dict[str, Any]:
    t = Table(title="Tables on the page", title_justify="left")
    for col in ("#", "caption", "rows", "columns"):
        t.add_column(col, justify="right" if col in ("#", "rows") else "left")
    for tb in found:
        cols = ", ".join(tb.columns[:4]) + ("…" if len(tb.columns) > 4 else "")
        t.add_row(str(tb.index), tb.caption[:50] or "—", str(len(tb.rows)), cols)
    console.print(t)
    choice = int(Prompt.ask("Which table", choices=[str(tb.index) for tb in found], default="0"))
    chosen = found[choice]
    captions = [tb.caption for tb in found]
    # A caption is sturdier than a position if the page changes; use it when unique.
    title = {"title": chosen.caption} if chosen.caption else {}
    if chosen.caption and captions.count(chosen.caption) == 1:
        return {"match": chosen.caption, **title}
    return {"table": choice, **title}


def probe(
    url: str, level: int, yes: bool = False, auth_spec: dict[str, Any] | None = None
) -> tuple[Found, list[tables.Table], str, int]:
    """detect(), then draw JavaScript pages. While the site blocks, offer the next
    fetch level and ask before using it. Returns the level that worked too."""
    while True:
        problem = level_ready(level)
        if problem:
            raise RetrieveError(problem)
        try:
            with Fetcher(level) as net:
                headers: dict[str, str] = {}
                params: dict[str, Any] = {}
                auth = apply_auth(auth_spec, headers, params)
                with console.status(f"Looking at the url (fetch level {level})…"):
                    found, page_tables, message = detect(url, net, headers, params, auth)
                if found.type == "browser" and browser.available(level):
                    with console.status(f"Drawing the page in a browser (level {level})…"):
                        page_tables = tables.parse_tables(net.render(url, "table"))
                    message = (
                        f"{message} Drawn in a browser: {len(page_tables)} table(s)."
                        if page_tables
                        else f"{message} Even drawn in a browser, it shows no tables."
                    )
            return found, page_tables, message, level
        except Blocked as exc:
            if level >= 5:
                raise RetrieveError(f"{exc} Even fetch level 5 didn't get through.") from exc
            nxt = level + 1
            missing = level_ready(nxt)
            if missing:
                raise RetrieveError(f"{exc} {missing}") from exc
            if not confirm_level(nxt, why=str(exc), yes=yes):
                raise RetrieveError("Not saved.") from exc
            level = nxt
        except SourceError as exc:
            raise RetrieveError(str(exc)) from exc


def _guess_key_name(url: str) -> str:
    """A .env name that looks like it belongs to this site, else SITE_KEY."""
    from rapidfuzz import fuzz

    site = default_source_id(url).replace("-", "")
    best, score = None, 0.0
    for name in secrets.names():
        s = fuzz.partial_ratio(site.lower(), name.lower().replace("_", ""))
        if s > score:
            best, score = name, s
    if best and score >= 80:
        return best
    return re.sub(r"[^A-Z0-9]+", "_", default_source_id(url).upper()) + "_KEY"


def ask_key(url: str, exc: KeyNeeded, tries: int) -> dict[str, Any]:
    """Where the key lives (.env name) and how the API wants it. Never asks for the key."""
    if tries == 0:
        console.print(f"[yellow]This API wants a key[/] ({exc}).")
        if not ask_yes_no("Do you have a key for it?"):
            raise RetrieveError(
                "Not saved. Get a key from the API's site, put it in your .env, then /add again."
            )
        console.print(
            "[dim]Keys stay in your .env file; sources.toml only keeps the key's name.[/]"
        )
    else:
        console.print(f"[yellow]The API still says no[/] ({exc}). Let's check the settings.")
        if tries >= 3 or not ask_yes_no("Try other settings?"):
            raise RetrieveError("Not saved.")
    found = [n for n in secrets.names() if re.search(r"KEY|TOKEN|SECRET", n, re.I)]
    if found:
        console.print(f"[dim]Names in your .env: {', '.join(found[:8])}[/]")
    name = Prompt.ask("Name of the key in .env", default=_guess_key_name(url)).strip()
    name = re.sub(r"[^A-Za-z0-9_]", "_", name)
    if not secrets.get(name):
        raise RetrieveError(str(secrets.MissingKey(name)) + ", then /add again.")
    kind = Prompt.ask("How does the API take the key?", choices=list(AUTH_KINDS), default="header")
    spec: dict[str, Any] = {"type": kind, "key_env": name}
    if kind == "header":
        spec["name"] = Prompt.ask("Header name", default="X-Api-Key").strip()
    elif kind == "query":
        spec["name"] = Prompt.ask("Query parameter name", default="api_key").strip()
    return spec


def known_key(url: str) -> tuple[str, dict[str, Any]] | None:
    """The key settings of one of your sources on the same site, if any."""
    host = urlparse(url).hostname
    for src in user_sources.load().sources:
        for r in src.routes.values():
            if urlparse(src.url_template(r)).hostname == host:
                spec = src.auth_spec(r)
                if spec:
                    return src.id, spec
    return None


def _split_query(url: str, params: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Move fixed query values into params, so pages and -p overrides can change them."""
    from urllib.parse import parse_qsl, urlsplit, urlunsplit

    parts = urlsplit(url)
    if not parts.query:
        return url, params
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    keep = "&".join(f"{k}={v}" for k, v in pairs if "{" in v)  # placeholders stay in the url
    fixed = {k: v for k, v in pairs if "{" not in v}
    return urlunsplit(parts._replace(query=keep)), {**fixed, **params}


def _record_probe(sid: str, rname: str) -> None:
    from injester import health
    from injester.catalog.models import Item

    saved = next((s for s in user_sources.load().sources if s.id == sid), None)
    if saved is not None and rname in saved.routes:
        health.record(health.key(Item(saved, saved.routes[rname])), "ok", ping=True)


def run_add(
    target: str,
    source_id: str | None = None,
    route_name: str | None = None,
    level: int | None = None,
    yes: bool = False,
    place: str | None = None,
) -> str:
    """The whole /add flow. Returns the source code it was saved under.
    place is where to save it: "group/source/name" (asked when not given)."""
    target = target.strip().strip('"').lstrip("@")
    if not target:
        raise RetrieveError("Usage: /add <url>   or   /add <kaggle owner/slug>")
    setting = settings.fetch_level()
    start = level or setting
    auth_spec: dict[str, Any] | None = None
    reuse: tuple[str, dict[str, Any]] | None = None
    if start > setting and not confirm_level(start, yes=yes):
        raise RetrieveError("Not saved.")

    route: dict[str, Any]
    from injester.torrent import magnet

    if magnet.looks_like(target):
        import injester.torrent as torrent

        try:
            torrent.require()
            link = magnet.parse(target)
        except (SourceError, magnet.LinkError) as exc:
            raise RetrieveError(str(exc)) from exc
        console.print(f"Torrent link: [bold]{escape(link.label)}[/]")
        source_type, route = "torrent", {"url": link.text}
        if link.name:
            route["title"] = link.name
        default_sid, default_route = "torrents", name_slug(link.label, "torrent")
    elif "kaggle.com/datasets/" in target or (
        KAGGLE_HANDLE.match(target) and not target.startswith("http")
    ):
        try:
            ds = kaggle.handle(target)
            with Fetcher(start) as net, console.status(f"Asking Kaggle about {ds}…"):
                files = kaggle.list_files(ds, net)
        except (SourceError, httpx.HTTPError) as exc:
            raise RetrieveError(str(exc)) from exc
        total = sum(f["bytes"] for f in files)
        console.print(f"Kaggle dataset [bold]{ds}[/]: {len(files)} file(s), {human(total)}")
        for f in files[:10]:
            console.print(f"  [dim]{f['name']}  {human(f['bytes'])}[/]")
        title = ds.split("/")[1].replace("-", " ").strip().capitalize()
        source_type, route = "kaggle", {"dataset": ds, "title": title}
        if len(files) > 1 and Confirm.ask("Keep just one of the files?", default=False):
            route["file"] = Prompt.ask("File name", choices=[f["name"] for f in files])
        default_sid, default_route = "kaggle", slug(ds.split("/")[1])
    else:
        if not re.match(r"^https?://", target):
            raise RetrieveError("That doesn't look like a URL (http…) or a Kaggle owner/slug.")
        url, params = _ask_placeholders(target)
        probe_url = url.format(**sample_values(params)) if params else url
        tries = 0
        reuse = known_key(url)
        if reuse:
            auth_spec = reuse[1]
            console.print(
                f"[dim]Using the key from your source {reuse[0]} ({auth_spec['key_env']}).[/]"
            )
        while True:
            try:
                found, page_tables, message, used = probe(probe_url, start, yes, auth_spec)
                break
            except KeyNeeded as exc:
                auth_spec = ask_key(url, exc, tries)
                tries += 1
        if auth_spec:
            console.print(f"[green]The key works.[/] [dim]({auth_spec['key_env']})[/]")
        if used > setting:
            found.route["fetch_level"] = used
            console.print(f"[dim]Saved with fetch_level = {used} (your setting is {setting}).[/]")
        if message:
            console.print(f"[yellow]{message}[/]")
        else:
            console.print(f"Found: [bold]{found.note}[/]")
        if found.type == "api":
            url, params = _split_query(url, params)
        source_type, route = found.type, {"url": url, **found.route}
        if params:
            route["params"] = params
        page_param = next((k for k in PAGE_PARAMS if k in params), None)
        if found.type == "api" and page_param:
            if ask_yes_no(f"The url pages through results with '{page_param}'. Get every page?"):
                route["paginate"] = {"type": "until_empty", "param": page_param}
        if found.type == "table":
            route.update(_pick_table(page_tables))
        elif found.type == "browser":
            if not Confirm.ask(
                "Save it as a [bold]browser[/] source (draws the page in a real browser)?",
                default=True,
            ):
                raise RetrieveError("Not saved.")
            route["wait_for"] = "table"
            if page_tables:
                route.update(_pick_table(page_tables))
            elif not browser.available(used):
                console.print("[dim]Browser mode isn't installed yet: injester setup browser[/]")
        default_sid, default_route = default_source_id(url), default_route_name(url)

    url_for_place = None if source_type in ("kaggle", "torrent") else route.get("url")
    ids, _ = user_sources.existing_ids_and_codes()
    mine = {s.id: s for s in user_sources.load().sources}
    group: str | None
    if place is None and (source_id or route_name):
        group = None
        sid = name_slug(source_id or default_sid, default_sid)
        rname = name_slug(route_name or default_route, default_route)
    else:
        if place is None:
            if mine:
                paths = sorted({s.path for s in mine.values()})
                console.print(f"[dim]Your sources: {', '.join(paths[:12])}[/]")
            here = mine.get(default_sid) or same_site(mine.values(), url_for_place)
            suggestion = "/".join(
                p
                for p in (
                    (here.group if here else ""),
                    (here.id if here else default_sid),
                    default_route,
                )
                if p
            )
            place = Prompt.ask("Save as [dim](group/source/name)[/]", default=suggestion)
        group, sid, rname = parse_place(place, default_sid, default_route)
    if sid in mine and group is not None and group != mine[sid].group:
        raise RetrieveError(
            f"{sid} already exists as {mine[sid].path}. Save under {mine[sid].path}/{rname}, "
            "pick another source name, or change its group in sources.toml (/sources edit)."
        )
    key: dict[str, Any] = {}
    inherited = reuse is not None and reuse[0] == sid  # its source already has the key
    if auth_spec and not inherited:
        how = {k: v for k, v in auth_spec.items() if k != "key_env"}
        key = {"key_env": auth_spec["key_env"], "auth": how}
    try:
        if sid in ids:
            code = user_sources.add_route(sid, rname, {"type": source_type, **route, **key})
            console.print(f"Added to your source [bold]{sid}[/].")
        else:
            name = sid.replace("-", " ").replace("_", " ").title()
            src = {"type": source_type, "name": name, **({"group": group} if group else {}), **key}
            code = user_sources.append(sid, src, {rname: route})
    except ValueError as exc:
        raise RetrieveError(str(exc)) from exc
    where = mine[sid].path if sid in mine else (f"{group}/{sid}" if group else sid)
    if source_type != "torrent":  # /add just fetched it to detect its type: that's a ping
        _record_probe(sid, rname)
    console.print(
        f"[green]Saved[/] as [bold]{code}[/] in {user_sources.path()}\n"
        f"Run it:  [bold]/get {where}/{rname}[/]  "
        f"(or /get {code} {rname}), or search for it by name."
    )
    return code
