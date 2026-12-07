import argparse
import csv
import hashlib
import math
import os
import re
import time
import unicodedata

from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


TEXT_FIELDS = (
    "title",
    "description",
    "directors",
    "cast",
    "genres",
)

LIST_FIELDS = {
    "director": "directors",
    "actor": "cast",
    "genre": "genres",
}

OUTPUT_FILES = (
    "documents.tsv",
    "field_indexes.tsv",
    "postings.tsv",
    "terms.tsv",
    "norms.tsv",
    "metadata.tsv",
)

TOKEN_PATTERN = re.compile(r"[^\W\d_]+", re.UNICODE)
MOVIE_PATH = re.compile(r"/en/de/movie/\d+(?:-[^/]+)?/?$")


def normalize(text):
    text = unicodedata.normalize("NFC", text or "")
    return " ".join(text.casefold().split())


def tokenize(text):
    return TOKEN_PATTERN.findall(normalize(text))


def parse_year(text):
    text = (text or "").strip()

    if re.fullmatch(r"\d{4}", text):
        return int(text)

    return None


def parse_rating(text):
    text = (text or "").strip()

    if not re.fullmatch(r"\d+(?:[.,]\d+)?", text):
        return None

    value = float(text.replace(",", "."))

    return value if math.isfinite(value) else None


def weighted_tf(tf):
    return 1 + math.log10(tf) if tf > 0 else 0.0


def calculate_idf(n, df, method):
    if method == "A":
        return math.log10(n / df)

    if method == "B":
        # Ošetruje aj df == n bez počítania logaritmu nuly.
        if df >= n / 2:
            return 0.0

        return math.log10((n - df) / df)

    raise ValueError(f"Neznáma IDF metóda: {method}")


