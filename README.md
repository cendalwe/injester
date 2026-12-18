<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner-light.png">
    <img alt="inJester" src="docs/assets/banner-light.png" width="560">
  </picture>
</p>

<p align="center">
  <strong>Ingest anything.</strong> Search, scrape and fetch public data into clean files, from one terminal.
</p>

<p align="center">
  <a href="../../actions/workflows/ci.yml"><img alt="CI" src="../../actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-blue"></a>
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-blue">
  <img alt="Linux, macOS, Windows" src="https://img.shields.io/badge/os-linux%20%7C%20macos%20%7C%20windows-lightgrey">
</p>

<p align="center">
  <a href="#install">Install</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#your-own-sources">Your sources</a> ·
  <a href="#source-packs-share-your-sources">Source packs</a> ·
  <a href="#kaggle-and-hugging-face-from-the-terminal">Kaggle &amp; Hugging Face</a> ·
  <a href="#public-apis-2500-free-apis-one-keyword-away">public-apis</a> ·
  <a href="docs/catalog.md">Catalog</a>
</p>

---

Getting public data usually means a dozen browser tabs, a different API for every agency, a scraper you wrote at 2 a.m. and a folder of `final_v3.csv` files. **inJester replaces all of that with one command line.** Type a keyword, pick a result, and the data lands in your project folder, ready for pandas, R, Excel or DuckDB.

```text
> iris
┏━━━┳━━━━━━━┳━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━┓
┃ # ┃ match ┃ code        ┃ dataset         ┃ source                          ┃ health ┃
┡━━━╇━━━━━━━╇━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━┩
│ 1 │  100% │ PA0023 iris │ Iris            │ UCI Machine Learning Repository │   100% │
│ 2 │  100% │ PA0024 iris │ iris (datasets) │ Rdatasets                       │   100% │
│ 3 │  100% │ PA0025 iris │ iris            │ seaborn example datasets        │   100% │
└───┴───────┴─────────────┴─────────────────┴─────────────────────────────────┴────────┘
1-3 pick · next · previous · quit (1):
```

## Why inJester

