# Torrents (add-on)

Some open datasets, such as NASA mission data or academic archives, are published
as torrents. With the torrent add-on, inJester hands a magnet link to the torrent
client **already installed on your computer** (qBittorrent or KTorrent), with the
`out` target as the save folder.

> **inJester only passes the link on.** It doesn't download, hide or protect anything:
> your torrent client downloads under **your own IP address**, exactly as if you'd added
> the link yourself. The add-on is meant for open data. Using inJester to get content
> you aren't authorized to get goes against its user guidelines; what you download,
> and from where, is entirely your responsibility.

## Turn it on

The add-on isn't installed by default.

```bash
injester setup torrent        # or /setup torrent in the shell
```

It shows the notice above and goes on only when you type `yes`. Then it installs
`qbittorrent-api` (the tool keeps your other add-ons) and lists the clients it found.
Restart inJester afterwards.

## Use it

```text
/get magnet:?xt=urn:btih:…                       # one-off: out/torrents/<name>/
/add magnet:?xt=urn:btih:… --to SCI/nasa/kepler_ffi
/get SCI/nasa/kepler_ffi                         # out/<CODE>-nasa/kepler_ffi_<time>/
/torrents                                        # progress of what inJester sent
/torrents clear                                  # forget finished ones (the client keeps them)
```

From a terminal, quote the link: `injester get 'magnet:?xt=…'`.

inJester returns right away; your client does the download. In `sources.toml`:

```toml
[sources.nasa]
group = "SCI"
type = "torrent"

[sources.nasa.routes.kepler_ffi]
title = "Kepler FFI footprints"
url = "magnet:?xt=urn:btih:3c59e02f750569249a71ec1444b1d974e4d97899&tr=https%3A%2F%2Facademictorrents.com%2Fannounce.php"
# original source: https://archive.stsci.edu/kepler/analysis.html
```

Accepted links are `magnet:?` links with a BitTorrent hash, `https://….torrent` links,
and `.torrent` files on your disk. Placeholders and ranges work as for any source
(`url = "magnet:?xt=urn:btih:{hash}"`, `hash = "[…,…]"`), one handoff per value.

## Clients

`[torrent] client` in `config.toml` picks one; `auto` (the default) tries, in order:

1. **qBittorrent's Web UI** on this machine: exact save folder and progress in `/torrents`.
   Turn it on in qBittorrent: *Tools › Options › Web UI*, on `localhost` (port 8080 by
   default; set `[torrent] url = "http://localhost:PORT"` if you change it). Either tick
   *Bypass authentication for clients on localhost*, or put the login in `.env`:

   ```bash
   QBITTORRENT_USER=admin
   QBITTORRENT_PASSWORD=…
   ```

   inJester only talks to a Web UI on this computer (`localhost`/`127.0.0.1`); a remote
   address is refused.
2. **KTorrent, if it's running** (through DBus). KTorrent has no folder per download, only
   its "save to" setting, so inJester switches that setting to your out folder while KTorrent
   takes the link, then puts your values back (even on errors or Ctrl+C). A magnet needs its
   details first: inJester waits up to 45 s; if they take longer, KTorrent uses its own
   folder and inJester says which. If KTorrent isn't open, it starts with its own folder.
3. **qBittorrent's command line**: hands the link and save folder to the app (starting it
   if needed). Progress shows in qBittorrent, not in `/torrents`.
4. **KTorrent's command line** (`ktorrent --silent`).

Everything inJester sends goes into the client's **injester** category (qBittorrent), and
is listed in `torrents.json` in inJester's state folder (`injester doctor` shows where).
