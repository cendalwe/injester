# Source packs

A source pack is a small TOML file that holds sources, ready to share. Anyone can import it into their own inJester. A pack holds only the *origins*: URLs, parameters and settings, a few bytes each. It never holds the data, and it never holds keys.

## The file

- **Name:** `<name>.injester.toml`, for example `usa-bls.injester.toml`. The suffix is the one rule, so a pack can sit at any level of a repository and inJester still finds it. A bare `injester.toml` is a project's target file, not a pack.
- **Data only:** inJester never runs anything from a pack.
- **No keys:** a source that needs a key names the environment variable (`key_env = "FRED_API_KEY"`); the key stays in each user's own `.env`.

```toml
format = 1
name = "usa-labor"
description = "US labor and employment data"
author = "your name"
homepage = "https://github.com/you/your-packs"
has_license = true
license = "CC0-1.0"

[sources.bls-qcew]
type = "file"
name = "BLS Quarterly Census of Employment and Wages"
group = "gov"                      # optional: a place under the group the user imports into

[sources.bls-qcew.routes.annual]
url = "https://data.bls.gov/cew/data/api/{year}/a/area/US000.csv"
params = { year = "2021..2024" }
```

Sources and routes use the same settings as your own `sources.toml` (see `/sources edit`), except `code`: codes belong to each machine, so a pack has none and every import gets fresh ones. The full shape is in [pack-schema.json](pack-schema.json), which is generated from the verifier.

### License

The license is the author's choice and responsibility. Set `has_license = true` and put the license in `license`: an SPDX id such as `"CC0-1.0"` or `"Apache-2.0"`, or the full text. inJester doesn't choose a license and doesn't block anything. It shows the status when someone imports the pack:

- `License: CC0-1.0`
- `Says it has a license, but none is in the file`
- `No license stated: the author hasn't said how it may be reused`

## Making a pack: `injester export`

```sh
injester export USA                 # a group (and every group below it)
injester export USA/gov/bls-qcew    # one source, by path or by code (U0001)
injester export all -o my.injester.toml --author "you" --homepage https://github.com/you/packs
```

Export removes codes and import records, makes groups relative to what you exported, and writes `has_license = false` with a commented `license` line for you to fill in. It refuses to write a file in which a value contains a key from your `.env`, for example a key pasted into a URL. Every export is checked by the verifier before it is written. In the shell: `/export USA`.

## Importing a pack: `injester import`

```sh
injester import ./usa-labor.injester.toml              # a file, or a folder of packs
injester import https://example.org/usa-labor.injester.toml
injester import ana/packs                              # every pack in a GitHub repo
injester import ana/packs/usa-labor@v1 --to US         # a folder or file, at a branch, tag or commit
```

Every pack is verified first (see below). Then inJester shows a preview:

- each source with its type, its routes, the hosts it downloads from, its fetch level and the key names it needs;
- a level above your setting is marked `↑`, and you are asked before such a source is imported;
- the license status.

You choose which sources to take (Enter takes all) and the group to put them under (default `community/<owner>`). Each source gets a fresh `U` code, and its record notes where it came from, for updates:

```toml
origin = { kind = "github", repo = "ana/packs", path = "usa-labor.injester.toml", ref = "main", commit = "1a2b3c4…", id = "bls-qcew", hash = "…" }
```

If you already have a source with the same id, you choose: **skip** it, **rename** the new one (`bls-qcew-2`), or **replace** yours (your code is kept). With `--yes`, everything is taken and clashes are renamed. `--only a,b` takes only those sources. In the shell: `/import @usa-labor.injester.toml`.

### Updates

```sh
injester import --update bls-qcew       # one imported source, or a group (community/ana)
injester import --update -a             # every imported source, from every origin
```

inJester fetches each origin once, at the newest version of the recorded branch, verifies it, and shows what changed for each source. These changes are marked ⚠:

- a new host;
- a higher fetch level;
- a new key name;
- a type change.

You are asked before each update. An update keeps the source's code and group, and moves the recorded commit forward. If you edited a source since you imported it, you are asked: **keep mine** or **take theirs**; `--yes` always keeps yours. A pack or source that is gone upstream is reported, and your copy stays as it is.

## Trying packs without importing: `/discover`

```
/discover ana/packs
```

In the shell, `/discover` reads a repo's packs and adds their sources for this session only, with codes `C0001`, `C0002`… under `community/<owner>`. `/search` finds them and `/get C0001` runs them. Nothing is written to disk: they are gone when the shell closes, and a repo is fetched at most once per session. A discovered source that asks for a fetch level above your setting asks you before it runs. Keep the ones you want with `/import ana/packs`. Outside the shell, `injester discover ana/packs` lists what a repo holds.

The listing shows, for each source, the hosts it downloads from, its fetch level and the names of the `.env` keys it would send: a discovered source runs without the import preview, so check that column before `/get`. Listing sends nothing to those hosts.

## Where packs can live

- **GitHub:** `owner/repo`, `owner/repo/folder`, `owner/repo/path/x.injester.toml`, each with an optional `@branch`, `@tag` or `@commit`; or a `github.com` or `raw.githubusercontent.com` link. inJester never clones: it asks GitHub's web API for the commit and its file list, then downloads only the packs, pinned to that commit. GitHub allows 60 such API requests an hour without an account; a listing uses 2 or 3.
- **Any other git server** (GitLab, Bitbucket, Azure DevOps, Codeberg, your own): its `https://` address, with an optional `@ref`. inJester makes a shallow clone that fetches the file list only, reads only the packs, and deletes the clone when it is done, also after an error. It needs `git` installed.
- **A web address** that ends in `.injester.toml`, or a **file or folder** on your computer.

**Public repos only, for now.** For a private or missing repo, inJester says: "Couldn't read <repo>: it doesn't exist, or it's private. Private repos aren't supported yet; support is on the way." No token, password or credential helper is ever used.

**Pack size: no limit.** A pack is usually a few KB, but inJester doesn't cut a download short: the risk is that a server that sends text without end fills your computer's memory. When a pack passes 1 MB, inJester says so once, and **Ctrl-C stops it** (in the shell and on the command line): "Stopped: nothing was read, and nothing was imported." Ctrl-C also stops a git server that is slow to answer; the temporary clone is still deleted.

## Checking a pack: `injester verify`

```sh
injester verify usa.injester.toml   # exits 1 when the pack isn't valid
```

Import runs the same verifier on every pack before it reads a single source from it. The pack is accepted only when nothing is wrong: all or nothing. It checks three layers, each one only when the one before it passed:

1. **Bytes:** UTF-8 text without NUL or control characters, and valid TOML. While downloading, inJester stops at the first chunk that isn't text, so a file full of garbage is never fetched in full.
2. **Schema:** a known `format` version and only known keys, each of the right type. An unknown key is an error, never silently dropped.
3. **Rules:**
   - safe source ids, route names and groups;
   - `http(s)` links only (a magnet only in a `torrent` source);
   - known types, and `fetch_level` from 1 to 5;
   - `key_env` written like an environment variable name, and no key values in `params`;
   - well-formed `{placeholders}`, ranges and lists;
   - a file name, not a path, in `file`.

When a pack fails, inJester names every problem with its place, for example `sources.bls-qcew.routes.annual.url: not an http(s) link`, and imports nothing.
