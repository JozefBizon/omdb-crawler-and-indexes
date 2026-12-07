import argparse
import csv
import math
import re
import unicodedata

from collections import Counter, defaultdict
from pathlib import Path


TOKEN_PATTERN = re.compile(r"[^\W\d_]+", re.UNICODE)


def normalize(text):
    text = unicodedata.normalize("NFC", text or "")
    return " ".join(text.casefold().split())


def tokenize(text):
    return TOKEN_PATTERN.findall(normalize(text))


def read_tsv(path, required_columns):
    path = Path(path)

    with path.open(
        "r",
        encoding="utf-8-sig",
        newline="",
    ) as stream:
        reader = csv.DictReader(stream, delimiter="\t")

        missing = set(required_columns) - set(reader.fieldnames or [])

        if missing:
            raise ValueError(
                f"V súbore {path.name} chýbajú stĺpce: " + ", ".join(sorted(missing))
            )

        yield from reader


def optional_int(value):
    value = (value or "").strip()
    return int(value) if value else None


def optional_float(value):
    value = (value or "").strip()

    if not value:
        return None

    number = float(value)

    if not math.isfinite(number):
        raise ValueError(f"Neplatné číslo: {value}")

    return number


class MovieSearch:
    def __init__(self, index_directory):
        self.directory = Path(index_directory)

        self.documents = {}
        self.field_indexes = defaultdict(lambda: defaultdict(set))
        self.postings = defaultdict(dict)
        self.df = {}
        self.idf = {"A": {}, "B": {}}
        self.norms = {"A": {}, "B": {}}
        self.metadata = {}

        self.load_index()

    def load_index(self):
        for row in read_tsv(
            self.directory / "metadata.tsv",
            ("key", "value"),
        ):
            self.metadata[row["key"]] = row["value"]

        if self.metadata.get("format_version") != "2":
            raise ValueError(
                "Nepodporovaná verzia indexu. Vytvor index posledným build_index.py."
            )

        if self.metadata.get("storage_format") != "tsv-directory":
            raise ValueError("Index nemá očakávaný TSV formát.")

        expected_tokenization = (
            "v1: NFC, casefold, Unicode letters, no stopwords removed"
        )

        if self.metadata.get("tokenization") != expected_tokenization:
            raise ValueError(
                "Tokenizácia indexu sa nezhoduje s tokenizáciou vyhľadávača."
            )

        for row in read_tsv(
            self.directory / "documents.tsv",
            ("doc_id", "title", "year_value", "rating_value"),
        ):
            doc_id = row["doc_id"]

            if doc_id in self.documents:
                raise ValueError(f"Duplicitné doc_id: {doc_id}")

            row["year_value"] = optional_int(row["year_value"])
            row["rating_value"] = optional_float(row["rating_value"])

            self.documents[doc_id] = row

        for row in read_tsv(
            self.directory / "field_indexes.tsv",
            ("field", "value", "doc_id"),
        ):
            doc_id = row["doc_id"]
            self.check_document(doc_id)

            self.field_indexes[row["field"]][row["value"]].add(doc_id)

        for row in read_tsv(
            self.directory / "postings.tsv",
            ("term", "doc_id", "tf"),
        ):
            doc_id = row["doc_id"]
            self.check_document(doc_id)

            tf = int(row["tf"])

            if tf <= 0:
                raise ValueError("TF musí byť kladné celé číslo.")

            self.postings[row["term"]][doc_id] = tf

        for row in read_tsv(
            self.directory / "terms.tsv",
            ("term", "df", "idf_A", "idf_B"),
        ):
            term = row["term"]

            self.df[term] = int(row["df"])
            self.idf["A"][term] = optional_float(row["idf_A"])
            self.idf["B"][term] = optional_float(row["idf_B"])

            for method in ("A", "B"):
                value = self.idf[method][term]

                if value is None or value < 0:
                    raise ValueError(f"Neplatné IDF pre term {term!r}.")

        for row in read_tsv(
            self.directory / "norms.tsv",
            ("doc_id", "norm_A", "norm_B"),
        ):
            doc_id = row["doc_id"]
            self.check_document(doc_id)

            for method in ("A", "B"):
                value = optional_float(row[f"norm_{method}"])

                if value is None or value < 0:
                    raise ValueError(f"Neplatná norma dokumentu {doc_id}.")

                self.norms[method][doc_id] = value

        self.validate_index()

    def check_document(self, doc_id):
        if doc_id not in self.documents:
            raise ValueError(f"Index odkazuje na neexistujúci dokument {doc_id}.")

    def validate_index(self):
        expected_count = int(self.metadata["N"])

        if expected_count != len(self.documents):
            raise ValueError("Počet dokumentov nesúhlasí s metadátami.")

        if set(self.postings) != set(self.df):
            raise ValueError("Postings a slovník termov sa nezhodujú.")

        for term, postings in self.postings.items():
            if self.df[term] != len(postings):
                raise ValueError(f"Nesprávne DF pre term {term!r}.")

        for method in ("A", "B"):
            if set(self.norms[method]) != set(self.documents):
                raise ValueError(f"Chýbajú normy dokumentov pre metódu {method}.")

    def filter_movies(self, field, value, sort_by="rating"):
        if field == "year":
            value = str(value).strip()

            if not re.fullmatch(r"\d{4}", value):
                raise ValueError("Rok musí byť štvorciferné číslo.")

            key = str(int(value))

        else:
            key = normalize(value)

        doc_ids = self.field_indexes.get(field, {}).get(key, set())

        return self.sort_movies(doc_ids, sort_by)

    def sort_movies(self, doc_ids, sort_by):
        if sort_by not in ("title", "year", "rating"):
            raise ValueError(f"Neznáme radenie: {sort_by}")

        def sorting_key(doc_id):
            movie = self.documents[doc_id]
            title = normalize(movie["title"])

            if sort_by == "title":
                return (title, int(doc_id))

            number = movie[f"{sort_by}_value"]

            return (
                number is None,
                -number if number is not None else 0,
                title,
                int(doc_id),
            )

        return sorted(doc_ids, key=sorting_key)

    def search_text(self, query, method="A"):
        if method not in ("A", "B"):
            raise ValueError("IDF metóda musí byť A alebo B.")

        query_counts = Counter(tokenize(query))
        query_weights = {}

        for term, tf in query_counts.items():
            idf = self.idf[method].get(term, 0.0)
            weight = (1 + math.log10(tf)) * idf

            if weight > 0:
                query_weights[term] = weight

        query_norm = math.sqrt(sum(weight**2 for weight in query_weights.values()))

        if query_norm == 0:
            return []

        numerators = defaultdict(float)

        for term, query_weight in query_weights.items():
            idf = self.idf[method][term]

            for doc_id, tf in self.postings[term].items():
                document_weight = (1 + math.log10(tf)) * idf

                numerators[doc_id] += query_weight * document_weight

        results = []

        for doc_id, numerator in numerators.items():
            document_norm = self.norms[method][doc_id]

            if document_norm > 0:
                score = numerator / (query_norm * document_norm)

                results.append((doc_id, score))

        return sorted(
            results,
            key=lambda item: (-item[1], int(item[0])),
        )

    def print_movies(self, doc_ids, limit=10, scores=None):
        print(f"Nájdených filmov: {len(doc_ids)}")

        if not doc_ids:
            return

        print(f"Zobrazujem: {min(limit, len(doc_ids))}")

        for position, doc_id in enumerate(
            doc_ids[:limit],
            start=1,
        ):
            movie = self.documents[doc_id]

            year = movie["year_value"]
            rating = movie["rating_value"]

            year_text = str(year) if year is not None else "?"
            rating_text = (
                f"{rating:.2f}" if rating is not None else "údaj nie je dostupný"
            )

            print(f"\n{position}. {movie['title']} ({year_text})")

            print(f"   ID: {doc_id}")
            print(f"   Rating: {rating_text}")

            if scores is not None:
                print(f"   Textové skóre: {scores[doc_id]:.6f}")

            for column, label in (
                ("directors", "Réžia"),
                ("genres", "Žánre"),
                ("url", "URL"),
            ):
                value = (movie.get(column) or "").strip()

                if value:
                    print(f"   {label}: {value}")

    def print_finances(self, title, year=None):
        doc_ids = self.filter_movies(
            "title",
            title,
            sort_by="year",
        )

        if year is not None:
            doc_ids = [
                doc_id
                for doc_id in doc_ids
                if self.documents[doc_id]["year_value"] == year
            ]

        if not doc_ids:
            print("Film sa nenašiel.")
            return

        if len(doc_ids) > 1:
            print("Názvu zodpovedá viac filmov. Upresni rok pomocou --year.")

            self.print_movies(
                doc_ids,
                limit=len(doc_ids),
            )
            return

        movie = self.documents[doc_ids[0]]
        movie_year = movie["year_value"]

        print(f"{movie['title']} ({movie_year if movie_year is not None else '?'})")

        missing_values = {
            "",
            "n/a",
            "unknown",
            "null",
            "none",
        }

        for column, label in (
            ("budget", "Rozpočet"),
            ("revenue", "Tržby"),
        ):
            value = (movie.get(column) or "").strip()

            if normalize(value) in missing_values:
                value = "údaj nie je dostupný"

            print(f"{label}: {value}")

        if movie.get("url"):
            print(f"Zdrojový záznam: {movie['url']}")

    def print_statistics(self):
        for key, label in (
            ("source_name", "Vstupný súbor"),
            ("created_at_utc", "Index vytvorený UTC"),
            ("N", "Počet filmov"),
            ("total_tokens", "Počet tokenov"),
            ("unique_terms", "Počet unikátnych termov"),
        ):
            print(f"{label}: {self.metadata.get(key, '?')}")

        print("\nVyplnenosť polí:")

        for key, value in sorted(self.metadata.items()):
            if key.startswith("field_coverage."):
                field = key.removeprefix("field_coverage.")
                print(f"  {field}: {value}")

        print("\nVyradené riadky:")

        found = False

        for key, value in sorted(self.metadata.items()):
            if key.startswith("skipped."):
                reason = key.removeprefix("skipped.")
                print(f"  {reason}: {value}")
                found = True

        if not found:
            print("  Žiadne.")


