"""Yahoo Finance routes and the transforms they use, against recorded answers (no network)."""

import json

import httpx

from injester.catalog import loader
from injester.catalog.models import Route
from injester.sources import api

SOURCES = {s.id: s for s in loader.parse(loader.load_raw())}
YAHOO = SOURCES["yahoo-finance"]

# Trimmed from a real answer of /v8/finance/chart/AAPL?range=5d&interval=1d&events=div,splits
CHART = {
    "chart": {
        "result": [
            {
                "meta": {
                    "currency": "USD",
                    "symbol": "AAPL",
                    "regularMarketPrice": 251.3,
                    "regularMarketTime": 1797541201,
                    "firstTradeDate": 345479400,
                },
                "timestamp": [1797258600, 1797345000],
                "events": {
                    "dividends": {"1797258600": {"amount": 0.26, "date": 1797258600}},
                    "splits": {
                        "1598880600": {
                            "date": 1598880600,
                            "numerator": 4.0,
                            "denominator": 1.0,
                            "splitRatio": "4:1",
                        }
                    },
                },
                "indicators": {
                    "quote": [
                        {
                            "open": [248.1, 250.0],
                            "high": [251.0, 252.4],
                            "low": [247.2, 249.5],
                            "close": [250.4, 251.3],
                            "volume": [41000000, 39000000],
                        }
                    ],
                    "adjclose": [{"adjclose": [250.4, 251.3]}],
                },
            }
        ],
        "error": None,
    }
}


def _fetch(route: str, answer, **values):
    seen: list[str] = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json=answer)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    rows = api.fetch(YAHOO, YAHOO.routes[route], values, client=client)
    return rows, seen


def test_history_is_one_row_per_day_with_dates():
    rows, seen = _fetch("history", CHART, symbol="AAPL")
    assert "/v8/finance/chart/AAPL?range=1y&interval=1d" in seen[0]
    assert rows == [
        {
            "timestamp": "2026-12-14T14:30:00Z",
            "open": 248.1,
            "high": 251.0,
            "low": 247.2,
            "close": 250.4,
            "volume": 41000000,
            "adjclose": 250.4,
        },
        {
            "timestamp": "2026-12-15T14:30:00Z",
            "open": 250.0,
            "high": 252.4,
            "low": 249.5,
            "close": 251.3,
            "volume": 39000000,
            "adjclose": 251.3,
        },
    ]


def test_dividends_and_splits_become_rows():
    rows, _ = _fetch("dividends", CHART, symbol="AAPL")
    assert rows == [{"amount": 0.26, "date": "2026-12-14T14:30:00Z"}]
    rows, _ = _fetch("splits", CHART, symbol="AAPL")
    assert rows[0]["splitRatio"] == "4:1" and rows[0]["date"] == "2020-08-31T13:30:00Z"


def test_a_symbol_without_dividends_gives_no_rows_not_an_error():
    answer = json.loads(json.dumps(CHART))
    del answer["chart"]["result"][0]["events"]
    rows, _ = _fetch("dividends", answer, symbol="BRK-B")
    assert rows == []


def test_quote_is_one_row():
    rows, _ = _fetch("quote", CHART, symbol="AAPL")
    assert len(rows) == 1 and rows[0]["regularMarketPrice"] == 251.3
    assert rows[0]["firstTradeDate"] == "1980-12-12T14:30:00Z"


def test_search_lists_the_quotes():
    answer = {"count": 1, "quotes": [{"symbol": "AAPL", "shortname": "Apple Inc."}]}
    rows, seen = _fetch("search", answer, query="apple")
    assert rows == [{"symbol": "AAPL", "shortname": "Apple Inc."}]
    assert "q=apple" in seen[0]


def test_unix_times_in_seconds_and_milliseconds():
    assert api.iso_time(0) == "1970-01-01T00:00:00Z"
    assert api.iso_time(1700000000) == api.iso_time(1700000000000) == "2023-11-14T22:13:20Z"
    for other in ("2024-01-01", None, True, 1e300):
        assert api.iso_time(other) == other


def test_columns_without_extra_paths_still_work():
    route = Route(name="x", transform="columns", transform_keys=["missing.path"])
    assert api.to_rows({"t": [1, 2], "v": [3, 4]}, route) == [{"t": 1, "v": 3}, {"t": 2, "v": 4}]
    assert api.to_rows([1, 2], route) == []


def test_coingecko_times_are_dates_now():
    cg = SOURCES["coingecko"]
    answer = {"prices": [[1700000000000, 37000.5]]}
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=answer)))
    rows = api.fetch(cg, cg.routes["history"], {"coin": "bitcoin"}, client=client)
    assert rows == [{"time": "2023-11-14T22:13:20Z", "price": 37000.5}]
