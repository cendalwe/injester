"""Shared by every source type: errors, URL placeholders, HTTP client, auth."""

from __future__ import annotations

import re
from typing import Any

from injester import secrets
from injester._meta import SERVER_URL, __version__
from injester.catalog.models import placeholders

# An honest, identifying User-Agent (Wikimedia and others ask for one).
USER_AGENT = f"injester/{__version__} (+{SERVER_URL})"


class SourceError(Exception):
    """A user-facing failure while fetching a source. Keys never show in it."""

    def __init__(self, *args: object, status: int | None = None):
        super().__init__(*(secrets.redact(str(a)) for a in args))
        self.status = status  # the HTTP status, when a response caused it


def fill_url(template: str, params: dict[str, Any], web: bool = True) -> tuple[str, dict[str, Any]]:
    """Fill {placeholders} from params. Returns (url, params left for the query).
    web=True (every HTTP source type) refuses anything but an http(s) link, so a
    magnet can't slip in through a placeholder or a mistyped source type."""
    names = placeholders(template)
    missing = [n for n in names if params.get(n) in (None, "")]
    if missing:
        raise SourceError(f"Missing value for {', '.join(missing)}: use -p {missing[0]}=…")
    if names == [""]:  # a bare {} in the url
        raise SourceError("Name the placeholder in the url, e.g. {year} instead of {}")
    url = template.format(**{n: params[n] for n in names})
    if web and not re.match(r"^https?://", url.strip(), re.I):
        if url.strip().lower().startswith("magnet:") or url.strip().lower().endswith(".torrent"):
            raise SourceError(
                'That\'s a torrent link: it needs type = "torrent" and the torrent add-on '
                "(injester setup torrent)."
            )
        raise SourceError(f"{url[:80]} isn't a web link (http:// or https://).")
    rest = {k: v for k, v in params.items() if k not in names}
    return url, rest


def apply_auth(
    spec: dict[str, Any] | None, headers: dict[str, str], params: dict[str, Any]
) -> tuple[str, str] | None:
    """Put the key from .env where the API expects it. Never logs the value.
    Returns (user, password) for basic auth, which works with every fetch level."""
    if not spec:
        return None
    name = spec.get("key_env")
    if not name:
        raise SourceError('This source\'s auth needs key_env = "NAME_OF_THE_KEY_IN_DOTENV"')
    key = secrets.get(name)
    if not key:
        raise SourceError(str(secrets.MissingKey(name)))
    kind = spec.get("type", "bearer")
    if kind == "bearer":
        headers["Authorization"] = f"Bearer {key}"
    elif kind == "header":
        headers[spec.get("name", "X-Api-Key")] = key
    elif kind == "query":
        params[spec.get("name", "api_key")] = key
    elif kind == "basic":
        user, sep, password = key.partition(":")
        if not sep:
            raise SourceError(f"For basic auth, {name} must look like user:password")
        return (user, password)
    else:
        raise SourceError(f"Unknown auth type {kind!r}: use bearer, header, query or basic")
    return None
