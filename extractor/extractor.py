import csv
import gzip
import re
import zlib
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent

PAGES_DIR = BASE_DIR / "pages"
LINKS_FILE = BASE_DIR / "movie_links.txt"
OUTPUT_FILE = BASE_DIR / "movies.tsv"


def load_html(path):
    data = path.read_bytes()

    if data.startswith(b"\x1f\x8b"):
        try:
            data = gzip.decompress(data)
        except (OSError, EOFError, zlib.error) as error:
            raise ValueError("Gzip obsah sa nepodarilo dekomprimovat") from error

    elif data.startswith(b"\x1f\xef\xbf\xbd\x08"):
        raise ValueError("Poskodeny gzip obsah: treba znovu stiahnut stranku")

    html = data.decode("utf-8-sig")

    if not re.search(
        r"<(?:html|head|body)\b",
        html,
        re.IGNORECASE,
    ):
        raise ValueError("Subor neobsahuje rozpoznatelne HTML")

    return html


def clean_text(text):
    text = re.sub(r"<[^>]*>", " ", text)

    entities = {
        "&nbsp;": " ",
        "&amp;": "&",
        "&quot;": '"',
        "&#39;": "'",
        "&apos;": "'",
        "&lt;": "<",
        "&gt;": ">",
    }

    for entity, value in entities.items():
        text = text.replace(entity, value)

    return " ".join(text.split())


def find(pattern, html):
    match = re.search(
        pattern,
        html,
        re.DOTALL | re.IGNORECASE,
    )
    return clean_text(match.group(1)) if match else ""


def url_to_filename(url):
    path = re.sub(r"^https?://[^/]+", "", url)
    path = re.split(r"[?#]", path)[0]
    filename = path.strip("/").replace("/", "_")
    filename = re.sub(r"[^A-Za-z0-9._-]", "_", filename)
    return filename + ".html"


def extract_movie(html):
    title = find(
        r'<div\b[^>]*\bid="headline"[^>]*>.*?<h2[^>]*>(.*?)</h2>',
        html,
    )

    year = find(
        r'<div\b[^>]*\bid="headline_details"[^>]*>.*?'
        r'<a[^>]*href="[^"]*/encyclopedia/year/\d{4}"[^>]*>'
        r"(.*?)</a>",
        html,
    )

    description = find(
        r'<p\b[^>]*\bid="abstract"[^>]*>(.*?)</p>',
        html,
    )

    rating = find(
        r'<div\b[^>]*\bid="overview-votes"[^>]*>.*?'
        r"<strong>\s*<a[^>]*>(.*?)</a>",
        html,
    )

    runtime = find(
        r'<div class="title">\s*Runtime:\s*</div>\s*'
        r'<div class="value"[^>]*>(.*?)</div>',
        html,
    )

    budget = find(
        r'<div class="title">\s*Budget:\s*</div>\s*'
        r'<div class="value"[^>]*>(.*?)</div>',
        html,
    )

    revenue = find(
        r'<div class="title">\s*Revenue:\s*</div>\s*'
        r'<div class="value"[^>]*>(.*?)</div>',
        html,
    )

    directors_html = re.search(
        r'<div class="title">\s*Director:\s*</div>\s*'
        r'<div class="value"[^>]*>(.*?)</div>',
        html,
        re.DOTALL | re.IGNORECASE,
    )

    directors = []
    if directors_html:
        directors = [
            clean_text(name)
            for name in re.findall(
                r"<a\b[^>]*>(.*?)</a>",
                directors_html.group(1),
                re.DOTALL | re.IGNORECASE,
            )
        ]

    # Prehlad obsadenia: od overview-cast po nadpis Categories.
    cast_section = re.search(
        r'id="overview-cast"(.*?)<h3>\s*Categories\s*</h3>',
        html,
        re.DOTALL | re.IGNORECASE,
    )

    cast = []
    if cast_section:
        cast = [
            clean_text(name)
            for name in re.findall(
                r"<h4>\s*<a\b[^>]*>(.*?)</a>\s*</h4>",
                cast_section.group(1),
                re.DOTALL | re.IGNORECASE,
            )
        ]

    genres_section = re.search(
        r'<ul\b[^>]*id="movie-categories-genre"[^>]*>(.*?)</ul>',
        html,
        re.DOTALL | re.IGNORECASE,
    )

    genres = []
    if genres_section:
        genres = [
            clean_text(name)
            for name in re.findall(
                r"<a\b[^>]*>(.*?)</a>",
                genres_section.group(1),
                re.DOTALL | re.IGNORECASE,
            )
        ]

    return {
        "title": title,
        "year": year,
        "description": description,
        "rating": rating,
        "runtime": runtime,
        "budget": budget,
        "revenue": revenue,
        "directors": " | ".join(dict.fromkeys(directors)),
        "cast": " | ".join(dict.fromkeys(cast)),
        "genres": " | ".join(dict.fromkeys(genres)),
    }


def main():
    columns = [
        "url",
        "source_file",
        "status",
        "error",
        "title",
        "year",
        "description",
        "rating",
        "runtime",
        "budget",
        "revenue",
        "directors",
        "cast",
        "genres",
    ]

    urls = LINKS_FILE.read_text(encoding="utf-8-sig").splitlines()
    urls = list(dict.fromkeys(url.strip() for url in urls if url.strip()))

    successful = 0
    failed = 0

    with OUTPUT_FILE.open(
        "w",
        encoding="utf-8",
        newline="",
    ) as output:
        writer = csv.DictWriter(
            output,
            fieldnames=columns,
            delimiter="\t",
        )
        writer.writeheader()

        for index, url in enumerate(urls, start=1):
            filename = url_to_filename(url)
            path = PAGES_DIR / filename

            row = {
                "url": url,
                "source_file": filename,
                "status": "error",
                "error": "",
            }

            try:
                html = load_html(path)
                row.update(extract_movie(html))

                if row["title"]:
                    row["status"] = "ok"
                    successful += 1
                else:
                    row["error"] = "Nenasiel sa nazov filmu"
                    failed += 1

            except (OSError, UnicodeError, ValueError) as error:
                row["error"] = " ".join(str(error).split())
                failed += 1

            writer.writerow(row)

            if index % 100 == 0:
                print(
                    f"Spracovane: {index}/{len(urls)} | "
                    f"OK: {successful} | Chyby: {failed}"
                )

    print(f"\nHotovo: {successful}/{len(urls)} uspesnych extrakcii.")
    print(f"Neuspesne extrakcie: {failed}")
    print(f"Vystup: {OUTPUT_FILE.name}")


if __name__ == "__main__":
    main()
