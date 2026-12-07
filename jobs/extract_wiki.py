import re

from pyspark.sql import SparkSession, functions as F
from pyspark.sql.types import IntegerType, StringType, StructField, StructType


spark = (
    SparkSession.builder.appName("wiki-extract")
    .config("spark.sql.shuffle.partitions", "8")
    .getOrCreate()
)


# ---------- parsovanie infoboxu (UDF) ----------
LIST_TEMPLATES = re.compile(
    r"\{\{\s*(?:plainlist|plain list|flatlist|flat list|ubl|unbulleted list"
    r"|hlist|bulleted list|collapsible list|nowrap)\s*\|?",
    re.IGNORECASE,
)


def strip_noise(s):
    """Odstrani HTML komentare a referencie <ref>...</ref>."""
    s = re.sub(r"(?s)<!--.*?-->", "", s)
    s = re.sub(r"(?is)<ref[^>/]*/>", "", s)
    s = re.sub(r"(?is)<ref[^>]*>.*?</ref>", "", s)
    return s


def infobox_value(text, start, name):
    """Hodnota parametra '| name =' v infoboxe. Respektuje vnorene {{ }} a [[ ]],
    takze cely {{Plainlist|...}} blok sa vrati naraz."""
    m = re.compile(r"\|\s*" + name + r"\s*=", re.IGNORECASE).search(text, start)
    if not m:
        return None
    i, depth, n = m.end(), 0, len(text)
    while i < n:
        two = text[i : i + 2]
        if two in ("{{", "[["):
            depth += 1
            i += 2
            continue
        if two in ("}}", "]]"):
            if depth == 0:
                break
            depth -= 1
            i += 2
            continue
        if text[i] == "|" and depth == 0:
            break
        i += 1
    return text[m.end() : i].strip() or None