def build_index(source):
    started = time.perf_counter()
    source = Path(source)

    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()

    documents = {}

    fields = {name: defaultdict(set) for name in (*LIST_FIELDS, "year", "title")}

    postings = defaultdict(dict)
    seen_urls = set()
    skipped = Counter()

    total_rows = 0
    total_tokens = 0

    with source.open(
        "r",
        encoding="utf-8-sig",
        newline="",
    ) as stream:
        reader = csv.DictReader(stream, delimiter="\t")

        required = set(TEXT_FIELDS) | {
            "url",
            "year",
            "rating",
        }

        missing = required - set(reader.fieldnames or [])

        if missing:
            raise ValueError("V TSV chýbajú stĺpce: " + ", ".join(sorted(missing)))

        has_status = "status" in reader.fieldnames

        for row in reader:
            total_rows += 1

            if has_status and normalize(row.get("status")) != "ok":
                skipped["status_not_ok"] += 1
                continue

            url = (row.get("url") or "").strip()
            parsed = urlsplit(url)

            valid_host = parsed.hostname in (
                "omdb.org",
                "www.omdb.org",
            )

            valid_movie_path = MOVIE_PATH.fullmatch(parsed.path)

            if not valid_host or not valid_movie_path:
                skipped["not_movie_detail"] += 1
                continue

            title = (row.get("title") or "").strip()

            if not title or normalize(title) == "welcome to omdb":
                skipped["invalid_title"] += 1
                continue

            url_key = parsed.path.rstrip("/")

            if url_key in seen_urls:
                skipped["duplicate_url"] += 1
                continue

            seen_urls.add(url_key)

            # Textové docID sa zachová aj v uložených TSV.
            doc_id = str(len(documents))

            document = {
                key: value or "" for key, value in row.items() if key is not None
            }

            document["title"] = title
            document["year_value"] = parse_year(row.get("year"))
            document["rating_value"] = parse_rating(row.get("rating"))

            documents[doc_id] = document

            # Presný index názvu.
            fields["title"][normalize(title)].add(doc_id)

            # Presný index roku.
            year = document["year_value"]

            if year is not None:
                fields["year"][str(year)].add(doc_id)

            # Presné indexy režisérov, hercov a žánrov.
            for field, column in LIST_FIELDS.items():
                values = (row.get(column) or "").split("|")

                for value in values:
                    key = normalize(value)

                    if key:
                        fields[field][key].add(doc_id)

            # Textový invertovaný index.
            text = " ".join(row.get(field) or "" for field in TEXT_FIELDS)

            tokens = tokenize(text)

            document["token_count"] = len(tokens)
            total_tokens += len(tokens)

            term_frequencies = Counter(tokens)

            for term, tf in term_frequencies.items():
                postings[term][doc_id] = tf

    n = len(documents)

    if n == 0:
        raise ValueError("Po filtrovaní nezostal žiadny film. Index nebol uložený.")

    df = {term: len(items) for term, items in postings.items()}

    idf = {
        "A": {},
        "B": {},
    }

    norms = {}

    for method in idf:
        squared_norms = dict.fromkeys(documents, 0.0)

        for term, items in postings.items():
            idf_value = calculate_idf(
                n=n,
                df=df[term],
                method=method,
            )

            idf[method][term] = idf_value

            for doc_id, tf in items.items():
                weight = weighted_tf(tf) * idf_value
                squared_norms[doc_id] += weight**2

        norms[method] = {
            doc_id: math.sqrt(value) for doc_id, value in squared_norms.items()
        }

    coverage_columns = (
        "directors",
        "cast",
        "genres",
        "year",
        "rating",
        "budget",
        "revenue",
    )

    metadata = {
        "format_version": 2,
        "storage_format": "tsv-directory",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_name": source.name,
        "source_sha256": source_hash,
        "source_size_bytes": source.stat().st_size,
        "input_rows": total_rows,
        "N": n,
        "total_tokens": total_tokens,
        "unique_terms": len(postings),
        "skipped": dict(skipped),
        "indexed_fields": list(TEXT_FIELDS),
        "tokenization": ("v1: NFC, casefold, Unicode letters, no stopwords removed"),
        "doc_id_type": "string",
        "idf_methods": {
            "A": "log10(N/df)",
            "B": "max(0, log10((N-df)/df)); zero when df >= N/2",
        },
        "tf_weight": "1 + log10(tf)",
        "field_coverage": {
            column: sum(
                bool(document.get(column, "").strip())
                for document in documents.values()
            )
            for column in coverage_columns
        },
        "build_seconds": round(
            time.perf_counter() - started,
            6,
        ),
    }

    return {
        "metadata": metadata,
        "documents": documents,
        "field_indexes": {
            field: {
                value: sorted(doc_ids, key=int) for value, doc_ids in values.items()
            }
            for field, values in fields.items()
        },
        "postings": dict(postings),
        "df": df,
        "idf": idf,
        "norms": norms,
    }


def write_tsv(path, columns, rows):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")

    try:
        with temporary.open(
            "w",
            encoding="utf-8",
            newline="",
        ) as stream:
            writer = csv.writer(
                stream,
                delimiter="\t",
                quoting=csv.QUOTE_MINIMAL,
                lineterminator="\n",
            )

            writer.writerow(columns)
            writer.writerows(rows)

        os.replace(temporary, path)

    finally:
        if temporary.exists():
            temporary.unlink()


def flatten_metadata(value, prefix=""):
    if isinstance(value, dict):
        for key, child in sorted(value.items()):
            child_prefix = f"{prefix}.{key}" if prefix else str(key)

            yield from flatten_metadata(
                child,
                child_prefix,
            )

    elif isinstance(value, (list, tuple)):
        for position, child in enumerate(value):
            yield from flatten_metadata(
                child,
                f"{prefix}.{position}",
            )

    else:
        yield [prefix, value]


