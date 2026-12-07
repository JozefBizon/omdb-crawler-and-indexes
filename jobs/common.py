"""Spolocne funkcie pre Spark joby: zanre a peniaze.

Wiki infobox film nema pole genre, zaner sa berie z kategorii stranky
(napr. "1992 comedy horror films"). Crawler ma vlastne nazvy zanrov
("Science Fiction", "Romantic Comedy"). Obe sa mapuju na rovnaku
mnozinu kanonickych zanrov malymi pismenami, aby sa dali spojit
a presne filtrovat v indexe.
"""

import re

# (regex nad nazvom kategorie / zanru, kanonicke zanre)
GENRE_RULES = [
    (r"\baction\b", ["action"]),
    (r"\badventure", ["adventure"]),
    (r"animat|cartoon", ["animation"]),
    (r"biograph|biopic", ["biography"]),
    (r"comed|comedies|satir|parod|farce|dramedy", ["comedy"]),
    (r"\bcrime\b|gangster|heist|mafia|noir|criminal", ["crime"]),
    (r"documentar", ["documentary"]),
    (r"drama|melodrama|dramedy|tragedy", ["drama"]),
    (r"\bfamily\b", ["family"]),
    (r"fantasy|fairy tale", ["fantasy"]),
    (r"histor|period piece", ["history"]),
    (r"horror|zombie|slasher|splatter|vampire", ["horror"]),
    (r"\bmusic|musical", ["music"]),
    (r"myster", ["mystery"]),
    (r"romanc|romantic", ["romance"]),
    (r"science fiction|sci-fi|space opera|hard sf|cyberpunk|dystopi", ["science fiction"]),
    (r"thriller", ["thriller"]),
    (r"(?<!cold )\bwar\b|anti-war|military", ["war"]),
    (r"\bwestern", ["western"]),
    (r"super ?hero", ["superhero"]),
    (r"\bsports?\b|boxing|football|baseball|basketball", ["sport"]),
    (r"disaster", ["disaster"]),
    (r"martial arts|kung fu|wuxia", ["martial arts"]),
    (r"\bteen", ["teen"]),
]

_COMPILED = [(re.compile(p, re.IGNORECASE), g) for p, g in GENRE_RULES]

# kategorie typu "Films set in Paris", "Films directed by X" nie su zanre
_SKIP = re.compile(r"^films\b", re.IGNORECASE)


def canonical(names):
    """Zoznam nazvov (kategorii alebo zanrov) -> zoradeny zoznam kanonickych zanrov."""
    out = set()
    for name in names or []:
        name = (name or "").strip()
        if not name or _SKIP.match(name):
            continue
        for rx, genres in _COMPILED:
            if rx.search(name):
                out.update(genres)
    return sorted(out)


def canonical_str(value, sep):
    """'Adventure | Science Fiction' -> 'adventure, science fiction' (alebo None)."""
    if not value:
        return None
    result = canonical(value.split(sep))
    return ", ".join(result) if result else None


# ---------- peniaze ----------
CURRENCIES = {
    "us$": "$", "usd": "$", "$": "$",
    "£": "£", "gbp": "£",
    "€": "€", "eur": "€",
    "¥": "¥", "jpy": "¥",
    "₹": "₹", "inr": "₹",
    "a$": "A$", "aud": "A$",
    "c$": "C$", "cad": "C$",
}
MULTIPLIERS = {"thousand": 1e3, "million": 1e6, "billion": 1e9, "crore": 1e7, "lakh": 1e5}

_MONEY = re.compile(
    r"(US\$|A\$|C\$|\$|£|€|¥|₹|\b(?:USD|GBP|EUR|JPY|INR|AUD|CAD)\b)?\s*"
    r"(\d[\d.,]*)(?:\s*[–—-]\s*\d[\d.,]*)?\s*(thousand|million|billion|crore|lakh)?",
    re.IGNORECASE,
)


def parse_money(s):
    """'$11–12 million<ref>..' / '{{US$|63 million}}' / '$11,000,000' -> ('$', 11000000).

    Pri rozsahu sa berie dolna hranica. Vrati None, ak sa suma neda urcit.
    """
    if not s:
        return None
    s = re.sub(r"(?s)<!--.*?-->", "", s)
    s = re.sub(r"(?is)<ref[^>]*>.*?</ref>|<ref[^>]*/>", "", s)
    s = s.replace("&nbsp;", " ").replace("\xa0", " ")
    # {{US$|63 million}} -> US$63 million
    s = re.sub(r"\{\{\s*([A-Za-z$£€¥₹]{1,4})\s*\|\s*([^{}|]+)[^{}]*\}\}", r"\1\2", s)
    s = re.sub(r"\{\{[^{}]*\}\}", "", s)
    s = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]+)\]\]", r"\1", s)
    s = re.sub(r"<[^>]+>", "", s)
    m = _MONEY.search(s)
    if not m:
        return None
    number = m.group(2).rstrip(".,")
    # 1,234,567 -> tisicove oddelovace; 11.6 -> desatinne cislo
    if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", number):
        number = number.replace(",", "")
    else:
        number = number.replace(",", ".")
    try:
        amount = float(number)
    except ValueError:
        return None
    if m.group(3):
        amount *= MULTIPLIERS[m.group(3).lower()]
    if amount <= 0:
        return None
    currency = CURRENCIES.get((m.group(1) or "").lower(), "")
    return currency, int(round(amount))


def format_money(parsed):
    """('$', 11000000) -> '$11,000,000'."""
    if not parsed:
        return None
    currency, amount = parsed
    return f"{currency}{amount:,}"
