from pyspark.sql import SparkSession, Window, functions as F
from pyspark.sql.types import StringType, StructField, StructType


spark = (
    SparkSession.builder.appName("movies-wiki")
    .config("spark.sql.shuffle.partitions", "8")
    .getOrCreate()
)
spark.sparkContext.addPyFile("/jobs/common.py")

import common  # noqa: E402


def norm(c):
    c = F.lower(F.trim(c))
    return F.regexp_replace(c, r"[^a-z0-9 ]", "")


# ---------- UDF ----------
def merge_lists(*values):
    """Zjednotenie zoznamov 'A, B' bez duplicit; poradie podla prveho zdroja."""
    seen, out = set(), []
    for value in values:
        for part in (value or "").split(","):
            part = part.strip()
            if part and part.lower() not in seen:
                seen.add(part.lower())
                out.append(part)
    return ", ".join(out) or None


def omdb_money(s):
    """Crawler ma sumy vacsinou bez meny ('2,600,000'); omdb/TMDB uvadza USD."""
    parsed = common.parse_money(s)
    if parsed and not parsed[0]:
        return "$", parsed[1]
    return parsed


def resolve_money(wiki, omdb):
    """Priorita: wiki (ma citacie), potom crawler.
    Konflikt = obe hodnoty v rovnakej mene a lisia sa o viac ako 10 %."""
    w, o = common.parse_money(wiki), omdb_money(omdb)
    if w and not w[0]:
        w = ("$", w[1])  # wiki suma bez meny je takmer vzdy v USD
    conflict = "no"
    if w and o and w[0] == o[0] and abs(w[1] - o[1]) > 0.1 * max(w[1], o[1]):
        conflict = "yes"
    return common.format_money(w or o), conflict


merge_lists_udf = F.udf(merge_lists, StringType())
money_udf = F.udf(
    resolve_money,
    StructType(
        [
            StructField("value", StringType(), True),
            StructField("conflict", StringType(), True),
        ]
    ),
)
fmt_money_udf = F.udf(lambda s: common.format_money(omdb_money(s)), StringType())
omdb_genres_udf = F.udf(lambda s: common.canonical_str(s, "|"), StringType())


def in_range(col, lo, hi):
    """Kontrola zmysluplnosti: hodnoty mimo rozsahu -> null."""
    return F.when((col >= lo) & (col <= hi), col)


WIKI_COLS = [
    "wiki_title",
    "wiki_year",
    "wiki_director",
    "wiki_cast",
    "wiki_budget",
    "wiki_gross",
    "wiki_country",
    "wiki_language",
    "wiki_runtime",
    "wiki_genres",
    "wiki_description",
]

OMDB_COLS = [
    "url",
    "title_omdb",
    "year_omdb",
    "directors_omdb",
    "rating_omdb",
    "runtime_omdb",
    "budget_omdb",
    "revenue_omdb",
    "cast_omdb",
    "genres_omdb",
]


# --- 1) Moje dáta (crawler) ---
movies = (
    spark.read.option("header", True)
    .option("sep", "\t")
    .option("multiLine", True)
    .csv("/data/movies.tsv")
    .filter(F.col("status") == "ok")
    .dropDuplicates(["url"])
    .withColumn("year_i", F.expr("try_cast(trim(year) as int)"))
    .withColumn("title_key", norm(F.col("title")))
    .select(
        "url",
        "title_key",
        "year_i",
        F.col("title").alias("title_omdb"),
        in_range(F.col("year_i"), 1870, 2030).alias("year_omdb"),
        F.regexp_replace("directors", r"\s*\|\s*", ", ").alias("directors_omdb"),
        in_range(F.expr("try_cast(trim(rating) as double)"), 0.0, 10.0).alias(
            "rating_omdb"
        ),
        in_range(
            F.regexp_extract("runtime", r"(\d+)", 1).cast("int"), 1, 600
        ).alias("runtime_omdb"),
        F.col("budget").alias("budget_omdb"),
        F.col("revenue").alias("revenue_omdb"),
        F.regexp_replace("cast", r"\s*\|\s*", ", ").alias("cast_omdb"),
        F.col("genres").alias("genres_omdb"),
    )
)


# --- 2) Wiki dáta (Parquet z clean_csv.py) ---
wiki = (
    spark.read.parquet("/output/wiki_films_clean")
    .withColumn("wiki_year", in_range(F.col("wiki_year").cast("int"), 1870, 2030))
    .withColumn("wiki_runtime", in_range(F.col("wiki_runtime").cast("int"), 1, 600))
    .filter(F.col("wiki_year").isNotNull())
    .withColumn("title_key", norm(F.col("title_clean")))
    .filter(F.col("title_key") != "")
    .filter(F.col("wiki_title").isNotNull())
    # len clanky: bez stranok typu "Wikipedia:...", "Template:...", "User:..."
    .filter(
        ~F.col("wiki_title").rlike(
            r"^(Wikipedia|Template|User|Draft|Portal|Category|File|Help|Module|MediaWiki|TimedText)( talk)?:"
        )
    )
)


