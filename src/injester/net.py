"""Fetch levels: how hard inJester tries to get a page, from 1 (polite) to 5 (maximum).

Every source type (api, file, kaggle, table, browser) fetches through `Fetcher`,
so one setting decides the technique everywhere:

  1 polite        httpx, honest User-Agent, follows robots.txt, 1 s between requests per site
  2 standard      httpx, honest User-Agent, waits when asked (Retry-After), retries errors
  3 browser-like  curl_cffi impersonating Chrome (TLS + HTTP/2 fingerprint, headers), proxies
  4 stealth       + Scrapling StealthyFetcher (patched Chromium that hides automation) when a
                    site blocks; the cookies it earns are reused for API calls and downloads
  5 maximum       + solves Cloudflare challenges, more retries, longer waits

Browser sources draw pages with Playwright at levels 1-3 and StealthyFetcher at 4-5.
Which level to use on which site is the user's decision and responsibility.
"""

from __future__ import annotations

import itertools
import json
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx

from injester import settings
from injester.sources.common import USER_AGENT, SourceError

DEFAULT_LEVEL = settings.DEFAULT_LEVEL
MAX_RETRY_AFTER = 30
ROBOTS_AGENT = "injester"
SETUP_HINT = "Levels 4-5 and browser sources need the add-on. Run:  injester setup browser"


@dataclass(frozen=True)
class Level:
    n: int
    name: str
    summary: str


LEVELS = {
    1: Level(1, "polite", "honest User-Agent, follows robots.txt, one request a second per site"),
    2: Level(2, "standard", "honest User-Agent, waits when a site asks, retries server errors"),
    3: Level(3, "browser-like", "requests look like Chrome (TLS fingerprint, headers); proxies"),
    4: Level(4, "stealth", "stealth browser that hides automation (Scrapling StealthyFetcher)"),
    5: Level(5, "maximum", "stealth browser that also solves Cloudflare challenges"),
}


def describe(n: int) -> str:
    return f"{n} · {LEVELS[n].name}"


# ---- telling a block from an ordinary error ---------------------------------------

_CHALLENGE = (
    "just a moment",
    "cf-chl",
    "challenge-platform",
    "attention required",
    "captcha",
    "datadome",
    "perimeterx",
    "px-captcha",
    "_incapsula_",
    "verify you are human",
    "are you a robot",
    "access denied",
)


def merge_query(url: str, params: Any) -> tuple[str, list[tuple[str, Any]] | None]:
    """Move the URL's own query into params, so extra params (a page number) add to it
    instead of replacing it. Params win over the same name in the URL."""
    parts = urlsplit(url)
    if not parts.query:
        return url, list(params.items()) if isinstance(params, dict) else params
    given = dict(params or {})
    pairs = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in given]
    return urlunsplit(parts._replace(query="")), pairs + list(given.items())


class Blocked(SourceError):
    """The site refused us at this level; a higher level might get through."""

    def __init__(self, url: str, status: int, reason: str, level: int):
        self.url, self.status, self.reason, self.level = url, status, reason, level
        host = urlsplit(url).hostname or url
        super().__init__(f"{host} blocked fetch level {level} ({reason}).", status=status)


def blocked_reason(status: int, headers: dict[str, str], body: bytes | str) -> str | None:
    """'bot check', '403 Forbidden' and so on when a response is a refusal, else None."""
    text = (body if isinstance(body, str) else body[:30000].decode("utf-8", "replace")).lower()
    if headers.get("cf-mitigated") == "challenge":
        return f"{status}, bot check"
    if status in (403, 429, 503) and any(m in text[:30000] for m in _CHALLENGE):
        return f"{status}, bot check"
    if status == 403 and "json" not in headers.get("content-type", ""):
        return "403 Forbidden"  # a JSON 403 is an API saying no (often a key), not a block
    if status < 400 and "<title>just a moment" in text[:5000]:
        return "bot check"
    return None


def retry_after(status: int, headers: dict[str, str]) -> float | None:
    if status not in (429, 503):
        return None
    try:
        wait = float(headers.get("retry-after", "5"))
    except ValueError:
        wait = 5.0
    return wait if 0 <= wait <= MAX_RETRY_AFTER else None