- **The sources that matter, in one search.** A hand-checked catalog of 29 sources and 221 datasets: the [public-apis](https://github.com/public-apis/public-apis) directory of 2,500+ free APIs, the big aggregators (Hugging Face, Kaggle, Socrata, CKAN portals, HDX, Zenodo, Harvard Dataverse, data.europa.eu, Eurostat, Our World in Data), free finance and economics data (FRED, SEC EDGAR, US Treasury, Yahoo Finance, CoinGecko, the World Bank, the IMF, the ECB) and about 180 classic teaching datasets (iris, Titanic, mtcars, Palmer penguins, MNIST, ISLP, the Datasaurus Dozen…). Every route was run against the live service before it went in.
- **Any URL becomes a source.** Point `/add` at a CSV or ZIP download, a JSON API, a web page with tables or a JavaScript-heavy dashboard. inJester works out what it is and saves it. From then on it behaves exactly like a built-in source, with search, paging, year ranges and API keys handled for you.
- **Your sources are a file you can share.** Everything you add lives in a readable TOML file, organized your way (`USA/bls/qcew`). Export any part of it as a `*.injester.toml` **source pack**: a few bytes of URLs and settings, with no data and no keys. Your team imports it from a file, a URL, GitHub or any git server and gets the same sources. When you change the pack, they run one update.
- **Kaggle, Hugging Face and public-apis, searchable by keyword.** `/kaggle housing` and `/huggingface sentiment` search each site's own index from your terminal and show sizes, licenses and download counts; pick a number and it downloads. `/publicapis weather --free` finds every keyless weather API among 2,500+. No browser and no account are needed.
- **Google Sheets in one paste.** Paste the link to a public sheet and every tab comes back as its own CSV. No API key and no OAuth setup.
- **It tells you when data is wrong.** An integrity score for every source, a `/check` that catches empty, truncated or garbled files, and a local change history that shows which old records were quietly edited between downloads.
- **Scraping that escalates politely.** Five fetch levels, from "obey robots.txt, one request a second" up to a stealth browser that gets through Cloudflare checks. inJester asks before going above your setting and remembers what worked for each site.
- **Local, private and open source.** Your sources, keys, scores and history never leave your machine. There's no account, no telemetry and no server you depend on. Apache-2.0.

## Install

```sh
uv tool install injester      # or: pipx install injester
```

Python 3.10 or newer, on Linux, macOS or Windows. One-line installers that need no Python are on the way.

## Quick start

```sh
injester                    # open the shell: type a keyword, / for commands, @ for files
injester search gdp         # search, pick from 5 results per page, download
injester get PA0001 gdp     # download directly by code
injester init ./data        # save where this project's files go (injester.toml)
```

Tables from APIs and web pages are saved as **CSV or JSON**. File downloads keep their original format (CSV, Parquet, ZIP…). Each source gets its own folder, named by its permanent code, so a script that reads `out/PA0001-worldbank/` keeps working.

The full catalog, with every code and route, is in [docs/catalog.md](docs/catalog.md).

## Your own sources

Add any source with `/add` in the shell (or `injester add`). inJester probes the target, works out what kind of source it is, and saves it to your local `sources.toml`. Nothing is uploaded. Organize sources in your own hierarchy, **group / source / dataset**, with `--to`:

```sh
/add "https://data.bls.gov/cew/data/api/{year}/a/area/US000.csv"         --to USA/bls/qcew_national
/add "https://data.bls.gov/cew/data/api/{year}/a/area/{fips}000.csv"     --to USA/bls/qcew_state
/add "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v2/accounting/od/debt_to_penny" --to USA/treasury/debt_to_penny
/add "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"            --to USA/wikipedia/sp500
/add razvanmihaihanghicel/inflation-rates-by-country-and-region-19742019    --to world/kaggle/inflation
```

```text
> /sources
Your sources
└── USA
    ├── bls  U0001  file
    │   ├── qcew_national
    │   └── qcew_state
    └── treasury  U0002  api
        └── debt_to_penny
```

```sh
/get USA/treasury/debt_to_penny                 # by path (Tab completes it); or /get U0002 debt_to_penny
/get USA/bls/qcew_national -p year=2023
/get USA                                        # what's in a group
/get USA/bls/qcew_national year=2019..2023      # once per year: one file per value
/get USA/bls/qcew_state year=2023 fips=[06,36]  # a list (California, New York); months: 2024-01..2024-06
```

In `sources.toml`, `year = "?"` asks on every run (answer `2024`, `2021..2024` or `2021,2023`), and a range or a list there runs every time. `each = [{ state = "CA", fips = "06" }, { state = "NY", fips = "36" }]` runs exact pairs of values. When one value fails (say, a year that isn't published yet), the others still run.

Without `--to`, `/add` asks `Save as (group/source/name)` and suggests where the same site already lives. You can also edit the file by hand (`/sources edit`): a source's `group = "USA"` is its place in your hierarchy (`"USA/CA"` nests deeper), and the shell picks up changes at your next command. A broken hand edit never crashes anything; inJester tells you what's wrong and where.

Pages drawn by JavaScript need the optional browser add-on: `injester setup browser`. For APIs that need a key, such as FRED, OpenFEC or a paid provider, see [docs/keys.md](docs/keys.md).

## Source packs: share your sources

A source pack is a small `<name>.injester.toml` file that holds the origins of your sources (URLs, parameters and settings). It never holds the data and it never holds keys, so it's safe to commit, email or publish. A whole research project's data pipeline fits in a file you can review in a pull request.

```sh
injester export USA              # writes usa.injester.toml from your USA group
injester verify usa.injester.toml
injester import ana/packs        # import from a file, a URL or a GitHub repo
injester import --update -a      # pull the latest version of everything you imported
```

In the shell, `/discover ana/packs` lets you search and run a repo's sources for the session without importing anything. Packs are read from GitHub without cloning, and from any other git server (GitLab, Bitbucket, Azure DevOps…) by its `https://` address.

Packs are data only: inJester never runs anything from one. Every pack goes through a strict verifier before inJester reads a single source from it, and an import preview shows every host a pack downloads from and every key name it needs. Updates flag anything that changed where data comes from. The format, the license fields and the verifier's rules are in [docs/packs.md](docs/packs.md).

**Public repos only, for now.** Support for private repos is on the way.

## Kaggle and Hugging Face from the terminal

```
/kaggle world happiness            search Kaggle and pick a dataset by number
/kaggle unsdsn/world-happiness     download a dataset (or paste its kaggle.com link)

/huggingface iris                  search the Hub and pick a dataset by number (or /hf iris)
/huggingface scikit-learn/iris     download a dataset (or paste its huggingface.co link)
```

Both search the site's own index and need no account. Results show the size, downloads, last update, license and integrity score; `n` shows the next page. Hugging Face results also show what each dataset is about, its row count and likes, sorted by most downloaded, and 🔒 marks gated datasets.

A Hugging Face download takes the dataset's own files (csv, parquet, json…) in their folders, pinned to the commit that was listed. Large downloads ask first. With either command, `--file` keeps a single file and `--save ml/iris/flowers` keeps the dataset as one of your sources, so `/get` runs it again and packs can share it.

Datasets that need sign-in work once the credentials are in `.env`: `KAGGLE_USERNAME` and `KAGGLE_KEY` for Kaggle, `HF_TOKEN` for gated or private Hugging Face datasets. The token is sent to huggingface.co only.

## public-apis: 2,500+ free APIs, one keyword away

[public-apis](https://github.com/public-apis/public-apis) is the community's list of free APIs for developers, one of the most starred repositories on GitHub. inJester reads it live from GitHub on every run, so an API added upstream this morning is there this afternoon.

```
/publicapis                        the categories, with how many APIs each has
/publicapis weather                every weather API: auth, HTTPS, CORS, description (or /papi weather)
/publicapis open data --free       only the ones that need no key
```

Pick a number for an API's details and its link; `n` and `p` page through the results, and `s` saves every match as a table. The list is also catalog source **PA0029**, so it works with `/get` and in scripts:

```sh
injester get PA0029 all                         # the whole list, one row per API
injester get PA0029 no-auth                     # keyless APIs over HTTPS, ready to call
injester get PA0029 search -p query=government  # every API that matches your words
injester get PA0029 category -p category=Finance
```

Each row has the API's name, category, description, auth (`none`, `apiKey`, `OAuth`…), HTTPS, CORS and link. Found one you like? `/add` one of its endpoints and it becomes one of your sources, keys and paging included. The public-apis list is MIT-licensed; all credit to its maintainers and contributors.

## Google Sheets

```
/gsheets https://docs.google.com/spreadsheets/d/1Bxi…/edit#gid=0
```

Paste a sheet's link from the address bar, or a "Publish to web" link. The sheet must be shared with **anyone with the link**. inJester lists the sheet's tabs:
- a link that names a tab (`#gid=…`) takes that tab;
- otherwise you pick tabs by number, or `all`;
- `--tab Revenue` (a name, a gid, several with commas, or `all`) skips the question.

Each tab is saved as its own CSV, with the values as Google shows them. No API key is needed. `--save fin/budget/revenue` also keeps the sheet as one of your sources (`type = "gsheets"`), so `/get` runs it again and packs can share it.

**Public sheets only, for now.** Support for private sheets is on the way.

## Data you can trust

### Integrity scores

Every result in `/search` shows a **health** percentage: how often that source has answered with usable data on your machine. Each `/get` records an outcome (ok, empty, corrupt, error or gone), and adding or importing a source runs one light check. A source that keeps failing, or whose data was taken down, drops to "likely broken" before it wastes your afternoon. `/health` shows the scores and what each range means, and `/health ping <source>` re-tests one. Scores never leave your machine. Details: [docs/health.md](docs/health.md).

### Checking a file

```sh
injester check out/PA0001-worldbank/gdp_20261217-101010.csv   # or /check @file
```

`check` is a quick sanity check on one file. It reports a file that is missing, empty, or only zeros or whitespace, and bytes that look garbled, encrypted or random. It also tests the format: CSV rows and columns, JSON and XML that parse, Parquet and PDF markers, zip and gzip integrity. The verdict is **OK**, **WARN** or **BAD**, and `injester check` exits with 1 on BAD, so pipelines can stop on bad data.

### No duplicates, no half-written files

inJester never downloads the same thing twice by accident. When a run was saved before (same source, dataset, values and format), it says so and asks: press Enter to keep the file, or type **YES** to download it again. A new version is written in full in a staging folder and swapped in with a single rename, so the saved file is always either the complete old version or the complete new one, even if inJester is stopped halfway. In a range (`year=2019..2023`) you can also answer **all** or **none**; `--yes` and `--keep` skip the question.

When a downloaded folder is fetched again, changed files are replaced and new ones are added. Files you added yourself are **kept** by default; `/prefs sync exact` makes the folder match the download exactly.

### Change history

When a file is downloaded again and its content really changed, inJester keeps every version in its own local git repository, in inJester's state folder. It never goes into your project and is never sent anywhere. (Tracking needs `git` installed; `/prefs history off` turns it off.)

`/check @file` then tells you when a file has changed (`⚠ This file changed 2 times since 2026-03-01`) and offers a change report in Markdown. For tables (CSV, JSON records, JSON lines) the report has:

- a summary of each change: rows added, removed and modified, plus columns;
- **records dated more than a year before the change that were removed or edited**, marked ⚠. These are the quiet edits to old records that an audit or an investigation usually wants first. inJester finds the date column on its own and reads it consistently: `03/04/2024` is March 4 when the column also holds `12/31/2023`, and April 3 when it holds `31/12/2023`;
- every removed and added row, and for each modified row each column's before and after, with the difference for numbers (`8400.00 → 12900.00, +4,500 (+53.6%)`);
- the versions, with dates, sizes, hashes and row counts, and the git commands to inspect them yourself.

Rows are matched by a column that identifies every row (an `id`, a `transaction_id`…), so an edited row shows as modified, not as one removed and one added. Values from the data are escaped, so HTML, links or images in a source's data stay plain text in the report. Other text files get a line diff; binary files get sizes and hashes. On the command line: `injester check <file> --report`.

### Browsing your downloads

`injester browse` (or `/browse`) opens your output folder in a full-screen list. Move with **↑ ↓** or **j k**, open a folder with **→** or **l**, go back with **←** or **h**, and press **q** to leave. Unfinished downloads (`.part`) are marked. On a file, **→** offers to check it, and **r** after a check writes the change report.

## Fetch levels

How hard inJester tries to get a page, from 1 to 5. The default is 2.

| Level | Name | What it does |
|---|---|---|
| 1 | polite | honest User-Agent, follows robots.txt, one request a second per site |
| 2 | standard | honest User-Agent, waits when a site asks, retries server errors |
| 3 | browser-like | requests look like Chrome (TLS fingerprint, headers, [curl_cffi](https://github.com/lexiforest/curl_cffi)); uses your proxies |
| 4 | stealth | a stealth browser that hides automation ([Scrapling](https://github.com/D4Vinci/Scrapling) `StealthyFetcher`) |
| 5 | maximum | the stealth browser also solves Cloudflare challenges |

```sh
injester level 3                                  # or /level 3 in the shell, or [fetch] level in config.toml
injester get U0001 qcew_national --level 4          # one run; asks first if above your setting
```

If a site blocks your level, `/add` offers the next one and asks before using it. It saves the level that worked on the source (`fetch_level = 3`). Levels 4 and 5 need `injester setup browser`.

> [!IMPORTANT]
> **You are entirely responsible for how you crawl the URLs you add.** inJester is a tool: the fetch level, the sites and the use of the data are your choice. Check each site's terms of service and the laws that apply to you.

## Add-ons

inJester ships small. Three optional add-ons install on demand:

| Add-on | Install | What it adds |
|---|---|---|
| browser | `injester setup browser` | Pages drawn by JavaScript, fetch levels 4 and 5 |
| openbb | `injester setup openbb` | OpenBB's 800+ commands from central banks, statistics offices, exchanges and regulators, saved like any dataset: `/openbb treasury rates` ([docs/openbb.md](docs/openbb.md)) |
| torrent | `injester setup torrent` | Hands magnet links for open datasets to your own qBittorrent or KTorrent ([docs/torrents.md](docs/torrents.md)) |

> **OpenBB: all credit to [OpenBB](https://github.com/OpenBB-finance/OpenBB) (OpenBB Inc. and its contributors).** inJester contains no OpenBB code: the add-on installs OpenBB in its own folder and runs it as a separate program. OpenBB is Apache-2.0, like inJester. Some optional OpenBB provider extensions you may add yourself (yfinance, FMP, Polygon, …) are AGPL-3.0 and keep their own license in OpenBB's folder. Each data provider's terms apply to its data.

> **Torrents: inJester is only a helper that passes links to the torrent client already installed on your computer.** Your client downloads under your own IP address; inJester doesn't hide or protect it. The add-on is for open data. Using inJester to get content you aren't authorized to get goes against its user guidelines, and what you download is entirely your responsibility.

## Privacy

inJester has no account, no telemetry and no backend. Your sources, keys, integrity scores and change history stay on your machine. Keys live in `.env`, are sent only to the API they belong to, and are never printed, logged or written into a pack. A request goes out only when you search, run, add, import or ping something.

## Develop

```sh
uv sync
uv run injester --version
uv run pytest
uv run ruff check .
```

To use your working copy as the `injester` command everywhere:

```sh
uv tool install --editable .              # once; code changes apply immediately
uv tool upgrade injester --reinstall      # whenever dependencies change (keeps add-ons)
```

The logo source is `docs/assets/injester-logo-original.png`. Rebuild the banners, the theme variants and the terminal art with `uv run --with pillow scripts/make_logo_assets.py`.

## License

Apache-2.0
