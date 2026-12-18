import pytest

from injester import paths
from injester.cli import retrieve


@pytest.fixture(autouse=True)
def wide_console(monkeypatch):
    """Print without wrapping, so assertions on output don't depend on path lengths."""
    monkeypatch.setattr(retrieve.console, "width", 1000)


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path_factory, monkeypatch):
    """Never read or write the real config/cache/state folders (or sources.toml)."""
    base = tmp_path_factory.mktemp("home")
    for name in ("config", "cache", "state", "data"):
        (base / name).mkdir()
        monkeypatch.setattr(paths, f"{name}_dir", lambda n=name: base / n)
    for var in ("KAGGLE_USERNAME", "KAGGLE_KEY", "MYAPI_KEY"):
        monkeypatch.delenv(var, raising=False)
    return base


@pytest.fixture(autouse=True)
def no_pings(monkeypatch):
    """Health pings never reach the network in tests; a test that wants them patches
    health.ping_url itself. Returns the list of URLs that would have been pinged."""
    from injester import health

    seen: list[str] = []

    def fake(url, timeout=8.0):
        seen.append(url)
        return None

    monkeypatch.setattr(health, "ping_url", fake)
    return seen
