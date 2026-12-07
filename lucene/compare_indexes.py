import csv
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import lucene
from java.nio.file import Paths
from org.apache.lucene.analysis.standard import StandardAnalyzer
from org.apache.lucene.document import IntPoint
from org.apache.lucene.index import DirectoryReader, Term
from org.apache.lucene.queryparser.classic import QueryParser
from org.apache.lucene.search import (
    BooleanClause,
    BooleanQuery,
    FuzzyQuery,
    IndexSearcher,
    MatchAllDocsQuery,
    PhraseQuery,
    Sort,
    SortField,
    TermQuery,
)
from org.apache.lucene.store import FSDirectory

from search import MovieSearch, normalize

OLD_DIR = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("indexes/own_movies")
NEW_DIR = sys.argv[2] if len(sys.argv) > 2 else "lucene_index"
# "all" = cely novy index, inak len dokumenty, ktore existuju aj v starom
MODE = sys.argv[3] if len(sys.argv) > 3 else "common"
REPEAT = 5
TOP = 5

lucene.initVM()

t0 = time.perf_counter()
old = MovieSearch(OLD_DIR)
old_load_ms = (time.perf_counter() - t0) * 1000

t0 = time.perf_counter()
reader = DirectoryReader.open(FSDirectory.open(Paths.get(NEW_DIR)))
searcher = IndexSearcher(reader)
stored = searcher.storedFields()
analyzer = StandardAnalyzer()
new_load_ms = (time.perf_counter() - t0) * 1000


def dir_size(path):
    return sum(f.stat().st_size for f in Path(path).rglob("*") if f.is_file())


def must(*qs):
    b = BooleanQuery.Builder()
    for q in qs:
        b.add(q, BooleanClause.Occur.MUST)
    return b.build()


def should(*qs):
    b = BooleanQuery.Builder()
    for q in qs:
        b.add(q, BooleanClause.Occur.SHOULD)
    return b.build()


def phrase(field, words, slop=0):
    b = PhraseQuery.Builder()
    for w in words:
        b.add(Term(field, w))
    b.setSlop(slop)
    return b.build()


def term(field, value):
    return TermQuery(Term(field, value))


# Dokumenty pritomne aj v starom indexe (OMDb/TMDB), nie cisto wiki.
MOVIES_FILTER = should(term("source", "both"), term("source", "movies_only"))


def scoped(query):
    if MODE == "all":
        return query
    return must(query, MOVIES_FILTER)


# ---------- stary index ----------
def run_old_ids(doc_ids):
    ids = list(doc_ids)
    return len(ids), [old.documents[d]["title"] for d in ids[:TOP]]


def old_field(field, value, sort="rating"):
    return lambda: run_old_ids(old.filter_movies(field, value, sort_by=sort))


def old_text(query, method):
    return lambda: run_old_ids([d for d, _ in old.search_text(query, method=method)])


def old_year_range(lo, hi):
    def f():
        ids = set()
        for y in range(lo, hi + 1):
            ids |= set(old.filter_movies("year", y))
        return run_old_ids(old.sort_movies(ids, "rating"))

    return f


def old_and(*funcs_ids):
    def f():
        sets = [set(fn()) for fn in funcs_ids]
        return run_old_ids(old.sort_movies(set.intersection(*sets), "rating"))

    return f


# ---------- novy index ----------
# stary index radi filtre podla ratingu -> rovnako aj novy, aby sedel top-5 overlap
BY_RATING = Sort(SortField("rating_sort", SortField.Type.LONG, True))


def new_query(query, n=TOP, sort=None):
    q = scoped(query)

    def f():
        top = searcher.search(q, n, sort) if sort else searcher.search(q, n)
        titles = [stored.document(sd.doc).get("title") or "" for sd in top.scoreDocs]
        return searcher.count(q), titles

    return f


parser_desc = QueryParser("description", analyzer)

