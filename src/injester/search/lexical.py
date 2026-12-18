"""Lexical ranking with rapidfuzz. The model2vec encoder joins it once vectors ship with
the catalog build; the interface (query -> ranked items with a 0-100 match) stays the same."""

from __future__ import annotations

from dataclasses import dataclass

from rapidfuzz import fuzz

from injester.catalog.models import Item


@dataclass(frozen=True)
class Hit:
    item: Item
    score: float  # 0-100


def _fields(item: Item) -> tuple[str, str, str, str]:
    s, r = item.source, item.route
    title = f"{r.label} {r.name.replace('-', ' ')} {s.name}".lower()
    tags = " ".join([*r.tags, s.group, r.group, s.id.replace("-", " ")]).lower()
    where = " ".join(x for x in (r.url or "", r.dataset or "") if x)
    body = f"{r.description} {where}".lower()
    # shared by every route of the source: a word here (a source that names examples,
    # "iris, wine, adult…") must not make all its routes a perfect match
    shared = f"{s.description} {s.category}".lower()
    return title, tags, body, shared


def _words(text: str) -> set[str]:
    return set(text.replace(",", " ").replace("(", " ").replace(")", " ").split())


def score(query: str, item: Item) -> float:
    q = query.lower().strip()
    if not q:
        return 0.0
    title, tags, body, shared = _fields(item)
    own = _words(f"{title} {tags} {body}")
    exact = 100.0 if all(w in own for w in q.split()) else 0.0
    s = max(
        exact,
        0.6 * fuzz.token_set_ratio(q, title) + 0.4 * fuzz.partial_ratio(q, title),
        fuzz.token_set_ratio(q, tags),
        0.8 * fuzz.token_set_ratio(q, body),
        0.6 * fuzz.token_set_ratio(q, shared),
    )
    # A tag that matches exactly is the strongest signal of intent.
    if q in item.route.tags:
        s = min(100.0, s + 5)
    return round(s, 1)


# When some routes have every word, near misses are noise: keep only close matches.
CLOSE = 70.0


def search(query: str, items: list[Item], min_score: float = 40.0) -> list[Hit]:
    hits = [Hit(i, score(query, i)) for i in items]
    if any(h.score >= 100 for h in hits):
        min_score = max(min_score, CLOSE)
    hits = [h for h in hits if h.score >= min_score]
    return sorted(hits, key=lambda h: (-h.score, h.item.source.code, h.item.route.name))
