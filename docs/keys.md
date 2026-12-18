# APIs that need a key

Most sources inJester works with are free and open, and need nothing set up. This page is for the few that want a key: a registered government API such as FRED or OpenFEC, a paid data provider, your own CRM.

> [!NOTE]
> Your key stays in a `.env` file on your machine. `sources.toml` only stores the key's **name**. inJester never prints or logs a key, never uploads it, and sends it only to the API it belongs to.

## 1. Put the key in `.env`

Add one line, with a name you choose:

```sh
FEC_KEY=paste-your-key-here
```

inJester looks for keys in this order and uses the first it finds:

1. the environment (`export FEC_KEY=…`), handy for scripts and CI;
2. `.env` in the folder you run inJester from;
3. `.env` in the config folder, next to `sources.toml` (`injester doctor` shows where). A key here works from any folder.

Keep `.env` out of git: add it to `.gitignore`.

## 2. Add the API

```sh
injester add "https://api.open.fec.gov/v1/candidates/?page=1&per_page=100"
```

When the API answers **401**, or a JSON **403** ("you need a key"), `/add` asks:

```text
This API wants a key (403: No api_key was supplied. Get one at https://api.data.gov/signup …).
Do you have a key for it? (yes/no): yes
Names in your .env: FEC_KEY
Name of the key in .env (FEC_KEY):
How does the API take the key? [header/bearer/query/basic] (header): header
Header name (X-Api-Key):
The key works. (FEC_KEY)
Found: a JSON API with 100 rows
The url pages through results with 'page'. Get every page? (yes/no): yes
```

The API's own documentation says how it takes the key (api.data.gov, which serves OpenFEC and many other federal APIs, takes an `X-Api-Key` header; one free key from api.data.gov/signup works for all of them). If the answer is still 401, `/add` lets you try other settings. Other endpoints of the same site reuse the key without asking again.

## 3. What gets saved

```toml
[sources.openfec]
code = "U0001"
type = "api"
name = "OpenFEC (Federal Election Commission)"
key_env = "FEC_KEY"                 # the name, never the key
auth = { type = "header", name = "X-Api-Key" }

[sources.openfec.routes.candidates]
url = "https://api.open.fec.gov/v1/candidates/"
params = { election_year = "2024", per_page = "100", page = "1" }
records = "results"
paginate = { type = "until_empty", param = "page" }
```

```sh
injester get U0001 candidates -p election_year=2022
```

You can write these entries by hand too (`/sources edit`).

### How the key is sent (`auth`)

| `auth` | Sends | Example APIs |
|---|---|---|
| `{ type = "header", name = "X-Api-Key" }` | `X-Api-Key: <key>` | api.data.gov (OpenFEC, NREL, College Scorecard…), many REST APIs |
| `{ type = "bearer" }` (default) | `Authorization: Bearer <key>` | most OAuth-style tokens |
| `{ type = "query", name = "api_key" }` | `?api_key=<key>` in the URL | FRED, OpenWeather |
| `{ type = "basic" }` | HTTP basic auth; the key must be `user:password` | some internal services |

`key_env` and `auth` can sit on the source (shared by its routes) or on one route.

### Pages (`paginate`)

| `paginate` | Use it when |
|---|---|
| `{ type = "until_empty", param = "page" }` | the API takes a page number and returns an empty page at the end. Optional: `start = 1`, `max_pages = 100` |
| `{ type = "page", param = "page", pages = "0.pages" }` | the answer says how many pages there are (`pages` is the path to that number) |

inJester stops after 100 pages unless you set `max_pages`, and tells you how to continue (`-p page=101`).

### Kaggle and Hugging Face

The dedicated commands need no `sources.toml` entry. `/kaggle` uses `KAGGLE_USERNAME` and `KAGGLE_KEY` for datasets that need sign-in. `/huggingface` uses `HF_TOKEN` (a read token from huggingface.co, Settings > Access Tokens) for gated or private datasets, and sends it to huggingface.co only, never to the file CDN that downloads redirect to.

## Troubleshooting

| Message | What to do |
|---|---|
| `This source needs NAME. Add a line NAME=your-key to …` | The key isn't in any `.env` inJester reads. Check the name and the folder. |
| `The API refused the key in NAME (401)` | The key is wrong or expired, or `auth` doesn't match what the API expects. |
| `… is rate-limiting requests (429)` | The API limits requests per minute. inJester waits when the API says how long; otherwise try again later. |
