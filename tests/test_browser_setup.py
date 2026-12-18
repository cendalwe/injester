import builtins
import sys

import pytest

from injester.cli import setup
from injester.net import playwright_render
from injester.sources import browser
from injester.sources.common import SourceError


def test_render_without_playwright_explains_setup(monkeypatch):
    real_import = builtins.__import__

    def no_playwright(name, *args, **kwargs):
        if name.startswith("playwright"):
            raise ImportError("no playwright")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_playwright)
    assert browser.available() is False
    with pytest.raises(SourceError, match="injester setup browser"):
        playwright_render("https://example.org", None, 2, None, 10)


def test_install_command_for_uv_tool_keeps_editable_and_replaces_old_addons(tmp_path, monkeypatch):
    (tmp_path / "uv-receipt.toml").write_text(
        "[tool]\nrequirements = [\n"
        '  { name = "injester", editable = "/src/injester" },\n'
        '  { name = "scrapling", extras = ["fetchers"], specifier = ">=0.5" },\n'
        '  { name = "rich-extra" },\n]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(setup.shutil, "which", lambda name: "/usr/bin/uv")
    cmd = setup.install_command()
    assert cmd[:5] == ["/usr/bin/uv", "tool", "install", "--editable", "/src/injester"]
    assert "scrapling[fetchers]>=0.5" in cmd
    assert " ".join(cmd).count("scrapling") == 1  # the old entry was replaced, not kept
    assert cmd[-1] == "--reinstall" and "rich-extra" in cmd


def test_installing_torrent_keeps_the_browser_addon(tmp_path, monkeypatch):
    (tmp_path / "uv-receipt.toml").write_text(
        "[tool]\nrequirements = [\n"
        '  { name = "injester", editable = "/src/injester" },\n'
        '  { name = "scrapling", extras = ["fetchers"], specifier = ">=0.5" },\n]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(setup.shutil, "which", lambda name: "/usr/bin/uv")
    cmd = setup.install_command(setup.TORRENT_REQ)
    assert "scrapling[fetchers]>=0.5" in cmd and setup.TORRENT_REQ in cmd


def test_install_command_outside_uv_tool(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(setup.shutil, "which", lambda name: None)
    expected = [sys.executable, "-m", "pip", "install", "scrapling[fetchers]>=0.5"]
    assert setup.install_command() == expected