def save_index(index, output):
    output = Path(output)

    if output.exists() and not output.is_dir():
        raise ValueError(f"Výstup musí byť priečinok, nie súbor: {output}")

    output.mkdir(parents=True, exist_ok=True)

    documents = index["documents"]

    # Pôvodné údaje a pomocné hodnoty filmov.
    document_columns = sorted(
        {column for document in documents.values() for column in document}
    )

    write_tsv(
        output / "documents.tsv",
        ["doc_id", *document_columns],
        (
            [
                doc_id,
                *[documents[doc_id].get(column) for column in document_columns],
            ]
            for doc_id in sorted(documents, key=int)
        ),
    )

    # Jedna hodnota poľa môže odkazovať na viac filmov.
    write_tsv(
        output / "field_indexes.tsv",
        ["field", "value", "doc_id"],
        (
            [field, value, doc_id]
            for field, values in sorted(index["field_indexes"].items())
            for value, doc_ids in sorted(values.items())
            for doc_id in sorted(doc_ids, key=int)
        ),
    )

    # Frekvencia každého termu v jednotlivých filmoch.
    write_tsv(
        output / "postings.tsv",
        ["term", "doc_id", "tf"],
        (
            [term, doc_id, tf]
            for term, items in sorted(index["postings"].items())
            for doc_id, tf in sorted(
                items.items(),
                key=lambda item: int(item[0]),
            )
        ),
    )

    # DF a dve IDF váhy pre každý term.
    write_tsv(
        output / "terms.tsv",
        ["term", "df", "idf_A", "idf_B"],
        (
            [
                term,
                index["df"][term],
                index["idf"]["A"][term],
                index["idf"]["B"][term],
            ]
            for term in sorted(index["df"])
        ),
    )

    # Dĺžky váhových vektorov dokumentov.
    write_tsv(
        output / "norms.tsv",
        ["doc_id", "norm_A", "norm_B"],
        (
            [
                doc_id,
                index["norms"]["A"][doc_id],
                index["norms"]["B"][doc_id],
            ]
            for doc_id in sorted(documents, key=int)
        ),
    )

    # Nastavenia indexu a štatistiky.
    write_tsv(
        output / "metadata.tsv",
        ["key", "value"],
        flatten_metadata(index["metadata"]),
    )


def main():
    parser = argparse.ArgumentParser(
        description=("Vytvorenie a uloženie vlastného filmového indexu do TSV súborov.")
    )

    parser.add_argument(
        "tsv",
        type=Path,
        help="Vstupný movies_without_errors.tsv.",
    )

    parser.add_argument(
        "--output",
        type=Path,
        default=Path("indexes/own_movies"),
        help="Výstupný priečinok pre TSV indexy.",
    )

    args = parser.parse_args()

    source_path = args.tsv.resolve()

    if source_path == args.output.resolve():
        parser.error("Vstupný TSV a výstupný priečinok nesmú mať rovnakú cestu.")

    if any(source_path == (args.output / name).resolve() for name in OUTPUT_FILES):
        parser.error("Vstupný TSV by bol prepísaný jedným z výstupných súborov.")

    started = time.perf_counter()

    try:
        print(f"Načítavam dáta a vytváram index: {args.tsv}")

        index = build_index(args.tsv)

        print("Ukladám TSV súbory...")

        save_index(index, args.output)

        sizes = {name: (args.output / name).stat().st_size for name in OUTPUT_FILES}

    except (OSError, ValueError, UnicodeError, csv.Error) as error:
        parser.exit(1, f"Chyba: {error}\n")

    metadata = index["metadata"]

    print(f"\nIndex uložený do: {args.output}")
    print(f"Vstupné riadky: {metadata['input_rows']}")
    print(f"Počet filmov (N): {metadata['N']}")
    print(f"Počet tokenov: {metadata['total_tokens']}")
    print(f"Počet unikátnych termov: {metadata['unique_terms']}")

    skipped = metadata["skipped"]
    print(f"Vynechané riadky: {sum(skipped.values())}")

    for reason, count in sorted(skipped.items()):
        print(f"  {reason}: {count}")

    print("\nVyplnenosť polí:")

    for field, count in metadata["field_coverage"].items():
        print(f"  {field}: {count}/{metadata['N']}")

    print("\nVytvorené súbory:")

    for name, size in sizes.items():
        print(f"  {name}: {size:,} bajtov")

    total_size = sum(sizes.values())
    elapsed = time.perf_counter() - started

    print(f"\nCelková veľkosť indexu: {total_size:,} bajtov")
    print(f"Celkový čas vrátane uloženia: {elapsed:.3f} s")


if __name__ == "__main__":
    main()
