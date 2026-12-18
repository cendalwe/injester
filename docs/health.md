# Integrity scores

Some sources are always up. Others answer one time in three, and then with an empty or broken file. inJester keeps an **integrity score** for every source you use: a percentage that shows next to each result in `/search`, in `/discover`, and in `/health`.

## Where the numbers come from

Every `/get` records one outcome for the route it fetched:

| outcome | when |
|---|---|
| ok | data came back and looks sound |
| empty | no rows, or files that are 0 bytes or blank |
| corrupt | what came back is garbage by the quick `/check` rules (control bytes, random-looking bytes), or an API answer that no longer has the expected shape |
| error | a server error (5xx), a timeout, or the host couldn't be reached |
| gone | 404 Not Found or 410 Gone: the data moved or was removed |

When you add or import a source, inJester also sends one light request per route: a HEAD request, or a 1-byte GET for servers that don't answer HEAD. That records ok, error or gone at half weight. A route whose URL needs your values (a `{placeholder}` with no default) is checked on its first run instead. `/discover` sends nothing to the hosts in the packs it lists: a pack's author chose them, and you haven't picked any yet. It shows the scores you already have.

Some answers record nothing, because they say nothing about the source:
- a refusal: 401, 403, 429 or a bot check;
- your own setup: a missing key or a missing value.

The score is the share of ok outcomes among the last 20, with newer outcomes counting more. Each outcome counts 10% less than the one after it. A gone outcome counts double, and two gone in a row cap the score at 10%. So a catalog entry whose dataset was taken down drops to "likely broken" the second time anyone fetches it.

## What the percentages mean

| score | meaning |
|---|---|
| 90–100% | **reliable**: answered with sound data almost every time |
| 70–89% | **mostly fine**: an occasional failure or empty answer |
| 40–69% | **unstable**: fails, or returns empty or broken data, often |
| 10–39% | **likely broken**: fails most of the time; check the source's site |
| 0–9% | **broken**: gone (404/410), or hasn't worked lately |
| — | unknown: never fetched or checked on this machine |

`/health` prints this table too.

## Commands

```
/health                  scores of every source you've used, and the table above
/health USA/bls          one source: each route's score and its last outcomes
/health ping USA/bls     re-test it now (one light request per route)
```

Outside the shell: `injester health [source] [--ping]`.

## Privacy

Scores stay on your machine, in inJester's state folder (`health.json`). Nothing is sent anywhere. The catalog is never pinged in the background: a request goes out only when you run, add, import or ping a source.

A score belongs to what is fetched (the URL, or the Kaggle dataset), not to a code. So the same URL keeps its score whether it comes from the catalog, from your sources or from a pack.
