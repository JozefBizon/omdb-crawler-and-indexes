import csv
import glob
import sys

import lucene
from java.nio.file import Paths
from org.apache.lucene.analysis.standard import StandardAnalyzer
from org.apache.lucene.document import (
    Document,
    Field,
    IntPoint,
    NumericDocValuesField,
    SortedDocValuesField,
    StoredField,
    StringField,
    TextField,
)
from org.apache.lucene.index import IndexWriter, IndexWriterConfig
from org.apache.lucene.store import FSDirectory
from org.apache.lucene.util import BytesRef

csv.field_size_limit(sys.maxsize)
lucene.initVM()

INDEX = "lucene_index"
INPUT = sys.argv[1] if len(sys.argv) > 1 else "output/joined"


def to_int(value):
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def clean(value):
    value = (value or "").strip()
    return value or None


def add_text(doc, name, value, stored=True):
    value = clean(value)
    if value:
        doc.add(TextField(name, value, Field.Store.YES if stored else Field.Store.NO))


def add_int(doc, name, value, sortable=True):
    """IntPoint = rozsahove dopyty, StoredField = zobrazenie,
    NumericDocValuesField = zoradenie (SortField.Type.LONG)."""
    number = to_int(value)
    if number is not None:
        doc.add(IntPoint(name, number))
        doc.add(StoredField(name, number))
        if sortable:
            doc.add(NumericDocValuesField(f"{name}_sort", number))


def add_stored(doc, name, value):
    value = clean(value)
    if value:
        doc.add(StoredField(name, value))


def add_keyword(doc, name, value, stored=True):
    """Neanalyzovane pole na presny filter (StringField)."""
    value = clean(value)
    if value:
        doc.add(StringField(name, value, Field.Store.YES if stored else Field.Store.NO))


def add_multi(doc, name, value, sep=","):
    """Multi-value StringField: kazda hodnota zvlast, malymi pismenami."""
    seen = set()
    for part in (value or "").split(sep):
        part = part.strip().lower()
        if part and part not in seen:
            seen.add(part)
            doc.add(StringField(name, part, Field.Store.YES))


def rating_x100(value):
    try:
        return int(round(float(value) * 100))
    except (TypeError, ValueError):
        return None


files = sorted(glob.glob(f"{INPUT}/part-*.csv")) or sorted(
    glob.glob(f"{INPUT}/*.csv")
)
if not files:
    raise SystemExit(f"Nenasiel som ziadny {INPUT}/part-*.csv")

config = IndexWriterConfig(StandardAnalyzer())
# CREATE = stary index sa prepise, nie doplni (inak by vznikli duplicity)
config.setOpenMode(IndexWriterConfig.OpenMode.CREATE)
writer = IndexWriter(FSDirectory.open(Paths.get(INDEX)), config)

count = 0
for path in files:
    with open(path, encoding="utf-8", newline="") as handle:
        # process.py zapisuje uvodzovky zdvojene (""), bez escape znaku
        reader = csv.DictReader(handle, delimiter="\t", quotechar='"')
        for row in reader:
            title = (row.get("title") or row.get("wiki_title") or "").strip()
            year = (row.get("year") or "").strip()

            doc = Document()
            doc.add(StringField("doc_id", f"{title}|{year}", Field.Store.YES))

            # --- nazov ---
            add_text(doc, "title", title)
            doc.add(StringField("title_exact", title.lower(), Field.Store.NO))
            doc.add(SortedDocValuesField("title_sort", BytesRef(title.lower())))

            # --- rok: vybrana hodnota + obe povodne + priznak konfliktu ---
            add_int(doc, "year", year)
            add_stored(doc, "year_omdb", row.get("year_omdb"))
            add_stored(doc, "year_wiki", row.get("wiki_year"))
            add_keyword(doc, "year_conflict", row.get("year_conflict"))

            # --- ludia ---
            add_text(doc, "directors", row.get("directors"))
            add_stored(doc, "directors_omdb", row.get("directors_omdb"))
            add_text(doc, "cast", row.get("cast_all"))

            # --- rating (len crawler): x100, aby bol celociselny ---
            rating = rating_x100(row.get("rating"))
            if rating is not None:
                doc.add(IntPoint("rating", rating))
                doc.add(NumericDocValuesField("rating_sort", rating))
                doc.add(StoredField("rating", row.get("rating").strip()))

            # --- zanre: kanonicke (filter) + povodne z crawlera (zobrazenie) ---
            add_multi(doc, "genre", row.get("genres_all"))
            add_stored(doc, "genres_omdb", row.get("genres_omdb"))

            # --- runtime ---
            add_int(doc, "runtime", row.get("runtime"))
            add_keyword(doc, "runtime_conflict", row.get("runtime_conflict"))

            # --- peniaze: len zobrazenie + priznak konfliktu ---
            add_stored(doc, "budget", row.get("budget"))
            add_stored(doc, "budget_omdb", row.get("budget_omdb"))
            add_stored(doc, "wiki_budget", row.get("wiki_budget"))
            add_keyword(doc, "budget_conflict", row.get("budget_conflict"))
            add_stored(doc, "revenue", row.get("revenue"))
            add_stored(doc, "revenue_omdb", row.get("revenue_omdb"))
            add_stored(doc, "wiki_gross", row.get("wiki_gross"))
            add_keyword(doc, "revenue_conflict", row.get("revenue_conflict"))

            # --- wiki polia ---
            add_text(doc, "wiki_title", row.get("wiki_title"))
            add_text(doc, "wiki_director", row.get("wiki_director"))
            add_text(doc, "wiki_cast", row.get("wiki_cast"))
            add_multi(doc, "country", row.get("wiki_country"))
            add_multi(doc, "language", row.get("wiki_language"))
            add_text(doc, "description", row.get("wiki_description"), stored=False)

            add_keyword(doc, "source", row.get("source") or "")

            writer.addDocument(doc)
            count += 1

writer.commit()
writer.close()
print("Zaindexovaných dokumentov:", count)
