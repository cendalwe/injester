# OpenBB add-on

[OpenBB](https://github.com/OpenBB-finance/OpenBB), by OpenBB Inc. and its contributors, brings hundreds of financial and economic data providers under one interface: central banks, statistics offices, exchanges, regulators. The add-on lets inJester run OpenBB's commands and save what they return like any other dataset. The credit for OpenBB and its providers is theirs.

```sh
injester setup openbb        # or /setup openbb in the shell
```

Setup shows a notice with the credits and licenses, and installs only after you type `yes`. OpenBB goes into its own folder (inJester's data folder, `openbb/`), with its own Python 3.10 to 3.13: about 900 MB, once. If no such Python is found, setup says how to get one (`uv python install 3.12`).

## Use

```text
/openbb                                   OpenBB's command groups, with how many commands each has
/openbb treasury rates                    find commands; pick one by number
/openbb federal_reserve.treasury_rates start_date=2024-01-01
/openbb fred.economy.fred_series symbol=GDP --save econ/fred/gdp
```

On the command line it's `injester openbb …`, with options as `key=value` words or `-p key=value`. The options are the command's own (see [OpenBB's docs](https://docs.openbb.co/)); dates are `YYYY-MM-DD`.

A run saves its rows as CSV or JSON, like `/get`: the folder is `openbb-<command>/`, and the options you gave are in the file name (`fred_series_symbol-GDP_<time>.csv`). Running it again asks before replacing the file, keeps the old version in the change history, and builds the command's integrity score (`/health`).

`--save group/source/name` also keeps it as one of your sources, so `/get` runs it again:

```toml
[sources.fred]
type = "openbb"

[sources.fred.routes.gdp]
command = "fred.economy.fred_series"
params = { symbol = "GDP" }
```

`type = "openbb"` works in packs too. A pack's commands can only name OpenBB commands (lowercase names separated by dots), never anything else in Python.

## Keys

Most of OpenBB's providers need no key. For those that do, put the key in your `.env` under the name OpenBB uses, in capitals: `fred_api_key` becomes `FRED_API_KEY` (the same name inJester's own FRED source uses), `eia_api_key` becomes `EIA_API_KEY`. inJester hands OpenBB only `.env` names that end in `_API_KEY`, `_APP_TOKEN` or `_TOKEN`, and OpenBB's side keeps only those that match one of its credentials. A key never goes into a file name or a message.

## How it works

inJester contains no OpenBB code and doesn't import it. It starts OpenBB's own Python with a small bridge script, sends the command as JSON, and reads the rows back from a temporary file. There's no time limit: Ctrl-C stops a run, and OpenBB with it. Errors from OpenBB or a provider are shown as they are, with keys hidden: for example `Missing credential 'fred_api_key'`, or a 403 from a provider that blocks automated requests.

## Licenses

OpenBB is **Apache-2.0**, like inJester. The `openbb` package the add-on installs brings only Apache-2.0 extensions.

Some optional OpenBB provider extensions that you may add yourself are **AGPL-3.0**: yfinance, FMP, Polygon, Benzinga, Intrinio, Tiingo, EconDB, Alpha Vantage and others. Install one into OpenBB's folder (`uv pip install --python <openbb folder>/bin/python openbb-yfinance`; `injester doctor` shows the folder) and its commands show up in `/openbb`. It stays in OpenBB's folder, runs in OpenBB's process, and keeps its own license. Each data provider's terms apply to its data.

## Remove

Delete the `openbb/` folder in inJester's data folder (`injester doctor` shows where it is) and the `openbb = …` line under `[addons]` in `config.toml`.
