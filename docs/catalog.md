# The built-in catalog

inJester ships with a hand-checked catalog. Every route below was run against the live service before it was added, and each has a test against a recorded response. Codes are permanent: a code always means the same source.

Search finds these by name, description and tags (`/search crypto`, `/search refugees`). Many aggregators have a **search** route: `/get PA0004 search` asks for your words and saves the matching datasets as a table. A dataset route then takes the id you found.

| code | source | routes | needs |
|---|---|---|---|
| PA0001 | World Bank Indicators | gdp, gdp-per-capita, gdp-growth, population, inflation | — |
| PA0002 | IMF DataMapper | real-gdp-growth, gdp-per-capita, inflation, unemployment | — |
| PA0003 | Open-Meteo | forecast-hourly | — |
| PA0004 | Hugging Face Datasets | search, splits, rows (first 100), parquet (whole datasets with `/huggingface owner/name`) | — |
| PA0005 | Open Government Canada (CKAN) | search, dataset | — |
| PA0006 | opendata.swiss (CKAN) | search, dataset | — |
| PA0007 | data.gov.au (CKAN) | search, dataset | — |
| PA0008 | Humanitarian Data Exchange (CKAN) | search, dataset | — |
| PA0009 | data.europa.eu | search | — |
| PA0010 | Socrata Open Data | search (every portal), rows | — |
| PA0011 | Zenodo | search, files | — |
| PA0012 | Harvard Dataverse | search | — |
| PA0013 | Eurostat | dataset (SDMX-CSV), contents | — |
| PA0014 | FRED (St. Louis Fed) | series, search | free key: `FRED_API_KEY` |
| PA0015 | SEC EDGAR | filings, concept | — |
| PA0016 | Our World in Data | chart | — |
| PA0017 | Kaggle | search (download with `/kaggle owner/slug`) | — |
| PA0018 | CoinGecko | markets, history, coins | — (free API, rate-limited) |
| PA0019 | US Treasury | yield-curve, avg-interest | — |
| PA0020 | European Central Bank | fx, series | — |
| PA0021 | ISLP (Introduction to Statistical Learning, Python) | all 24 book datasets: auto, boston, carseats, default, hitters, smarket, wage… | — |
| PA0022 | datasauRus | dozen, simpsons-paradox, box-plots, twelve-from-slant (long and wide) | — |
| PA0023 | UCI Machine Learning Repository | 42 classics (iris, wine, adult, breast cancer, mushroom…), search, info, dataset (any id) | — |
| PA0024 | Rdatasets | 56 classics from R (mtcars, anscombe, faithful, airquality, Galton, John Snow…), index, dataset (any package/item) | — |
| PA0025 | seaborn example datasets | tips, diamonds, flights, titanic, planets, taxis… (all 22) | — |
| PA0026 | Palmer penguins | penguins, penguins-raw | — |
| PA0027 | More classic datasets | titanic3, gapminder, mnist, fashion-mnist, cifar10, cifar100, imdb | — |
| PA0028 | Yahoo Finance | history, dividends, splits, quote, search | — (unofficial, personal use) |
| PA0029 | Public APIs (public-apis) | all, search, no-auth, category: the list of 2,500+ free APIs, read live (browse with `/publicapis`) | — |