# jedna wiki stránka = jeden riadok
w_title = Window.partitionBy("wiki_title").orderBy(
    F.length(F.coalesce(F.col("wiki_description"), F.lit(""))).desc(),
    F.col("wiki_year").asc(),
)
wiki = wiki.withColumn("rn", F.row_number().over(w_title)).filter("rn = 1").drop("rn")


# jeden riadok na (title_key, wiki_year)
w_key = Window.partitionBy("title_key", "wiki_year").orderBy(
    F.length(F.coalesce(F.col("wiki_description"), F.lit(""))).desc(),
    F.col("wiki_title").asc(),
)
wiki = wiki.withColumn("rn", F.row_number().over(w_key)).filter("rn = 1").drop("rn")
wiki = wiki.cache()


# --- 3) LEFT JOIN: title_key + rok (±1) ---
joined = movies.alias("m").join(
    wiki.alias("w"),
    (F.col("m.title_key") == F.col("w.title_key"))
    & (F.abs(F.col("m.year_i") - F.col("w.wiki_year")) <= 1),
    "left",
)


# --- 4) Jeden riadok na film: presný rok > ±1 rok ---
year_score = F.when(F.col("m.year_i") == F.col("w.wiki_year"), 0).otherwise(1)
w_best = Window.partitionBy("m.url").orderBy(
    year_score.asc(), F.col("w.wiki_title").asc_nulls_last()
)
joined = (
    joined.withColumn("rn", F.row_number().over(w_best)).filter("rn = 1").drop("rn")
)


# A) moje filmy + wiki zhoda (alebo null)
matched = joined.select(
    *[F.col(f"m.{c}") for c in OMDB_COLS],
    F.col("w.title_clean").alias("title_wiki"),
    *[F.col(f"w.{c}") for c in WIKI_COLS],
).withColumn(
    "source",
    F.when(F.col("wiki_title").isNotNull(), "both").otherwise("movies_only"),
)


# B) wiki stránky, ktoré nepripojil žiadny z mojich filmov
used = matched.filter(F.col("wiki_title").isNotNull()).select("wiki_title").distinct()
wiki_only = (
    wiki.join(used, "wiki_title", "left_anti")
    .select(
        *[F.lit(None).cast(movies.schema[c].dataType).alias(c) for c in OMDB_COLS],
        F.col("title_clean").alias("title_wiki"),
        *[F.col(c) for c in WIKI_COLS],
    )
    .withColumn("source", F.lit("wiki_only"))
)


# C) všetko dokopy
combined = matched.unionByName(wiki_only)


# --- 5) Výber „pravdy“: priorita zdroja pre každé pole + príznak konfliktu ---
def conflict(a, b, cond):
    return F.when(a.isNotNull() & b.isNotNull() & cond, "yes").otherwise("no")


yo, yw = F.col("year_omdb"), F.col("wiki_year")
ro, rw = F.col("runtime_omdb"), F.col("wiki_runtime")

result = (
    combined
    # názov: crawler, inak wiki
    .withColumn("title", F.coalesce("title_omdb", "title_wiki"))
    # rok: skorší z oboch = rok premiéry (omdb.org/en/de môže mať nemecké uvedenie)
    .withColumn("year", F.least(yo, yw))
    .withColumn("year_conflict", conflict(yo, yw, yo != yw))
    # režisér: wiki (citované), inak crawler
    .withColumn("directors", F.coalesce("wiki_director", "directors_omdb"))
    # rating: iba crawler, wiki ho nemá
    .withColumn("rating", F.col("rating_omdb"))
    # žánre a herci: zjednotenie oboch zdrojov
    .withColumn("genres_omdb_norm", omdb_genres_udf("genres_omdb"))
    .withColumn("genres_all", merge_lists_udf("genres_omdb_norm", "wiki_genres"))
    .withColumn("cast_all", merge_lists_udf("cast_omdb", "wiki_cast"))
    # runtime: wiki, inak crawler; konflikt pri rozdiele > 5 min
    .withColumn("runtime", F.coalesce(rw, ro))
    .withColumn("runtime_conflict", conflict(ro, rw, F.abs(ro - rw) > 5))
    # peniaze: wiki, inak crawler; konflikt pri rozdiele > 10 % v rovnakej mene
    .withColumn("_b", money_udf("wiki_budget", "budget_omdb"))
    .withColumn("_r", money_udf("wiki_gross", "revenue_omdb"))
    .withColumn("budget", F.col("_b.value"))
    .withColumn("budget_conflict", F.col("_b.conflict"))
    .withColumn("revenue", F.col("_r.value"))
    .withColumn("revenue_conflict", F.col("_r.conflict"))
    .withColumn("budget_omdb", fmt_money_udf("budget_omdb"))
    .withColumn("revenue_omdb", fmt_money_udf("revenue_omdb"))
    .select(
        "url",
        "title",
        "year",
        "year_omdb",
        "wiki_year",
        "year_conflict",
        "directors",
        "directors_omdb",
        "rating",
        "genres_omdb",
        "genres_all",
        "cast_all",
        "runtime",
        "runtime_omdb",
        "wiki_runtime",
        "runtime_conflict",
        "budget",
        "budget_omdb",
        "wiki_budget",
        "budget_conflict",
        "revenue",
        "revenue_omdb",
        "wiki_gross",
        "revenue_conflict",
        "wiki_title",
        "wiki_director",
        "wiki_cast",
        "wiki_country",
        "wiki_language",
        "wiki_genres",
        "wiki_description",
        "source",
    )
    .cache()
)