# ---- responses ---------------------------------------------------------------------


@dataclass
class Resp:
    status: int
    url: str
    headers: dict[str, str]
    content: bytes
    encoding: str | None = None
    reason: str = ""
    cookies: list[dict[str, Any]] = field(default_factory=list)  # from the stealth browser
    user_agent: str | None = None  # the stealth browser's, to send with its cookies

    @property
    def text(self) -> str:
        return self.content.decode(self.encoding or "utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.content)

    def raise_for_status(self) -> None:
        if self.status == 429:
            host = urlsplit(self.url).hostname
            raise SourceError(
                f"{host} is rate-limiting requests (429). Try again in a minute.", status=429
            )
        if self.status >= 400:
            raise SourceError(
                f"{self.status} {self.reason} for {self.url}".replace("  ", " "), status=self.status
            )


@dataclass
class StreamResp:
    status: int
    url: str
    headers: dict[str, str]
    chunks: Iterator[bytes]
    encoding: str | None = None
    reason: str = ""
    _head: list[bytes] = field(default_factory=list)

    def peek(self, n: int = 65536) -> bytes:
        """Read up to n bytes without losing them for iter_bytes()."""
        have = b"".join(self._head)
        while len(have) < n:
            try:
                chunk = next(self.chunks)
            except StopIteration:
                break
            self._head.append(chunk)
            have += chunk
        return have

    def iter_bytes(self) -> Iterator[bytes]:
        yield from self._head
        self._head = []
        yield from self.chunks


def _lower(headers: Any) -> dict[str, str]:
    return {str(k).lower(): str(v) for k, v in headers.items()}


# ---- optional add-ons ----------------------------------------------------------------


def curl_available() -> bool:
    try:
        import curl_cffi.requests  # noqa: F401
    except Exception:
        return False
    return True


def playwright_available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
    except Exception:
        return False
    return True


def stealth_available() -> bool:
    try:
        from scrapling.fetchers import StealthyFetcher  # noqa: F401
    except Exception:
        return False
    return True


def level_ready(n: int) -> str | None:
    """None when level n can run here, else what to install."""
    if n >= 3 and not curl_available():
        return "Level 3+ needs curl_cffi. Reinstall inJester:  uv tool upgrade injester --reinstall"
    if n >= 4 and not stealth_available():
        return SETUP_HINT
    return None


# ---- the fetcher -------------------------------------------------------------------


def _is_secret(value: Any) -> bool:
    """Is this header value a key inJester read from .env?"""
    from injester import secrets

    return isinstance(value, str) and any(k in value for k in secrets._handed_out)


class Fetcher:
    """One run's HTTP access at a given level. Use as a context manager."""

    def __init__(
        self,
        level: int | None = None,
        *,
        client: httpx.Client | None = None,
        proxies: list[str] | None = None,
        timeout: float = 60,
    ):
        self.level = level or settings.fetch_level()
        self.timeout = timeout if self.level < 5 else max(timeout, 120)
        self._client = client
        self._own_client = client is None
        self._curl: Any = None
        self._origin: str | None = None  # host of the request in flight (see _keep_keys_home)
        self._proxies = itertools.cycle(proxies if proxies is not None else settings.proxies())
        self._has_proxies = bool(proxies if proxies is not None else settings.proxies())
        self._robots: dict[str, RobotFileParser] = {}
        self._last: dict[str, float] = {}
        self._cleared: set[str] = set()
        self._browser_ua: str | None = None
        self.page_fallback: dict[str, Resp] = {}

    # -- lifecycle

    def __enter__(self) -> Fetcher:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._client is not None and self._own_client:
            self._client.close()
        if self._curl is not None:
            self._curl.close()

    @property
    def retries(self) -> int:
        return 5 if self.level >= 5 else 3

    def _proxy(self) -> str | None:
        return next(self._proxies) if self._has_proxies and self.level >= 3 else None

    def _httpx(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(
                timeout=httpx.Timeout(self.timeout, connect=20),
                follow_redirects=True,
                headers={"User-Agent": USER_AGENT},
                event_hooks={"request": [self._keep_keys_home]},
            )
        return self._client

    def _keep_keys_home(self, request: httpx.Request) -> None:
        """A redirect to another host never carries a key header with it (httpx drops
        Authorization itself; custom headers like X-Api-Key are ours to drop)."""
        if self._origin and request.url.host != self._origin:
            for name in [n for n, v in request.headers.items() if _is_secret(v)]:
                del request.headers[name]

    def _curl_get(self, url: str, params: Any, headers: Any, auth: Any, stream: bool = False):
        """curl_cffi GET. With a key header, redirects are followed here so the key
        stays on the host it was meant for."""
        session = self._session()
        kwargs = {"auth": auth, "proxy": self._proxy(), "stream": stream}
        hdrs = self._headers(headers)
        if not any(_is_secret(v) for v in (hdrs or {}).values()):
            return session.get(url, params=params, headers=hdrs, allow_redirects=True, **kwargs)
        origin = urlsplit(url).hostname
        for _ in range(10):
            r = session.get(url, params=params, headers=hdrs, allow_redirects=False, **kwargs)
            location = r.headers.get("location")
            if r.status_code not in (301, 302, 303, 307, 308) or not location:
                return r
            r.close()
            url, params = urljoin(str(r.url), location), None
            if urlsplit(url).hostname != origin:
                hdrs = {k: v for k, v in (hdrs or {}).items() if not _is_secret(v)}
                kwargs["auth"] = None
        raise SourceError("Too many redirects.")

    def _session(self) -> Any:
        if self._curl is None:
            problem = level_ready(3)
            if problem:
                raise SourceError(problem)
            from curl_cffi import requests as creq

            self._curl = creq.Session(impersonate="chrome", timeout=self.timeout)
        return self._curl

    def _transport_errors(self) -> tuple[type[BaseException], ...]:
        errors: list[type[BaseException]] = [httpx.TransportError]
        if self.level >= 3:
            from curl_cffi.requests import RequestsError

            errors.append(RequestsError)
        return tuple(errors)

    # -- etiquette at level 1

    def _before(self, url: str) -> None:
        if self.level != 1:
            return
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        rp = self._robots.get(base)
        if rp is None:
            rp = RobotFileParser()
            try:
                r = self._httpx().get(base + "/robots.txt", timeout=15)
                if r.status_code in (401, 403):
                    rp.disallow_all = True
                elif r.status_code >= 400:
                    rp.allow_all = True
                else:
                    rp.parse(r.text.splitlines())
            except httpx.HTTPError:
                rp.allow_all = True
            self._robots[base] = rp
        if not rp.can_fetch(ROBOTS_AGENT, url):
            raise Blocked(url, 0, "its robots.txt asks bots not to fetch this page", 1)
        wait = self._last.get(parts.netloc, 0) + 1.0 - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last[parts.netloc] = time.monotonic()

    # -- one plain request

    def _headers(self, headers: dict[str, str] | None) -> dict[str, str] | None:
        if self.level >= 4 and self._browser_ua:
            return {"User-Agent": self._browser_ua, **(headers or {})}
        return headers

    def _send(self, url: str, params: Any, headers: Any, auth: Any) -> Resp:
        url, params = merge_query(url, params)
        self._origin = urlsplit(url).hostname
        if self.level <= 2:
            r = self._httpx().get(url, params=params, headers=headers, auth=auth)
            return Resp(
                r.status_code, str(r.url), _lower(r.headers), r.content, r.encoding, r.reason_phrase
            )
        r = self._curl_get(url, params, headers, auth)
        return Resp(r.status_code, str(r.url), _lower(r.headers), r.content, r.encoding, r.reason)

    def get(self, url: str, params: Any = None, headers: Any = None, auth: Any = None) -> Resp:
        """GET with retries; at levels 4-5 a block is answered with the stealth browser."""
        self._before(url)
        resp: Resp | None = None
        for attempt in range(self.retries):
            last = attempt == self.retries - 1
            try:
                resp = self._send(url, params, headers, auth)
            except self._transport_errors() as exc:
                if last:
                    raise SourceError(f"Request failed: {exc}") from exc
                time.sleep(1 + attempt)
                continue
            if blocked_reason(resp.status, resp.headers, resp.content):
                break
            wait = retry_after(resp.status, resp.headers)
            if wait is not None and not last:
                time.sleep(wait)
                continue
            if resp.status >= 500 and not last:
                time.sleep(1 + attempt)
                continue
            break
        assert resp is not None
        if self.level >= 4 and blocked_reason(resp.status, resp.headers, resp.content):
            if self._clear(_with_query(url, params)):
                resp = self._send(url, params, headers, auth)
            if blocked_reason(resp.status, resp.headers, resp.content):
                page = self.page_fallback.get(_with_query(url, params))
                if page is not None and page.status < 400:
                    return page  # the browser got the page even if plain requests can't
        return resp

    def check(self, resp: Resp | StreamResp, body: bytes | str = b"") -> None:
        """Raise Blocked for a refusal, SourceError for other HTTP errors."""
        if isinstance(resp, Resp):
            body = resp.content
        reason = blocked_reason(resp.status, resp.headers, body)
        if reason:
            raise Blocked(resp.url, resp.status, reason, self.level)
        if resp.status == 429:
            host = urlsplit(resp.url).hostname
            raise SourceError(
                f"{host} is rate-limiting requests (429). Try again in a minute.", status=429
            )
        if resp.status >= 400:
            raise SourceError(
                f"{resp.status} {resp.reason} for {resp.url}".replace("  ", " "), status=resp.status
            )

    @contextmanager
    def stream(
        self, url: str, params: Any = None, headers: Any = None, auth: Any = None
    ) -> Iterator[StreamResp]:
        """A streaming GET for downloads and probes. Blocks are retried after clearance."""
        self._before(url)
        url, params = merge_query(url, params)
        self._origin = urlsplit(url).hostname
        if self.level <= 2:
            try:
                with self._httpx().stream(
                    "GET", url, params=params, headers=headers, auth=auth
                ) as r:
                    yield StreamResp(
                        r.status_code,
                        str(r.url),
                        _lower(r.headers),
                        r.iter_bytes(256 * 1024),
                        r.encoding,
                        r.reason_phrase,
                    )
            except httpx.TransportError as exc:
                raise SourceError(f"Request failed: {exc}") from exc
            return
        resp = self._curl_stream(url, params, headers, auth)
        try:
            if self.level >= 4 and blocked_reason(resp.status, resp.headers, resp.peek()):
                full = _with_query(url, params)
                if self._clear(full):
                    resp.chunks.close()  # type: ignore[attr-defined]
                    resp = self._curl_stream(url, params, headers, auth)
                page = self.page_fallback.get(full)
                if blocked_reason(resp.status, resp.headers, resp.peek()) and page is not None:
                    if page.status < 400:
                        resp = StreamResp(
                            page.status, page.url, page.headers, iter([page.content]), "utf-8"
                        )
            yield resp
        finally:
            close = getattr(resp.chunks, "close", None)
            if close:
                close()

    def _curl_stream(self, url: str, params: Any, headers: Any, auth: Any) -> StreamResp:
        try:
            r = self._curl_get(url, params, headers, auth, stream=True)
        except self._transport_errors() as exc:
            raise SourceError(f"Request failed: {exc}") from exc

        def chunks() -> Iterator[bytes]:
            try:
                yield from r.iter_content(256 * 1024)
            finally:
                r.close()

        return StreamResp(r.status_code, str(r.url), _lower(r.headers), chunks(), r.encoding)

    # -- levels 4-5: let the stealth browser through, then reuse its cookies

    def _clear(self, url: str) -> bool:
        """Open url in the stealth browser; keep its cookies and User-Agent. True if new."""
        host = urlsplit(url).netloc
        if host in self._cleared:
            return False
        self._cleared.add(host)
        page = stealth_fetch(url, solve=self.level >= 5, proxy=self._proxy(), timeout=self.timeout)
        self.page_fallback[url] = page
        session = self._session()
        for c in page.cookies:
            session.cookies.set(c["name"], c["value"], domain=c.get("domain") or "")
        self._browser_ua = page.user_agent or self._browser_ua
        return True

    # -- browser sources

    def render(self, url: str, wait_for: str | None = None) -> str:
        """The page's HTML after JavaScript ran."""
        self._before(url)
        if self.level >= 4:
            page = stealth_fetch(
                url,
                solve=self.level >= 5,
                wait_for=wait_for,
                proxy=self._proxy(),
                timeout=self.timeout,
            )
            self.check(page)
            return page.text
        return playwright_render(url, wait_for, self.level, self._proxy(), self.timeout)


def _with_query(url: str, params: Any) -> str:
    if not params:
        return url
    return url + ("&" if "?" in url else "?") + urlencode(params)


# ---- browsers ----------------------------------------------------------------------


def playwright_render(
    url: str, wait_for: str | None, level: int, proxy: str | None, timeout: float
) -> str:
    """Plain headless Chromium (levels 1-3). Honest User-Agent below level 3."""
    try:
        from playwright.sync_api import Error, sync_playwright
    except Exception as exc:
        raise SourceError(SETUP_HINT) from exc
    ms = int(timeout * 1000)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, proxy={"server": proxy} if proxy else None)
            try:
                if level >= 3:
                    ua = (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        f"(KHTML, like Gecko) Chrome/{browser.version} Safari/537.36"
                    )
                else:
                    ua = f"{USER_AGENT} HeadlessChrome/{browser.version}"
                page = browser.new_page(user_agent=ua)
                response = page.goto(url, wait_until="domcontentloaded", timeout=ms)
                status = response.status if response else 200
                headers = _lower(response.headers) if response else {}
                try:  # let scripts fetch their data; busy pages never go fully quiet
                    page.wait_for_load_state("networkidle", timeout=15000)
                except Error:
                    pass
                if status < 400 and wait_for:
                    try:
                        page.wait_for_selector(wait_for, timeout=ms // 2)
                    except Error:
                        pass  # report "no tables" later rather than a timeout
                html = page.content()
            finally:
                browser.close()
    except SourceError:
        raise
    except Exception as exc:  # Playwright raises many kinds
        text = str(exc)
        if "Executable doesn't exist" in text or "playwright install" in text:
            raise SourceError(SETUP_HINT) from exc
        first = text.splitlines()[0] if text else type(exc).__name__
        raise SourceError(f"The browser couldn't load the page: {first}") from exc
    reason = blocked_reason(status, headers, html)
    if reason:
        raise Blocked(url, status, reason, level)
    if status >= 400:
        raise SourceError(f"{status} for {url}")
    return html


def stealth_fetch(
    url: str,
    *,
    solve: bool,
    wait_for: str | None = None,
    proxy: str | None = None,
    timeout: float = 90,
) -> Resp:
    """Scrapling's StealthyFetcher (levels 4-5). Returns the page plus its cookies."""
    try:
        from scrapling.fetchers import StealthyFetcher
    except Exception as exc:
        raise SourceError(SETUP_HINT) from exc
    logging.getLogger("scrapling").setLevel(logging.WARNING)
    kwargs: dict[str, Any] = {
        "headless": True,
        "solve_cloudflare": solve,
        "hide_canvas": True,
        "block_webrtc": True,
        "google_search": True,
        "network_idle": False,
        "wait": 1500,
        "timeout": int(max(timeout, 60) * 1000),
        "retries": 3 if solve else 1,
    }
    if wait_for:
        kwargs["wait_selector"] = wait_for
    if proxy:
        kwargs["proxy"] = proxy
    try:
        page = StealthyFetcher.fetch(url, **kwargs)
    except Exception as exc:
        text = str(exc)
        if "Executable doesn't exist" in text or "install" in text.lower():
            raise SourceError(SETUP_HINT) from exc
        first = text.splitlines()[0] if text else type(exc).__name__
        raise SourceError(f"The stealth browser couldn't load the page: {first}") from exc
    cookies = page.cookies
    if isinstance(cookies, dict):
        cookies = [{"name": k, "value": v} for k, v in cookies.items()]
    return Resp(
        int(page.status),
        str(page.url),
        _lower(page.headers or {}),
        page.body,
        "utf-8",
        str(page.reason or ""),
        cookies=[c for c in cookies or [] if "name" in c and "value" in c],
        user_agent=_lower(page.request_headers or {}).get("user-agent"),
    )