def list_values(value):
    """Plainlist / ubl / hlist / odrazky / <br> -> 'A, B, C'."""
    if not value:
        return None
    s = strip_noise(value)
    # [[Ciel|Text]] -> Text, [[Ciel]] -> Ciel
    s = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]+)\]\]", r"\1", s)
    # otvorenie zoznamovej sablony -> oddelovac
    s = LIST_TEMPLATES.sub("|", s)
    # ostatne sablony ({{sfn}}, {{efn}}, ...) prec
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"\{\{[^{}]*\}\}", "", s)
    s = s.replace("}}", "|")
    s = re.sub(r"(?i)<br\s*/?>", "|", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = re.sub(r"'{2,}", "", s)  # ''kurziva'' / '''tucne''', nie O'Brien
    out, seen = [], set()
    for part in re.split(r"[\n|*]+", s):
        part = part.strip(" ,;")
        # "class=nowrap" a podobne parametre sablon nie su mena
        if not part or "=" in part or len(part) > 80:
            continue
        key = part.lower()
        if key not in seen:
            seen.add(key)
            out.append(part)
    return ", ".join(out) or None


def released_year(value):
    """Najskorsi rok v poli released = rok premiery."""
    if not value:
        return None
    years = re.findall(r"(?<!\d)(1[89]\d\d|20\d\d)(?!\d)", strip_noise(value))
    return min(int(y) for y in years) if years else None


def runtime_minutes(value):
    """'117 minutes<!-- ... -->' / '{{Runtime|121}}' -> 117 / 121."""
    if not value:
        return None
    s = strip_noise(value)
    m = re.search(r"(\d{1,3})\s*(?:[–-]\s*\d+\s*)?min", s) or re.search(r"(\d{1,3})", s)
    return int(m.group(1)) if m else None


def raw_value(value):
    """Hodnota bez komentarov a referencii (peniaze cisti clean_csv.py)."""
    if not value:
        return None
    s = re.sub(r"\s+", " ", strip_noise(value)).strip()
    return s or None


def parse_page(text):
    if not text:
        return None
    m = re.search(r"(?i)\{\{\s*Infobox film", text)
    start = m.start() if m else 0

    def val(name):
        return infobox_value(text, start, name)

    cats = re.findall(r"\[\[\s*Category\s*:\s*([^\]|]+)", text)
    film_cats = [c.strip() for c in cats if c.strip().lower().endswith("films")]
    return (
        released_year(val("released")),
        list_values(val("director")),
        list_values(val("starring")),
        "|".join(film_cats) or None,
        raw_value(val("budget")),
        raw_value(val("gross")),
        runtime_minutes(val("runtime")),
        list_values(val("country")),
        list_values(val("language")),
    )


parse_udf = F.udf(
    parse_page,
    StructType(
        [
            StructField("year", IntegerType(), True),
            StructField("director", StringType(), True),
            StructField("cast", StringType(), True),
            StructField("categories", StringType(), True),
            StructField("budget", StringType(), True),
            StructField("gross", StringType(), True),
            StructField("runtime", IntegerType(), True),
            StructField("country", StringType(), True),
            StructField("language", StringType(), True),
        ]
    ),
)


# ---------- nacitanie dumpu ----------
schema = StructType(
    [
        StructField("title", StringType(), True),
        StructField(
            "revision",
            StructType(
                [
                    StructField(
                        "text",
                        StructType([StructField("_VALUE", StringType(), True)]),
                        True,
                    )
                ]
            ),
            True,
        ),
    ]
)


wiki_raw = (
    spark.read.format("xml")
    .option("rowTag", "page")
    .schema(schema)
    .load("/data/enwiki-latest-pages-articles.xml.bz2")
)


wiki = wiki_raw.select(
    F.col("title").alias("wiki_title"), F.col("revision.text._VALUE").alias("text")
).filter(F.col("text").isNotNull())


# len stránky s infoboxom filmu
wiki = wiki.filter(F.col("text").rlike(r"(?i)\{\{\s*Infobox film"))

wiki = wiki.withColumn("p", parse_udf("text"))


wiki = (
    # rok = najskorsi rok v poli released (premiera)
    wiki.withColumn("wiki_year", F.col("p.year"))
    # Plainlist / ubl / odrazky -> "A, B, C"
    .withColumn("wiki_director", F.col("p.director"))
    .withColumn("wiki_cast", F.col("p.cast"))
    # kategorie konciace na "films"; zaner z nich urci clean_csv.py
    .withColumn("wiki_categories", F.col("p.categories"))
    # peniaze ako surovy text (bez <ref>), normalizuje clean_csv.py
    .withColumn("wiki_budget", F.col("p.budget"))
    .withColumn("wiki_gross", F.col("p.gross"))
    .withColumn("wiki_runtime", F.col("p.runtime"))
    .withColumn("wiki_country", F.col("p.country"))
    .withColumn("wiki_language", F.col("p.language"))
    .withColumn(
        "title_clean",
        F.regexp_replace("wiki_title", r"\s*\((\d{4}\s+)?(film|movie)\)$", ""),
    )
    .withColumn(
        "wiki_awards",
        F.regexp_extract("text", r"(?i)\|\s*awards\s*=(.*?)(?:\n\||\n\}\})", 1),
    )
    .withColumn(
        "wiki_based_on",
        F.regexp_extract("text", r"(?i)\|\s*based_on\s*=\s*(.*?)(?:\n\||\n\}\})", 1),
    )
    .withColumn(
        "wiki_description",
        F.regexp_extract(
            "text",
            r"(?is)==+\s*(?:Plot|Synopsis)\s*==+\s*(.*?)(?=\n==+[^=\n]+==+\n|\Z)",
            1,
        ),
    )
    .withColumn(
        "wiki_description",
        F.regexp_replace("wiki_description", r"\[\[([^\]|]+)(\|[^\]]+)?\]\]", "$1"),
    )
    .withColumn(
        "wiki_description",
        F.regexp_replace("wiki_description", r"\{\{[^}]*\}\}", ""),
    )
    .withColumn(
        "wiki_description",
        F.regexp_replace("wiki_description", r"<[^>]+>", ""),
    )
    .withColumn(
        "wiki_description",
        F.regexp_replace("wiki_description", r"\s+", " "),
    )
    .withColumn(
        "wiki_description",
        F.substring("wiki_description", 1, 2000),
    )
    .drop("text", "p")
)


# uloženie výsledku
wiki.write.mode("overwrite").parquet("/output/wiki_films")


spark.stop()