# --- 6) Štatistiky ---
n_movies = movies.count()
n_wiki = wiki.count()
n_both = result.filter("source = 'both'").count()
n_movies_only = result.filter("source = 'movies_only'").count()
n_wiki_only = result.filter("source = 'wiki_only'").count()
n_total = result.count()
n_pages = (
    result.filter(F.col("wiki_title").isNotNull())
    .select("wiki_title")
    .distinct()
    .count()
)
n_with_wiki = n_both + n_wiki_only

stats = {
    "Moje filmy": n_movies,
    "Wiki filmov po dedupe": n_wiki,
    "Spárované (both)": n_both,
    "Len moje (movies_only)": n_movies_only,
    "Len wiki (wiki_only)": n_wiki_only,
    "Spolu riadkov": n_total,
    "Unikátnych wiki stránok vo výstupe": n_pages,
    "Riadkov s wiki": n_with_wiki,
}

both = result.filter("source = 'both'")
conflicts = {
    "Konflikt rok (both)": both.filter("year_conflict = 'yes'").count(),
    "Konflikt runtime > 5 min (both)": both.filter("runtime_conflict = 'yes'").count(),
    "Konflikt rozpočet > 10 % (both)": both.filter("budget_conflict = 'yes'").count(),
    "Konflikt tržby > 10 % (both)": both.filter("revenue_conflict = 'yes'").count(),
}
coverage = {
    "Dokumenty so žánrom": result.filter(F.col("genres_all").isNotNull()).count(),
    "Dokumenty s hercami": result.filter(F.col("cast_all").isNotNull()).count(),
    "Dokumenty s ratingom": result.filter(F.col("rating").isNotNull()).count(),
    "Dokumenty s rozpočtom": result.filter(F.col("budget").isNotNull()).count(),
    "Dokumenty s tržbami": result.filter(F.col("revenue").isNotNull()).count(),
}

for label, value in {**stats, **conflicts, **coverage}.items():
    print(f"{label}: {value}")

assert n_both + n_movies_only == n_movies, "Niektorý môj film chýba alebo je duplicitný"
assert n_pages <= n_wiki, "Viac wiki stránok ako vo vstupe"

warning = ""
if n_pages < n_with_wiki:
    warning = f"{n_with_wiki - n_pages} wiki stránok je pripojených k viacerým filmom"
    print(f"POZOR: {warning}")


# --- 6b) Zápis štatistík pre DokuWiki ---
def dokuwiki_table(f, rows, bold=()):
    f.write("^ Metrika ^ Hodnota ^\n")
    for label, value in rows.items():
        if label in bold:
            f.write(f"^ **{label}** ^ {value} ^\n")
        else:
            f.write(f"^ {label} ^ {value} ^\n")


with open("/output/join_stats.txt", "w", encoding="utf-8") as f:
    f.write("STATISTIKY JOINU\n")
    f.write("=" * 40 + "\n")
    for label, value in {**stats, **conflicts, **coverage}.items():
        f.write(f"{label}: {value}\n")
    if warning:
        f.write(f"POZOR: {warning}\n")

    f.write("\nDOKUWIKI TABULKA - JOIN\n")
    f.write("=" * 40 + "\n")
    dokuwiki_table(f, stats, bold=("Unikátnych wiki stránok vo výstupe",))

    f.write("\nDOKUWIKI TABULKA - KONFLIKTY\n")
    f.write("=" * 40 + "\n")
    dokuwiki_table(f, conflicts)

    f.write("\nDOKUWIKI TABULKA - POKRYTIE POLÍ\n")
    f.write("=" * 40 + "\n")
    dokuwiki_table(f, coverage)

    f.write("\nDOKUWIKI TEXT\n")
    f.write("=" * 40 + "\n")
    f.write(
        f"Z celkového počtu {n_movies} filmov z crawlera sa podarilo "
        f"spárovať {n_both} s wiki stránkou. "
        f"Zostalo {n_movies_only} filmov bez wiki protistrany. "
        f"Wiki obsahuje {n_wiki} filmových stránok po deduplikácii, "
        f"z toho {n_wiki_only} sa nepripojilo k žiadnemu filmu. "
        f"Vo výsledku je **{n_pages} unikátnych wiki stránok**.\n"
    )

print("\nŠtatistiky zapísané do /output/join_stats.txt")


# --- 7) Výstup ---
(
    result.coalesce(1)
    .write.mode("overwrite")
    .option("header", True)
    .option("sep", "\t")
    # standardne CSV: uvodzovky sa zdvojuju ("") namiesto \" -> hodnota
    # konciaca spatnou lomkou nerozbije riadok v Python csv citacke
    .option("escape", '"')
    .csv("/output/joined")
)


spark.stop()
