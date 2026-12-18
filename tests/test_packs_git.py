"""The generic git fallback, against a local repo (file:// allowed only in tests)."""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from injester.catalog import user_sources
from injester.cli import packs as cli
from injester.packs import gitrepo, remote

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

PACK = b'format = 1\nname = "w"\n[sources.wiki]\ntype = "table"\n[sources.wiki.routes.gdp]\nurl = "https://en.wikipedia.org/wiki/GDP"\n'


def _git(cwd, *args):
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "HOME": str(cwd),
        "PATH": os.environ.get("PATH", ""),
    }
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    src = tmp_path / "src"
    (src / "packs").mkdir(parents=True)
    (src / "packs" / "wiki.injester.toml").write_bytes(PACK)
    (src / "big.csv").write_text("a,b\n" * 1000, encoding="utf-8")
    (src / "injester.toml").write_text("not a pack", encoding="utf-8")
    _git(src, "init", "-q", "-b", "main")
    _git(src, "config", "uploadpack.allowFilter", "true")
    _git(src, "config", "uploadpack.allowAnySHA1InWant", "true")
    _git(src, "add", ".")
    _git(src, "commit", "-q", "-m", "one")
    _git(src, "tag", "v1")
    monkeypatch.setattr(gitrepo, "PROTOCOLS", ("https", "file"))
    return src


def _temp_dirs():
    import tempfile

    return set(Path(tempfile.gettempdir()).glob("injester-git-*"))


def test_reads_only_the_packs_and_cleans_up(repo):
    before = _temp_dirs()
    found = gitrepo.fetch(remote.Spec("git", repo.as_uri()))
    assert [f.origin["path"] for f in found] == ["packs/wiki.injester.toml"]
    assert found[0].data == PACK
    assert found[0].origin["ref"] == "main"
    assert found[0].origin["commit"] == _git(repo, "rev-parse", "HEAD")
    assert _temp_dirs() == before


def test_refs_paths_and_only(repo):
    assert len(gitrepo.fetch(remote.Spec("git", repo.as_uri(), "packs", "v1"))) == 1
    with pytest.raises(remote.RemoteError, match="No \\*.injester.toml packs"):
        gitrepo.fetch(remote.Spec("git", repo.as_uri(), "nothing-here"))
    assert gitrepo.fetch(remote.Spec("git", repo.as_uri()), only={"gone.injester.toml"}) == []


def test_errors_clean_up_too(repo, tmp_path):
    before = _temp_dirs()
    with pytest.raises(remote.RemoteError, match="no branch, tag or commit named 'nope'"):
        gitrepo.fetch(remote.Spec("git", repo.as_uri(), "", "nope"))
    with pytest.raises(remote.RemoteError, match="Private repos aren't supported yet"):
        gitrepo.fetch(remote.Spec("git", (tmp_path / "missing").as_uri()))
    assert _temp_dirs() == before


def test_only_https_by_default(repo, monkeypatch):
    monkeypatch.setattr(gitrepo, "PROTOCOLS", ("https",))
    with pytest.raises(remote.RemoteError):
        gitrepo.fetch(remote.Spec("git", repo.as_uri()))


def test_no_prompt_and_no_user_config(repo, monkeypatch, tmp_path):
    env = gitrepo._env(tmp_path)
    assert env["GIT_TERMINAL_PROMPT"] == "0" and env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["HOME"] == str(tmp_path) and env["GIT_ASKPASS"] == ""
    assert "credential.helper=" in gitrepo._config()
    monkeypatch.setenv("GIT_DIR", "/somewhere/else")
    assert "GIT_DIR" not in gitrepo._env(tmp_path)


def test_import_and_update_from_git(repo, monkeypatch):
    real = remote.fetch

    def fetch(spec, http=None, only=None):
        return gitrepo.fetch(spec, only) if spec.kind == "git" else real(spec, http, only)

    monkeypatch.setattr(remote, "fetch", fetch)
    url = repo.as_uri()
    monkeypatch.setattr(remote, "parse_spec", lambda text, cwd=None: remote.Spec("git", text))
    assert cli.run_import(url, to="wiki", yes=True) == ["wiki"]
    origin = user_sources.raw_sources()["wiki"]["origin"]
    assert origin["kind"] == "git" and origin["path"] == "packs/wiki.injester.toml"
    (repo / "packs" / "wiki.injester.toml").write_bytes(PACK.replace(b"GDP", b"Inflation"))
    _git(repo, "commit", "-qam", "two")
    assert cli.run_update("wiki", yes=True) == 1
    assert user_sources.raw_sources()["wiki"]["origin"]["commit"] == _git(repo, "rev-parse", "HEAD")


def test_clones_with_read_only_objects_are_removed(tmp_path):
    # git writes its objects read-only; Windows refuses to delete those unless the flag is cleared
    folder = tmp_path / "clone" / ".git" / "objects" / "ab"
    folder.mkdir(parents=True)
    obj = folder / "cdef"
    obj.write_bytes(b"x")
    os.chmod(obj, stat.S_IREAD)
    gitrepo.remove_tree(tmp_path / "clone")
    assert not (tmp_path / "clone").exists()
    gitrepo.remove_tree(tmp_path / "never-existed")  # never raises


def test_a_default_branch_that_looks_like_an_option_is_refused(repo, monkeypatch):
    """The server names the default branch: a name starting with - must never reach git
    as an option, and the temp folder still goes."""
    before = _temp_dirs()
    monkeypatch.setattr(gitrepo, "default_branch", lambda *a: "--upload-pack=touch")
    with pytest.raises(remote.RemoteError, match="isn't a branch"):
        gitrepo.fetch(remote.Spec("git", repo.as_uri()))
    assert _temp_dirs() == before


def test_fetch_ends_options_before_the_repo_and_ref(repo, monkeypatch):
    seen = []
    real = gitrepo._git

    def spy(args, *a, **kw):
        seen.append(args)
        return real(args, *a, **kw)

    monkeypatch.setattr(gitrepo, "_git", spy)
    gitrepo.fetch(remote.Spec("git", repo.as_uri(), "", "v1"))
    fetch = next(a for a in seen if a[0] == "fetch")
    assert fetch[-3:] == ["--end-of-options", "origin", "v1"]


def test_ctrl_c_during_git_stops_cleanly_and_removes_the_temp_folder(repo, monkeypatch):
    before = _temp_dirs()
    real = gitrepo.subprocess.run

    def run(args, **kw):
        if "fetch" in args:
            raise KeyboardInterrupt
        return real(args, **kw)

    monkeypatch.setattr(gitrepo.subprocess, "run", run)
    with pytest.raises(remote.RemoteError, match="Stopped"):
        gitrepo.fetch(remote.Spec("git", repo.as_uri(), "", "v1"))
    assert _temp_dirs() == before
