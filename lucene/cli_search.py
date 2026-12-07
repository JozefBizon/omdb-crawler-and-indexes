import re
import lucene
from java.nio.file import Paths
from org.apache.lucene.analysis.standard import StandardAnalyzer
from org.apache.lucene.document import IntPoint
from org.apache.lucene.index import DirectoryReader, Term
from org.apache.lucene.queryparser.classic import QueryParser
from org.apache.lucene.search import (
    BooleanClause,
    BooleanQuery,
    IndexSearcher,
    MatchAllDocsQuery,
    Sort,
    SortField,
    TermQuery,
)
from org.apache.lucene.store import FSDirectory

# docker run --rm -it -v "${PWD}:/work" -w /work coady/pylucene python lucene/cli_search.py

INDEX = "lucene_index"
FIELDS = ["title", "directors", "cast", "description"]

HELP = """
Zadaj fulltext priamo, napr.:
  matrix
  star wars
  nolan batman

Filtre a nastavenia pridaj do dopytu:
  year:1999              presny rok
  year:1990-1999         rozsah
  year:>=2000            od roku
  genre:comedy           zaner (viac slov: genre:"science fiction")
  director:nolan         reziser (viac slov: director:"christopher nolan")
  actor:"tom hanks"      herec
  rating:>=7             rating od / do / rozsah (napr. rating:6-8)
  conflict:yes           len filmy, kde sa rok z omdb a wiki lisi
  source:both            both / movies_only / wiki_only
  sort:rating            rating (najlepsie) / year (najnovsie) / title (abecedne) / relevance
  limit:20               pocet vysledkov

Priklady:
  matrix year:1999
  space war year:1970-1990 source:both
  director:nolan sort:rating
  genre:horror year:1980-1989 sort:rating
  actor:"tom hanks" sort:year
  "the matrix"  a potom  :d 1   (rozpocet, trzby, hodnoty z oboch zdrojov)

Prikazy:
  :d N     detail N-teho vysledku
  :help    pomoc
  :q       koniec
"""

lucene.initVM()
reader = DirectoryReader.open(FSDirectory.open(Paths.get(INDEX)))
searcher = IndexSearcher(reader)
stored = searcher.storedFields()
analyzer = StandardAnalyzer()


def total_hits(top):
    th = top.totalHits
    v = getattr(th, "value", th)
    return v() if callable(v) else v


def text_query(text):
    builder = BooleanQuery.Builder()
    for field in FIELDS:
        try:
            q = QueryParser(field, analyzer).parse(text)
        except Exception:
            continue
        builder.add(q, BooleanClause.Occur.SHOULD)
    return builder.build()


def int_range(field, spec, scale=1, top=9999):
    """'1999' / '1990-1999' / '>=2000' / '<=1980' -> IntPoint range."""
    try:
        if spec.startswith(">="):
            return IntPoint.newRangeQuery(field, int(float(spec[2:]) * scale), top)
        if spec.startswith("<="):
            return IntPoint.newRangeQuery(field, 0, int(float(spec[2:]) * scale))
        if "-" in spec:
            a, b = spec.split("-", 1)
            return IntPoint.newRangeQuery(
                field, int(float(a) * scale), int(float(b) * scale)
            )
        v = int(float(spec) * scale)
        # rating:7 = 7.00 az 7.99
        return IntPoint.newRangeQuery(field, v, v + scale - 1)
    except ValueError:
        return None


def year_filter(spec):
    return int_range("year", spec)


def rating_filter(spec):
    # rating je v indexe ulozeny x100 (6.73 -> 673)
    return int_range("rating", spec, scale=100, top=1000)


def phrase_filter(field, value):
    """director:/actor: -> fraza v analyzovanom poli ('christopher nolan')."""
    try:
        return QueryParser(field, analyzer).parse(
            '"' + QueryParser.escape(value) + '"'
        )
    except Exception:
        return None


def genre_filter(value):
    return TermQuery(Term("genre", value.replace("_", " ").lower()))


# hodnota filtra: "viac slov" alebo jedno slovo
VALUE = r'(?:"([^"]+)"|(\S+))'


def value_of(m):
    return m.group(1) if m.group(1) is not None else m.group(2)