def main():
    parser = argparse.ArgumentParser(
        description="Vyhľadávanie nad uloženým TSV indexom filmov."
    )

    parser.add_argument(
        "index_directory",
        type=Path,
        help="Priečinok vytvorený pomocou build_index.py.",
    )

    parser.add_argument(
        "query_type",
        choices=(
            "director",
            "actor",
            "genre",
            "year",
            "title",
            "finance",
            "text",
            "stats",
        ),
    )

    parser.add_argument(
        "value",
        nargs="?",
        help="Hľadané meno, názov, rok, žáner alebo text.",
    )

    parser.add_argument(
        "--sort",
        choices=("rating", "year", "title"),
        default=None,
        help="Radenie poľových výsledkov.",
    )

    parser.add_argument(
        "--limit",
        type=int,
        default=10,
    )

    parser.add_argument(
        "--method",
        choices=("A", "B"),
        default="A",
        help="IDF metóda pre textové vyhľadávanie.",
    )

    parser.add_argument(
        "--year",
        type=int,
        help="Upresnenie filmu pri dopyte finance.",
    )

    args = parser.parse_args()

    if args.limit < 1:
        parser.error("--limit musí byť aspoň 1.")

    if args.query_type != "stats" and not (args.value or "").strip():
        parser.error("Zadaj aj hľadanú hodnotu.")

    if args.query_type == "text" and args.sort is not None:
        parser.error(
            "Textové výsledky sa radia podľa relevantnosti; "
            "--sort použi pri poľových dopytoch."
        )

    if args.year is not None and args.query_type != "finance":
        parser.error("--year sa používa pri dopyte finance.")

    try:
        search = MovieSearch(args.index_directory)

        if args.query_type == "stats":
            search.print_statistics()

        elif args.query_type == "finance":
            search.print_finances(
                args.value,
                year=args.year,
            )

        elif args.query_type == "text":
            results = search.search_text(
                args.value,
                method=args.method,
            )

            print(f"Textový dopyt: {args.value}")
            print(f"IDF metóda: {args.method}")

            search.print_movies(
                [doc_id for doc_id, _ in results],
                limit=args.limit,
                scores=dict(results),
            )

            if not results:
                print("Dopyt nemá zhodu s nenulovou váhou pre zvolenú metódu.")

        else:
            default_sort = "title" if args.query_type == "year" else "rating"

            sort_by = args.sort or default_sort

            doc_ids = search.filter_movies(
                args.query_type,
                args.value,
                sort_by=sort_by,
            )

            print(f"Filter: {args.query_type} = {args.value}")
            print(f"Radenie: {sort_by}")

            search.print_movies(
                doc_ids,
                limit=args.limit,
            )

    except (
        OSError,
        ValueError,
        UnicodeError,
        csv.Error,
        KeyError,
    ) as error:
        parser.exit(1, f"Chyba pri vyhľadávaní: {error}\n")


if __name__ == "__main__":
    main()
