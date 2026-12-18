import os
import time

import pytest

from injester import paths
from injester.catalog.models import Item, Route, Source
from injester.cli import retrieve
from injester.export import outdir, sync
from injester.sources import dispatch

# ---- replacing files ---------------------------------------------------------------


def test_replace_file_swaps_in_the_whole_new_version(tmp_path):
    target, fresh = tmp_path / "t.csv", tmp_path / "n.csv"
    target.write_text("old\n", encoding="utf-8")
    fresh.write_text("new, longer\n", encoding="utf-8")
    stats = sync.replace_file(target, fresh)
    assert target.read_text(encoding="utf-8") == "new, longer\n"
    assert stats.updated == [target]
    assert not list(tmp_path.glob(".*injester-new"))  # the side file is gone


def test_a_failed_swap_leaves_the_old_file_whole(tmp_path, monkeypatch):
    target, fresh = tmp_path / "t.csv", tmp_path / "n.csv"
    target.write_text("old\n", encoding="utf-8")
    fresh.write_text("new\n", encoding="utf-8")

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(sync.os, "replace", boom)
    with pytest.raises(OSError):
        sync.replace_file(target, fresh)
    assert target.read_text(encoding="utf-8") == "old\n"
    assert not list(tmp_path.glob(".*injester-new"))


def test_identical_file_is_not_written(tmp_path):
    target, fresh = tmp_path / "t", tmp_path / "n"
    target.write_bytes(b"same")
    fresh.write_bytes(b"same")
    os.utime(target, (1_000_000, 1_000_000))
    stats = sync.replace_file(target, fresh)
    assert target.stat().st_mtime == 1_000_000
    assert stats.unchanged