**public-apis** ([github.com/public-apis/public-apis](https://github.com/public-apis/public-apis), MIT) is read live from the repository's README on every run, one row per API: name, category, description, auth, https, cors, url. `search` takes `query` (every word must match the start of a word in the name, category or description), `category` takes a category name or part of one, and `no-auth` keeps only APIs with no key over HTTPS. `/publicapis <words>` browses the same list in the shell.

The CKAN portals share one definition. `search` uses `package_search`, and `dataset` lists the files of one dataset (`package_show`). Download a file you found with `/add <its url>`.

## Classic datasets

Type a dataset's name and search lists every copy the catalog has: `/search iris` finds iris at UCI, in R and in seaborn; `/search islp` lists the 24 ISLP datasets; `/search datasaurus` lists the datasauRus sets. When some routes have every word you typed, search shows only close matches.

Files on GitHub are pinned to a tag or commit (ISLP `v0.6.0`, palmerpenguins `v0.1.0`, a fixed commit of seaborn-data, datasauRus and gapminder), so a dataset doesn't change under you when its repository does. TSV files are saved as CSV with your export settings, like any other table.

The ML benchmarks (MNIST, Fashion-MNIST, CIFAR-10/100, IMDB) come as Parquet from Hugging Face. Each route takes `-p split=train` (the default) or `test`. CIFAR-10's training split is about 120 MB.

Runs of one route with different values are saved apart: `/get yahoo-finance history -p symbol=AAPL` writes `history_symbol-AAPL_<time>.csv`, and the same run for `MSFT` writes its own file instead of replacing Apple's. A run with only the route's defaults keeps the plain name.

## Yahoo Finance

There is no official Yahoo Finance API. The yahoo-finance routes read the same public chart and search services that [yfinance](https://github.com/ranaroussi/yfinance) (Ran Aroussi, Apache-2.0) reads, with plain requests: inJester contains no yfinance code and doesn't install it. yfinance itself makes its requests look like a web browser's to get past Yahoo's blocking; inJester doesn't, so if Yahoo starts refusing plain requests, these routes fail and their integrity score shows it.

- **history**: one row per interval with open, high, low, close, adjusted close and volume. Times are ISO 8601 in UTC. `-p range=` takes 1d, 5d, 1mo, 3mo, 6mo, 1y (default), 2y, 5y, 10y, ytd or max; `-p interval=` takes 1d (default), 1wk, 1mo, or 1m to 1h for recent ranges.
- **dividends** and **splits**: every event in the range (default: all of them).
- **quote**: the latest price, with currency, exchange and the day's and 52-week ranges.
- **search**: symbols matching a name (`-p query=petrobras`).

Symbols are Yahoo's: `AAPL`, `PETR4.SA`, `^GSPC` (S&P 500), `EURUSD=X`, `BTC-USD`. Yahoo's terms allow personal use only; fundamentals and options need a session cookie and aren't included.

## Credits

The finance sources (FRED, SEC EDGAR, CoinGecko, US Treasury, ECB) are among the free providers that [OpenBB](https://github.com/OpenBB-finance/OpenBB) also brings together. inJester reaches them directly through their public APIs and contains no OpenBB code. Each provider's own terms apply to its data. For OpenBB's full set of providers, there's the optional [OpenBB add-on](openbb.md).

The classic datasets belong to their authors and keep their licenses; inJester only downloads them from where they are published:

- **ISLP**: the datasets of *An Introduction to Statistical Learning, with Applications in Python* (James, Witten, Hastie, Tibshirani, Taylor), from the [ISLP package](https://github.com/intro-stat-learning/ISLP) (BSD-2).
- **datasauRus**: the Datasaurus Dozen by Justin Matejka and George Fitzmaurice (Autodesk Research, 2017), after Alberto Cairo's Datasaurus, from the [datasauRus R package](https://github.com/jumpingrivers/datasauRus) by Jumping Rivers (MIT).
- **UCI**: the [UCI Machine Learning Repository](https://archive.ics.uci.edu/) (Kelly, Longjohn, Nottingham). Most datasets are CC BY 4.0: cite the dataset you use; its DOI is in the `info` route.
- **Rdatasets**: collected by [Vincent Arel-Bundock](https://vincentarelbundock.github.io/Rdatasets/); each dataset keeps the license of its R package.
- **seaborn**: [seaborn-data](https://github.com/mwaskom/seaborn-data) by Michael Waskom; the sets come from many origins.
- **Palmer penguins**: Kristen Gorman and the Palmer Station LTER, packaged by Allison Horst, Alison Hill and Kristen Gorman ([palmerpenguins](https://allisonhorst.github.io/palmerpenguins/), CC0).
- **Titanic (titanic3)**: Thomas Cason's list, from Frank Harrell's Vanderbilt Biostatistics data repository. **Gapminder**: [Gapminder](https://www.gapminder.org/) data via Jenny Bryan's gapminder package.
- **MNIST** (LeCun, Cortes, Burges), **Fashion-MNIST** (Zalando Research), **CIFAR** (Krizhevsky, Nair, Hinton), **IMDB** (Maas et al.): through their Hugging Face dataset pages.

## Left out for now

- **data.gov (US)** has moved off the classic CKAN API, and its new API wasn't answering when this catalog was built.
- **OECD** and **data.gov.uk** answer automated requests with a bot check or an interstitial page. They are left out rather than reached around their checks. You can still `/add` them yourself and choose a fetch level.

## Integrity

Every catalog route has an integrity score once you've used it (see [health.md](health.md)). If a provider drops a dataset or changes its API, its score falls the first time someone fetches it.