FILTERS = (
    (r"\byear:(\S+)", lambda m: year_filter(m.group(1))),
    (r"\brating:(\S+)", lambda m: rating_filter(m.group(1))),
    (r"\bsource:(\w+)", lambda m: TermQuery(Term("source", m.group(1)))),
    (r"\bconflict:(\w+)", lambda m: TermQuery(Term("year_conflict", m.group(1)))),
    (r"\bgenre:" + VALUE, lambda m: genre_filter(value_of(m))),
    (r"\bdirector:" + VALUE, lambda m: phrase_filter("directors", value_of(m))),
    (r"\bactor:" + VALUE, lambda m: phrase_filter("cast", value_of(m))),
)


def make_sort(name):
    if name == "rating":
        return Sort(SortField("rating_sort", SortField.Type.LONG, True))
    if name == "year":
        return Sort(SortField("year_sort", SortField.Type.LONG, True))
    if name == "title":
        return Sort(SortField("title_sort", SortField.Type.STRING))
    return None


def build(line):
    filters, sort, limit = [], None, 10
    text = line

    for pattern, handler in FILTERS:
        # filter sa moze opakovat: genre:comedy genre:horror = oba zanre naraz
        for m in list(re.finditer(pattern, text)):
            q = handler(m)
            if q is not None:
                filters.append(q)
            text = text.replace(m.group(0), " ")

    m = re.search(r"\bsort:(\w+)", text)
    if m:
        sort = make_sort(m.group(1))
        text = text.replace(m.group(0), " ")

    m = re.search(r"\blimit:(\d+)", text)
    if m:
        limit = max(1, min(int(m.group(1)), 100))
        text = text.replace(m.group(0), " ")

    text = text.strip()
    main = text_query(text) if text else MatchAllDocsQuery()

    if not filters:
        return main, sort, limit

    builder = BooleanQuery.Builder()
    builder.add(main, BooleanClause.Occur.MUST)
    for f in filters:
        builder.add(f, BooleanClause.Occur.FILTER)
    return builder.build(), sort, limit


def render(top):
    hits = total_hits(top)
    print(f"\nNajdenych: {hits}")
    if hits == 0:
        return []
    docs = []
    for rank, sd in enumerate(top.scoreDocs, 1):
        d = stored.document(sd.doc)
        docs.append(d)
        genres = ", ".join(list(d.getValues("genre"))[:3])
        score = sd.score if sd.score == sd.score else 0.0  # NaN pri sort bez skore
        print(
            f"{rank:>2}. {d.get('title')} ({d.get('year')})"
            f"  [{d.get('source')}]"
            f"  {d.get('directors') or '-'}"
            f"  rating={d.get('rating') or '-'}"
            f"  {genres}"
            f"  skore={score:.2f}"
        )
    return docs


def detail(doc):
    print()
    for name in (
        "doc_id",
        "title",
        "year",
        "year_omdb",
        "year_wiki",
        "year_conflict",
        "directors",
        "directors_omdb",
        "rating",
        "genre",
        "genres_omdb",
        "cast",
        "runtime",
        "runtime_conflict",
        "budget",
        "budget_omdb",
        "wiki_budget",
        "budget_conflict",
        "revenue",
        "revenue_omdb",
        "wiki_gross",
        "revenue_conflict",
        "country",
        "language",
        "wiki_title",
        "source",
    ):
        values = list(doc.getValues(name))
        if values:
            print(f"  {name:<17} {', '.join(values)}")


print("Lucene fulltext CLI. ':help' pre pomoc, ':q' na koniec.")
last = []

while True:
    try:
        line = input("\nquery> ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        break

    if not line:
        continue
    if line in (":q", ":quit", "exit"):
        break
    if line == ":help":
        print(HELP)
        continue
    if line.startswith(":d"):
        parts = line.split()
        if len(parts) == 2 and parts[1].isdigit():
            idx = int(parts[1]) - 1
            if 0 <= idx < len(last):
                detail(last[idx])
            else:
                print("Neplatny index vysledku.")
        else:
            print("Pouzitie: :d N")
        continue

    try:
        query, sort, limit = build(line)
        top = (
            searcher.search(query, limit, sort)
            if sort
            else searcher.search(query, limit)
        )
        last = render(top)
    except Exception as exc:
        print(f"Chyba v dopyte: {exc}")

reader.close()