def _folders(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    (old / "sub").mkdir(parents=True)
    (new / "deep").mkdir(parents=True)
    (old / "a.csv").write_text("1\n", encoding="utf-8")
    (old / "sub" / "notes.csv").write_text("x\n", encoding="utf-8")
    (new / "a.csv").write_text("2\n", encoding="utf-8")
    (new / "deep" / "b.csv").write_text("b\n", encoding="utf-8")
    return old, new


def test_sync_dir_keeps_files_by_default(tmp_path):
    old, new = _folders(tmp_path)
    stats = sync.sync_dir(old, new)
    assert (old / "a.csv").read_text(encoding="utf-8") == "2\n"
    assert (old / "deep" / "b.csv").read_text(encoding="utf-8") == "b\n"
    assert (old / "sub" / "notes.csv").exists()
    assert [p.name for p in stats.kept] == ["notes.csv"] and not stats.removed


def test_sync_dir_exact_removes_what_the_download_lacks(tmp_path, monkeypatch):
    from injester import settings

    settings.set_sync_mode("exact")
    assert settings.sync_mode() == "exact"
    old, new = _folders(tmp_path)
    stats = sync.sync_dir(old, new)
    assert not (old / "sub").exists()
    assert [p.name for p in stats.removed] == ["notes.csv"]
    assert [p.name for p in stats.updated] == ["a.csv"]
    assert [p.name for p in stats.added] == ["b.csv"]


def test_staging_is_removed_after_success_and_errors(isolated_dirs):
    with sync.staging() as d:
        (d / "x").write_text("data", encoding="utf-8")
    assert not d.exists()
    with pytest.raises(KeyboardInterrupt), sync.staging() as d2:
        raise KeyboardInterrupt
    assert not d2.exists()
    base = paths.cache_dir() / "staging"
    stale = base / "old-run"
    stale.mkdir()
    old = time.time() - sync.STALE_SECONDS - 10
    os.utime(stale, (old, old))
    with sync.staging():
        pass
    assert list(base.iterdir()) == []  # a killed run's leftovers are swept too


# ---- downloads ---------------------------------------------------------------------


def _api_item():
    return Item(
        Source(code="U0001", id="treasury", name="Treasury", local=True),
        Route(name="debt", url="https://x.test/{year}"),
    )


@pytest.fixture
def rows(monkeypatch):
    state = {"value": 1, "calls": 0}

    def fetch(item, values, level=None, notes=None):
        state["calls"] += 1
        return [{"year": values.get("year", ""), "v": state["value"]}]

    monkeypatch.setattr(dispatch, "fetch_rows", fetch)
    return state


def answer(monkeypatch, *replies):
    it = iter(replies)
    monkeypatch.setattr(retrieve.Prompt, "ask", lambda *a, **k: next(it))


def saved(tmp_path):
    return sorted(p.name for p in (tmp_path / "U0001-treasury").iterdir())


def test_second_download_asks_and_enter_keeps(tmp_path, rows, monkeypatch, capsys):
    first = retrieve.download(_api_item(), tmp_path, "csv", {"year": "2024"})
    answer(monkeypatch, "")
    again = retrieve.download(_api_item(), tmp_path, "csv", {"year": "2024"})
    assert again == first and len(saved(tmp_path)) == 1
    assert rows["calls"] == 1  # nothing downloaded
    out = capsys.readouterr().out
    assert "already exists in" in out and "Kept" in out


def test_yes_updates_the_same_file(tmp_path, rows, monkeypatch, capsys):
    first = retrieve.download(_api_item(), tmp_path, "csv", {"year": "2024"})
    rows["value"] = 2
    answer(monkeypatch, "YES")
    again = retrieve.download(_api_item(), tmp_path, "csv", {"year": "2024"})
    assert again == first and len(saved(tmp_path)) == 1
    assert first.read_text(encoding="utf-8").splitlines()[1] == "2024,2"
    assert "Updated" in capsys.readouterr().out
    assert list((paths.cache_dir() / "staging").iterdir()) == []


def test_unchanged_data_says_up_to_date(tmp_path, rows, capsys):
    retrieve.download(_api_item(), tmp_path, "csv", {"year": "2024"})
    retrieve.download(_api_item(), tmp_path, "csv", {"year": "2024"}, yes=True)
    assert "Already up to date" in capsys.readouterr().out


def test_keep_flag_and_other_formats(tmp_path, rows):
    retrieve.download(_api_item(), tmp_path, "csv", {"year": "2024"})
    retrieve.download(_api_item(), tmp_path, "csv", {"year": "2024"}, keep=True)
    assert rows["calls"] == 1
    retrieve.download(_api_item(), tmp_path, "json", {"year": "2024"}, keep=True)
    assert len(saved(tmp_path)) == 2  # json is a different file


def test_range_asks_with_all_and_none(tmp_path, rows, monkeypatch, capsys):
    retrieve.download(_api_item(), tmp_path, "csv", {"year": "2021..2023"})
    assert rows["calls"] == 3
    answer(monkeypatch, "no", "all")  # keep 2021, replace 2022 and the rest
    retrieve.download(_api_item(), tmp_path, "csv", {"year": "2021..2024"})
    assert rows["calls"] == 3 + 3  # 2022, 2023 updated; 2024 is new
    assert len(saved(tmp_path)) == 4
    assert "3 saved, 1 kept" in capsys.readouterr().out
    answer(monkeypatch, "none")
    retrieve.download(_api_item(), tmp_path, "csv", {"year": "2021..2024"})
    assert rows["calls"] == 6


def test_labels_and_plain_names_never_match_each_other(tmp_path):
    item = _api_item()
    folder = tmp_path / "U0001-treasury"
    folder.mkdir()
    (folder / "debt_year-2021_20260101-000000.csv").write_text("x", encoding="utf-8")
    assert outdir.existing_file(tmp_path, item, "csv") is None
    assert outdir.existing_file(tmp_path, item, "csv", "year-2021").name.startswith("debt_year")
    (folder / "debt_20260101-000000.csv").write_text("x", encoding="utf-8")
    (folder / "debt_20261201-000000.csv").write_text("x", encoding="utf-8")
    assert outdir.existing_file(tmp_path, item, "csv").name == "debt_20261201-000000.csv"


# ---- file sources -----------------------------------------------------------------


def _file_item():
    return Item(
        Source(code="U0002", id="pt", name="PT", type="file", local=True),
        Route(name="revenue", url="https://x.test/{year}"),
    )


@pytest.fixture
def file_fetch(monkeypatch):
    state = {"content": "a\n1\n", "calls": 0, "names": ["data.csv"]}

    def fetch_files(item, values, folder, confirm, notes, level=None):
        state["calls"] += 1
        folder.mkdir(parents=True, exist_ok=True)
        out = []
        for name in state["names"]:
            (folder / name).write_text(state["content"], encoding="utf-8")
            out.append(folder / name)
        return out

    monkeypatch.setattr(dispatch, "fetch_files", fetch_files)
    return state


def test_file_source_updates_its_folder(tmp_path, file_fetch, monkeypatch):
    first = retrieve.download(_file_item(), tmp_path, "csv", {"year": "2024"})
    file_fetch["content"] = "a\n2\n"
    file_fetch["names"] = ["data.csv", "extra.csv"]
    answer(monkeypatch, "yes")
    again = retrieve.download(_file_item(), tmp_path, "csv", {"year": "2024"})
    assert again == first
    assert (first / "data.csv").read_text(encoding="utf-8") == "a\n2\n"
    assert sorted(p.name for p in first.iterdir()) == ["data.csv", "extra.csv"]
    assert len(list((tmp_path / "U0002-pt").iterdir())) == 1  # no second folder


def test_file_range_reuses_its_folder_and_never_mixes_with_single_runs(
    tmp_path, file_fetch, monkeypatch
):
    first = retrieve.download(_file_item(), tmp_path, "csv", {"year": "2020"})
    single = first.with_name("revenue_year-2020_20260101-000000")  # an earlier day
    first.rename(single)
    base = retrieve.download(_file_item(), tmp_path, "csv", {"year": "2022..2023"})
    assert base != single  # a range doesn't sync into a single run's folder
    assert sorted(p.name for p in base.iterdir() if p.is_dir()) == ["year-2022", "year-2023"]
    calls = file_fetch["calls"]
    again = retrieve.download(_file_item(), tmp_path, "csv", {"year": "2022..2024"}, keep=True)
    assert again == base and file_fetch["calls"] == calls + 1  # only 2024 ran
    assert sorted(p.name for p in base.iterdir() if p.is_dir()) == [
        "year-2022",
        "year-2023",
        "year-2024",
    ]
    answer(monkeypatch, "")
    assert retrieve.download(_file_item(), tmp_path, "csv", {"year": "2020"}) == single
    assert (single / "data.csv").exists() and not (single / "year-2022").exists()


# ---- runs with different values are saved apart -----------------------------------


def _symbol_item():
    return Item(
        Source(code="U0003", id="yf", name="YF", local=True),
        Route(name="history", url="https://x.test/{symbol}?r={range}", params={"range": "1y"}),
    )


def test_different_values_never_overwrite_each_other(tmp_path, rows):
    aapl = retrieve.download(_symbol_item(), tmp_path, "csv", {"symbol": "AAPL"})
    eur = retrieve.download(_symbol_item(), tmp_path, "csv", {"symbol": "EURUSD=X"})
    longer = retrieve.download(_symbol_item(), tmp_path, "csv", {"symbol": "AAPL", "range": "5y"})
    assert aapl.name.startswith("history_symbol-AAPL_")
    assert eur.name.startswith("history_symbol-EURUSD-X_")
    assert longer.name.startswith("history_symbol-AAPL_range-5y_")
    assert len({aapl, eur, longer}) == 3 and rows["calls"] == 3
    again = retrieve.download(_symbol_item(), tmp_path, "csv", {"symbol": "AAPL"}, keep=True)
    assert again == aapl and rows["calls"] == 3  # the same values find their own file


def test_defaults_only_keep_the_plain_name(tmp_path, rows):
    item = Item(
        Source(code="U0004", id="d", name="D", local=True),
        Route(name="rates", url="https://x.test/{currency}", params={"currency": "USD"}),
    )
    assert retrieve.download(item, tmp_path, "csv", {}).name.startswith("rates_2")


def test_key_like_values_never_go_into_a_file_name(tmp_path, rows):
    path = retrieve.download(
        _symbol_item(), tmp_path, "csv", {"symbol": "AAPL", "api_key": "s3cr3t"}
    )
    assert "s3cr3t" not in path.name and "api_key" not in path.name


def test_file_runs_with_different_values_get_their_own_folders(tmp_path, file_fetch):
    a = retrieve.download(_file_item(), tmp_path, "csv", {"year": "2023"})
    b = retrieve.download(_file_item(), tmp_path, "csv", {"year": "2024"})
    assert a != b and a.name.startswith("revenue_year-2023_")
    assert outdir.existing_run_folder(tmp_path, _file_item(), label="year-2024") == b


def test_a_same_size_change_in_the_same_clock_tick_is_still_a_change(tmp_path):
    """Windows CI: filecmp.cmp cached "identical" by size and mtime, so a second download
    of the same size, written within one tick of a coarse clock, was skipped."""
    import os

    from injester.export import sync

    v1 = b"1,2023-03-01,ACME,100.00\n2,2023-05-10,Globex,250.00\n"
    v2 = b"2,2023-05-10,Globex,990.00\n4,2026-12-01,Hooli,12.00\n"
    assert len(v1) == len(v2)
    target, fresh = tmp_path / "data.csv", tmp_path / "fresh.csv"
    target.write_bytes(v1)
    fresh.write_bytes(v1)
    assert sync.replace_file(target, fresh).same == [target]
    tick = fresh.stat()
    fresh.write_bytes(v2)
    os.utime(fresh, ns=(tick.st_atime_ns, tick.st_mtime_ns))  # same size, same mtime
    assert sync.replace_file(target, fresh).updated == [target]
    assert target.read_bytes() == v2
