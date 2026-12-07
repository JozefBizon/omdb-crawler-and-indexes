import time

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
    TermQuery,
)
from org.apache.lucene.store import FSDirectory

lucene.initVM()

reader = DirectoryReader.open(FSDirectory.open(Paths.get("lucene_index")))
searcher = IndexSearcher(reader)
analyzer = StandardAnalyzer()
stored = searcher.storedFields()


def run(query, n=10, repeat=3):
    best = None
    for _ in range(repeat):
        start = time.perf_counter()
        top = searcher.search(query, n)
        ms = (time.perf_counter() - start) * 1000
        best = ms if best is None else min(best, ms)
    total = top.totalHits
    hits = total.value() if callable(getattr(total, "value", None)) else total.value
    titles = [stored.document(sd.doc).get("title") for sd in top.scoreDocs]
    return hits, best, titles


def must(*queries):
    builder = BooleanQuery.Builder()
    for q in queries:
        builder.add(q, BooleanClause.Occur.MUST)
    return builder.build()


def should(*queries):
    builder = BooleanQuery.Builder()
    for q in queries:
        builder.add(q, BooleanClause.Occur.SHOULD)
    return builder.build()


def phrase(field, words, slop=0):
    builder = PhraseQuery.Builder()
    for word in words:
        builder.add(Term(field, word))
    builder.setSlop(slop)
    return builder.build()


parser = QueryParser("title", analyzer)

queries = {
    "term: title=matrix": TermQuery(Term("title", "matrix")),
    "boolean AND: star AND wars": must(
        TermQuery(Term("title", "star")), TermQuery(Term("title", "wars"))
    ),
    "boolean OR: alien OR predator": should(
        TermQuery(Term("title", "alien")), TermQuery(Term("title", "predator"))
    ),
    "boolean NOT: star NOT trek": must(
        TermQuery(Term("title", "star")),
        BooleanQuery.Builder()
        .add(TermQuery(Term("title", "trek")), BooleanClause.Occur.MUST_NOT)
        .build(),
    ),
    "range: year 1990-1999": IntPoint.newRangeQuery("year", 1990, 1999),
    "range: runtime 90-120": IntPoint.newRangeQuery("runtime", 90, 120),
    "phrase: lord of the rings": phrase("title", ["lord", "of", "the", "rings"]),
    "phrase slop 2: lord rings": phrase("title", ["lord", "rings"], slop=2),
    "fuzzy: godfater~2": FuzzyQuery(Term("title", "godfater"), 2),
    "combo: director=nolan AND year 2000-2020": must(
        TermQuery(Term("directors", "nolan")),
        IntPoint.newRangeQuery("year", 2000, 2020),
    ),
    "combo: country=usa AND language=english": must(
        TermQuery(Term("country", "usa")), TermQuery(Term("language", "english"))
    ),
    "fulltext: description space AND war": parser.parse("description:(space AND war)"),
    "all documents": MatchAllDocsQuery(),
}

print(f"{'dopyt':46} {'hits':>8} {'ms':>8}  príklady")
print("-" * 100)
for name, query in queries.items():
    hits, ms, titles = run(query)
    sample = ", ".join(t for t in titles[:3] if t)
    print(f"{name:46} {hits:>8} {ms:>8.2f}  {sample}")

reader.close()
