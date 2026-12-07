import lucene
from java.nio.file import Paths
from org.apache.lucene.analysis.standard import StandardAnalyzer
from org.apache.lucene.document import IntPoint
from org.apache.lucene.index import DirectoryReader, MultiTerms, Term
from org.apache.lucene.queryparser.classic import QueryParser
from org.apache.lucene.search import (
    IndexSearcher,
    MatchAllDocsQuery,
    Sort,
    SortField,
    TermQuery,
)
from org.apache.lucene.store import FSDirectory
from org.apache.lucene.util import BytesRefIterator

lucene.initVM()

reader = DirectoryReader.open(FSDirectory.open(Paths.get("lucene_index")))
searcher = IndexSearcher(reader)
stored = searcher.storedFields()
analyzer = StandardAnalyzer()

print("Dokumentov v indexe (numDocs):", reader.numDocs())
print("Max doc ID:", reader.maxDoc())
print("Zmazané dokumenty:", reader.maxDoc() - reader.numDocs())

# getDocCount pocita len termy v invertovanom indexe (Text/StringField).
# IntPoint polia (year, runtime, rating) sa overuju range dopytom nizsie.
fields = [
    "doc_id",
    "title",
    "title_exact",
    "directors",
    "cast",
    "genre",
    "wiki_title",
    "wiki_director",
    "wiki_cast",
    "country",
    "language",
    "description",
    "year_conflict",
    "runtime_conflict",
    "budget_conflict",
    "revenue_conflict",
    "source",
]
print("\nPočet dokumentov podľa poľa:")
for name in fields:
    print(f"  {name:18} {reader.getDocCount(name)}")

print("\nČíselné polia (IntPoint, range dopyt):")
for name, lo, hi in (("year", 0, 9999), ("runtime", 0, 10000), ("rating", 0, 1000)):
    print(f"  {name:18} {searcher.count(IntPoint.newRangeQuery(name, lo, hi))}")

total = searcher.count(MatchAllDocsQuery())
print("\nMatchAllDocsQuery:", total)


def phrase(field, text):
    return QueryParser(field, analyzer).parse(f'"{text}"')


checks = [
    ("source=both", TermQuery(Term("source", "both"))),
    ("source=movies_only", TermQuery(Term("source", "movies_only"))),
    ("source=wiki_only", TermQuery(Term("source", "wiki_only"))),
    ("title=matrix", TermQuery(Term("title", "matrix"))),
    ("directors=nolan", TermQuery(Term("directors", "nolan"))),
    ("genre=comedy", TermQuery(Term("genre", "comedy"))),
    ("genre=science fiction", TermQuery(Term("genre", "science fiction"))),
    ("genre=horror", TermQuery(Term("genre", "horror"))),
    ('cast="tom hanks"', phrase("cast", "tom hanks")),
    ("rating >= 8.0", IntPoint.newRangeQuery("rating", 800, 1000)),
    ("year_conflict=yes", TermQuery(Term("year_conflict", "yes"))),
    ("budget_conflict=yes", TermQuery(Term("budget_conflict", "yes"))),
]
for label, query in checks:
    print(f"  {label:24} -> {searcher.count(query)}")

print("\nNajčastejšie žánre:")
terms = MultiTerms.getTerms(reader, "genre")
counts = []
it = terms.iterator()
for ref in BytesRefIterator.cast_(it):
    counts.append((it.docFreq(), ref.utf8ToString()))
for freq, genre in sorted(counts, reverse=True)[:15]:
    print(f"  {genre:18} {freq}")

print("\nTest zoradenia: director:nolan podľa ratingu")
sort = Sort(SortField("rating_sort", SortField.Type.LONG, True))
for sd in searcher.search(TermQuery(Term("directors", "nolan")), 5, sort).scoreDocs:
    d = stored.document(sd.doc)
    print(f"  {d.get('rating') or '-':>5}  {d.get('title')} ({d.get('year')})")

print("\nTest zoradenia: genre=comedy podľa roku")
sort = Sort(SortField("year_sort", SortField.Type.LONG, True))
for sd in searcher.search(TermQuery(Term("genre", "comedy")), 5, sort).scoreDocs:
    d = stored.document(sd.doc)
    print(f"  {d.get('year')}  {d.get('title')}")

print("\nPrvých 5 dokumentov:")
for sd in searcher.search(MatchAllDocsQuery(), 5).scoreDocs:
    doc = stored.document(sd.doc)
    print(" ", doc.get("doc_id"), "|", doc.get("year"), "|", doc.get("source"))

reader.close()
