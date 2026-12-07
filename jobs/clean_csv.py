import re

from pyspark.sql import SparkSession
from pyspark.sql.functions import udf
from pyspark.sql.types import StringType


spark = SparkSession.builder.appName("clean-csv").getOrCreate()
# spolocny modul (zanre, peniaze) musi byt dostupny aj na workeroch
spark.sparkContext.addPyFile("/jobs/common.py")

import common  # noqa: E402


def clean_text(s):
    if not s:
        return None
    s = re.sub(r"<ref[^>]*>.*?</ref>", "", s, flags=re.DOTALL)
    s = re.sub(r"\{\{[^{}]*\}\}", "", s, flags=re.DOTALL)
    s = re.sub(r"<[^>]+>", "", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip(" ,") or None


def clean_money(s):
    """'$11 million<ref>...' -> '$11,000,000' (jednotny tvar mena + cele cislo)."""
    return common.format_money(common.parse_money(s))


def clean_list(s):
    """'A,B ,  C' -> 'A, B, C' bez duplicit."""
    if not s:
        return None
    seen, out = set(), []
    for part in s.split(","):
        part = clean_text(part)
        if part and part.lower() not in seen:
            seen.add(part.lower())
            out.append(part)
    return ", ".join(out) or None


def wiki_genres(categories):
    """'1992 comedy horror films|American films' -> 'comedy, horror'."""
    return common.canonical_str(categories, "|")


# citame priamo Parquet z extract_wiki.py (merge_parq.py uz nie je potrebny)
wiki = spark.read.parquet("/output/wiki_films")


clean_money_udf = udf(clean_money, StringType())
clean_text_udf = udf(clean_text, StringType())
clean_list_udf = udf(clean_list, StringType())
wiki_genres_udf = udf(wiki_genres, StringType())


wiki = wiki.withColumn("wiki_budget", clean_money_udf("wiki_budget"))
wiki = wiki.withColumn("wiki_gross", clean_money_udf("wiki_gross"))
wiki = wiki.withColumn("wiki_cast", clean_list_udf("wiki_cast"))
wiki = wiki.withColumn("wiki_director", clean_list_udf("wiki_director"))
wiki = wiki.withColumn("wiki_country", clean_list_udf("wiki_country"))
wiki = wiki.withColumn("wiki_language", clean_list_udf("wiki_language"))
wiki = wiki.withColumn("wiki_genres", wiki_genres_udf("wiki_categories"))
wiki = wiki.drop("wiki_categories")


# Parquet: bezpecny pre viacriadkove popisy a uvodzovky
wiki.write.mode("overwrite").parquet("/output/wiki_films_clean")


spark.stop()
