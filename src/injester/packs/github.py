"""Read packs from a public GitHub repo without cloning it.

Three kinds of request: the repo (for its default branch, when no ref was given), the
commit the ref points at, and the file list of that commit (git/trees, recursive). Then
only the `*.injester.toml` files are downloaded, raw. No token is sent: public repos
only for now, within GitHub's limit of 60 unauthenticated API requests an hour.
"""

from __future__ import annotations

import time
from urllib.parse import quote

import httpx

from injester.packs.remote import (
    GITHUB_API,
    GITHUB_RAW,
    PRIVATE_NOTE,
    Found,
    NotFound,
    RemoteError,
    Spec,
    download,
)
from injester.packs.verify import SUFFIX

API_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}


def _limit_message(resp: httpx.Response) -> str | None:
    if resp.status_code in (403, 429) and resp.headers.get("x-ratelimit-remaining") == "0":
        reset = resp.headers.get("x-ratelimit-reset", "")
        when = time.strftime("%H:%M", time.localtime(int(reset))) if reset.isdigit() else "later"
        return (
            f"GitHub's limit for anonymous requests (60 an hour) was reached. Try again at {when}."
        )
    return None


def _get(http: httpx.Client, path: str, repo: str, accept: str | None = None) -> httpx.Response:
    headers = dict(API_HEADERS)
    if accept:
        headers["Accept"] = accept
    resp = http.get(f"{GITHUB_API}{path}", headers=headers)
    limited = _limit_message(resp)
    if limited:
        raise RemoteError(limited)
    if resp.status_code in (401, 403, 404):
        raise RemoteError(f"Couldn't read {repo}: {PRIVATE_NOTE}")
    return resp


def resolve(http: httpx.Client, repo: str, ref: str) -> tuple[str, str]:
    """(ref, commit SHA): the default branch when ref is empty."""
    if not ref:
        resp = _get(http, f"/repos/{repo}", repo)
        resp.raise_for_status()
        ref = resp.json().get("default_branch") or "main"
    resp = http.get(
        f"{GITHUB_API}/repos/{repo}/commits/{quote(ref, safe='')}",
        headers={**API_HEADERS, "Accept": "application/vnd.github.sha"},
    )
    limited = _limit_message(resp)
    if limited:
        raise RemoteError(limited)
    if resp.status_code in (404, 422):
        # The repo may exist with no such ref, or not be readable at all.
        check = http.get(f"{GITHUB_API}/repos/{repo}", headers=API_HEADERS)
        if check.status_code == 200:
            raise RemoteError(f"{repo} has no branch, tag or commit named {ref!r}")
        raise RemoteError(f"Couldn't read {repo}: {PRIVATE_NOTE}")
    resp.raise_for_status()
    sha = resp.text.strip()
    if len(sha) < 40:
        raise RemoteError(f"GitHub gave no commit for {repo}@{ref}")
    return ref, sha


def list_packs(http: httpx.Client, repo: str, sha: str, path: str) -> list[str]:
    """Paths of the packs at or under `path` in the commit."""
    if path.endswith(SUFFIX):
        return [path]
    tree = f"{sha}:{path}" if path else sha  # a folder's own tree: smaller, never truncated
    resp = _get(http, f"/repos/{repo}/git/trees/{quote(tree, safe=':')}?recursive=1", repo)
    if resp.status_code == 404 and path:
        raise RemoteError(f"{repo} has no folder {path!r}")
    resp.raise_for_status()
    body = resp.json()
    prefix = f"{path}/" if path else ""
    found = [
        prefix + e["path"]
        for e in body.get("tree", [])
        if e.get("type") == "blob" and e.get("path", "").endswith(SUFFIX)
    ]
    if body.get("truncated") and not found:
        raise RemoteError(
            f"{repo} is too large to list at once: name the folder, e.g. {repo}/packs"
        )
    return sorted(found)


def fetch(spec: Spec, http: httpx.Client, only: set[str] | None = None) -> list[Found]:
    repo, path = spec.location, spec.path.strip("/")
    ref, sha = resolve(http, repo, spec.ref)
    if only is not None:
        out = []
        for p in sorted(only):
            try:
                out.append(_one(http, repo, p, ref, sha))
            except NotFound:
                pass  # gone from the repo: the update reports it
        return out
    paths = list_packs(http, repo, sha, path)
    if not paths:
        where = f"{repo}/{path}" if path else repo
        raise RemoteError(f"No *{SUFFIX} packs in {where}@{ref}")
    return [_one(http, repo, p, ref, sha) for p in paths]


def _one(http: httpx.Client, repo: str, path: str, ref: str, sha: str) -> Found:
    data = download(http, f"{GITHUB_RAW}/{repo}/{sha}/{quote(path)}", f"{repo}/{path}")
    origin = {"kind": "github", "repo": repo, "path": path, "ref": ref, "commit": sha}
    return Found(data, origin, f"{repo}/{path}")