QUERIES = [
    (
        "title exact: The Matrix",
        "Term",
        old_field("title", "The Matrix"),
        new_query(term("title_exact", "the matrix")),
    ),
    (
        "title token: matrix",
        "Term",
        old_field("title", "matrix"),
        new_query(term("title", "matrix")),
    ),
    (
        "director: christopher nolan",
        "Term",
        old_field("director", "Christopher Nolan"),
        new_query(term("directors", "nolan"), sort=BY_RATING),
    ),
    (
        "year = 1999",
        "Term/Point",
        old_field("year", 1999),
        new_query(IntPoint.newExactQuery("year", 1999), sort=BY_RATING),
    ),
    (
        "year 1990-1999",
        "Range",
        old_year_range(1990, 1999),
        new_query(IntPoint.newRangeQuery("year", 1990, 1999), sort=BY_RATING),
    ),
    (
        "genre: comedy",
        "Term",
        old_field("genre", "comedy"),
        new_query(term("genre", "comedy"), sort=BY_RATING),
    ),
    (
        "genre: science fiction",
        "Term",
        old_field("genre", "science fiction"),
        new_query(term("genre", "science fiction"), sort=BY_RATING),
    ),
    (
        "actor: tom hanks",
        "Phrase",
        old_field("actor", "Tom Hanks"),
        new_query(phrase("cast", ["tom", "hanks"]), sort=BY_RATING),
    ),
    (
        "genre horror AND year 1980-1989",
        "Combo",
        old_and(
            lambda: old.filter_movies("genre", "horror"),
            lambda: [
                d for y in range(1980, 1990) for d in old.filter_movies("year", y)
            ],
        ),
        new_query(
            must(term("genre", "horror"), IntPoint.newRangeQuery("year", 1980, 1989)),
            sort=BY_RATING,
        ),
    ),
    (
        "rating >= 8.0",
        "Range",
        None,
        new_query(IntPoint.newRangeQuery("rating", 800, 1000), sort=BY_RATING),
    ),
    (
        "runtime 90-120",
        "Range",
        None,
        new_query(IntPoint.newRangeQuery("runtime", 90, 120)),
    ),
    (
        "star AND wars",
        "Boolean AND",
        None,
        new_query(must(term("title", "star"), term("title", "wars"))),
    ),
    (
        "alien OR predator",
        "Boolean OR",
        None,
        new_query(should(term("title", "alien"), term("title", "predator"))),
    ),
    (
        "lord of the rings (phrase)",
        "Phrase",
        None,
        new_query(phrase("title", ["lord", "of", "the", "rings"])),
    ),
    (
        "lord rings (slop 2)",
        "Phrase+slop",
        None,
        new_query(phrase("title", ["lord", "rings"], 2)),
    ),
    (
        "godfater~2 (preklep)",
        "Fuzzy",
        old_field("title", "godfater"),
        new_query(FuzzyQuery(Term("title", "godfater"), 2)),
    ),
    (
        "nolan AND year 2000-2020",
        "Combo",
        old_and(
            lambda: old.filter_movies("director", "Christopher Nolan"),
            lambda: [
                d for y in range(2000, 2021) for d in old.filter_movies("year", y)
            ],
        ),
        new_query(
            must(term("directors", "nolan"), IntPoint.newRangeQuery("year", 2000, 2020)),
            sort=BY_RATING,
        ),
    ),
    (
        "text: space war  [idf A]",
        "Fulltext",
        old_text("space war", "A"),
        new_query(parser_desc.parse("space war")),
    ),
    (
        "text: space war  [idf B]",
        "Fulltext",
        old_text("space war", "B"),
        new_query(parser_desc.parse("space war")),
    ),
    (
        "text: heist robbery  [idf A]",
        "Fulltext",
        old_text("heist robbery", "A"),
        new_query(parser_desc.parse("heist robbery")),
    ),
    (
        "text: heist robbery  [idf B]",
        "Fulltext",
        old_text("heist robbery", "B"),
        new_query(parser_desc.parse("heist robbery")),
    ),
    (
        "all documents",
        "MatchAll",
        lambda: (len(old.documents), []),
        new_query(MatchAllDocsQuery()),
    ),
]


def measure(fn):
    if fn is None:
        return None
    best, result = None, None
    for _ in range(REPEAT):
        s = time.perf_counter()
        result = fn()
        ms = (time.perf_counter() - s) * 1000
        best = ms if best is None else min(best, ms)
    hits, titles = result
    return hits, best, titles


def fmt(r):
    return (
        ("n/a", "n/a", "") if r is None else (r[0], f"{r[1]:.2f}", ", ".join(r[2][:3]))
    )


def overlap(a, b):
    if not a or not b:
        return ""
    sa, sb = {normalize(t) for t in a[2]}, {normalize(t) for t in b[2]}
    return f"{len(sa & sb)}/{TOP}"


rows = []
for name, kind, old_fn, new_fn in QUERIES:
    try:
        o = measure(old_fn)
    except Exception as e:
        o = (f"ERR {e}", 0.0, [])
    n = measure(new_fn)
    oh, om, ot = fmt(o)
    nh, nm, nt = fmt(n)
    rows.append([name, kind, oh, om, nh, nm, overlap(o, n), ot, nt])

header = [
    "dopyt",
    "typ",
    "old_hits",
    "old_ms",
    "new_hits",
    "new_ms",
    "top5_overlap",
    "old_top3",
    "new_top3",
]

with open("compare_indexes.csv", "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(header)
    w.writerows(rows)

with open("compare_indexes.md", "w", encoding="utf-8") as f:
    f.write(f"Rezim: {MODE}\n\n")
    f.write("| " + " | ".join(header) + " |\n")
    f.write("|" + "---|" * len(header) + "\n")
    for r in rows:
        f.write("| " + " | ".join(str(c).replace("|", "/") for c in r) + " |\n")

print(f"Rezim: {MODE}")
print(f"{'dopyt':34}{'typ':13}{'old':>8}{'ms':>9}{'new':>8}{'ms':>9}  overlap")
print("-" * 90)
for r in rows:
    print(f"{r[0]:34}{r[1]:13}{str(r[2]):>8}{r[3]:>9}{str(r[4]):>8}{r[5]:>9}  {r[6]}")

print("\nINDEXY")
print(
    f"stary: dokumentov={len(old.documents)}, termov={len(old.postings)}, "
    f"velkost={dir_size(OLD_DIR) / 1e6:.1f} MB, nacitanie={old_load_ms:.0f} ms"
)
print(
    f"novy:  dokumentov={reader.numDocs()}, "
    f"velkost={dir_size(NEW_DIR) / 1e6:.1f} MB, otvorenie={new_load_ms:.0f} ms"
)

reader.close()
