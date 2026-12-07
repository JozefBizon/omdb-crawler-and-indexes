import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from html.parser import HTMLParser


BASE = "https://www.omdb.org"


START_URLS = [
    "https://www.omdb.org/en/de/movie",
    "https://www.omdb.org/en/de/movie/top",
    "https://www.omdb.org/en/de/movie/bottom",
    "https://www.omdb.org/en/de/movie/trending",
]


QUEUE_FILE = "queue.txt"
VISITED_FILE = "visited.txt"
FAILED_FILE = "failed.txt"
SAVED_PAGES_FILE = "saved_pages.txt"
MOVIE_LINKS_FILE = "movie_links.txt"
PAGES_DIR = "pages"


CRAWL_DELAY_MIN = 2.0
CRAWL_DELAY_MAX = 8.0
EXTRA_DELAY_CHANCE = 0.05
EXTRA_DELAY_SECONDS = 5.0


CAPTCHA_BACKOFF_SECONDS = 15


REQUEST_TIMEOUT = 20
MAX_RETRIES = 2


BASE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/140.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,image/apng,*/*;q=0.8,"
        "application/signed-exchange;v=b3;q=0.7"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}


DISALLOWED_PATTERNS = [
    r"^/\*?rev=",
    r"^/.*/view_diff/.*",
    r"^/.*/edit_page.*",
    r"^/.*/destroy_page/.*",
    r"^/.*\?info=.*",
    r"^/.*\?size=.*",
    r"^/.*\?page=.*",
    r"^/.*\?edit=.*",
    r"^/.*/account/.*",
    r"^/.*/admin/.*",
    r"^/.*/statistic/.*",
    r"^/.*/edit_crew$",
    r"^/.*/edit_cast$",
    r"^/.*/edit_categories$",
    r"^/.*/edit_facts$",
    r"^/.*/edit_aliases$",
    r"^/.*/edit_keywords$",
    r"^/.*/edit_references$",
    r"^/.*/edit_character$",
    r"^/.*/edit_children$",
    r"^/.*/edit_job$",
    r"^/.*/set_abstract$",
    r"^/.*/edit_movie_trailers.*",
    r"^/.*/activate_cast_sorting.*",
    r"^/.*/new_page$",
    r"^/movie/.*/new$",
    r"^/vote/.*",
    r"^/.*/edit_external_links.*",
    r"^/search/all_autocomplete$",
]


# Used only to identify movie-detail pages for later extraction.
MOVIE_LINK_RE = re.compile(r"^https://www\.omdb\.org/en/de/movie/[^/?#]+$")


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


def load_txt_set(path):
    if not os.path.exists(path):
        return set()

    with open(path, "r", encoding="utf-8") as f:
        return {line.strip() for line in f if line.strip()}


def load_txt_deque(path):
    if not os.path.exists(path):
        return deque()

    with open(path, "r", encoding="utf-8") as f:
        return deque(line.strip() for line in f if line.strip())


def save_txt_deque(path, queue):
    tmp_path = path + ".tmp"

    with open(tmp_path, "w", encoding="utf-8") as f:
        for url in queue:
            f.write(url + "\n")

    for attempt in range(1, 6):
        try:
            os.replace(tmp_path, path)
            return
        except PermissionError as error:
            if attempt == 5:
                fallback_path = f"{path}.{int(time.time())}.tmp"
                os.replace(tmp_path, fallback_path)

                raise RuntimeError(
                    f"Could not replace {path}; queue saved to {fallback_path}"
                ) from error

            time.sleep(0.2 * attempt)


def append_txt(path, text):
    with open(path, "a", encoding="utf-8") as f:
        f.write(text + "\n")


def append_failed(url, reason):
    append_txt(FAILED_FILE, f"{url}\t{reason}")


def url_to_filename(url):
    parsed = urllib.parse.urlsplit(url)
    safe_path = parsed.path.strip("/").replace("/", "_")
    safe_path = re.sub(r"[^A-Za-z0-9._-]", "_", safe_path)

    if not safe_path:
        safe_path = "root"

    return safe_path + ".html"


def save_page_html(url, html):
    os.makedirs(PAGES_DIR, exist_ok=True)

    filename = url_to_filename(url)
    path = os.path.join(PAGES_DIR, filename)
    tmp_path = path + ".tmp"

    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(html)

    for attempt in range(1, 6):
        try:
            os.replace(tmp_path, path)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.2 * attempt)


# ---------------------------------------------------------------------------
# URL handling
# ---------------------------------------------------------------------------


ALLOWED_PREFIX = "https://www.omdb.org/en/de/"


def normalize_url(url):
    url = urllib.parse.urljoin(BASE, url.strip())
    parsed = urllib.parse.urlsplit(url)

    if parsed.scheme not in ("http", "https"):
        return None

    if parsed.netloc.lower() not in ("www.omdb.org", "omdb.org"):
        return None

    path = parsed.path or "/"
    normalized = urllib.parse.urlunsplit(("https", "www.omdb.org", path, "", ""))

    if not normalized.startswith(ALLOWED_PREFIX):
        return None

    return normalized


def is_disallowed(path):
    return any(re.match(pattern, path) for pattern in DISALLOWED_PATTERNS)


def is_captcha(html):
    lowered = html.lower()

    return (
        "<h2>captcha</h2>" in lowered
        or 'id="captcha_intro"' in lowered
        or 'id="captcha_question"' in lowered
        or "please answer the question" in lowered
    )


# ---------------------------------------------------------------------------
# HTML parsing
# ---------------------------------------------------------------------------


class LinkExtractor(HTMLParser):
    def __init__(self, base_url):
        super().__init__()
        self.base_url = base_url
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return

        for name, value in attrs:
            if name == "href" and value:
                self.links.append(urllib.parse.urljoin(self.base_url, value))


def extract_links(html, base_url):
    parser = LinkExtractor(base_url)

    try:
        parser.feed(html)
    except Exception:
        pass

    return parser.links


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


def wait_between_requests():
    delay = random.uniform(CRAWL_DELAY_MIN, CRAWL_DELAY_MAX)

    if random.random() < EXTRA_DELAY_CHANCE:
        delay += EXTRA_DELAY_SECONDS
        print(f"[WAIT] Sleeping for {delay:.2f} seconds (extra delay).")
    else:
        print(f"[WAIT] Sleeping for {delay:.2f} seconds.")

    time.sleep(delay)


def build_headers(referer=None):
    headers = BASE_HEADERS.copy()

    if referer:
        headers["Referer"] = referer
        headers["Sec-Fetch-Site"] = "same-origin"
        headers["Sec-Fetch-User"] = "?1"
    else:
        headers["Sec-Fetch-Site"] = "none"

    return headers


def fetch(url, referer=None):
    headers = build_headers(referer)
    request = urllib.request.Request(url, headers=headers)

    last_error = None

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            with urllib.request.urlopen(
                request,
                timeout=REQUEST_TIMEOUT,
            ) as response:
                status = response.getcode()
                raw_html = response.read()
                encoding = response.headers.get_content_charset() or "utf-8"

                return (
                    status,
                    raw_html.decode(encoding, errors="replace"),
                )

        except urllib.error.HTTPError as error:
            reason = f"HTTP {error.code}"

            if error.code in (429, 500, 502, 503, 504):
                last_error = reason
                print(f"[RETRY] {url} -> {reason}; retrying.")
                time.sleep(CRAWL_DELAY_MIN * attempt * 2 + random.uniform(0, 10))
                continue

            print(f"[FAILED] {url} -> {reason}")
            return error.code, reason

        except urllib.error.URLError as error:
            last_error = f"URLError: {error.reason}"
            print(f"[RETRY] {url} -> {last_error}; retrying.")
            time.sleep(CRAWL_DELAY_MIN * attempt)

        except TimeoutError:
            last_error = "Timeout"
            print(f"[RETRY] {url} -> {last_error}; retrying.")
            time.sleep(CRAWL_DELAY_MIN * attempt)

        except Exception as error:
            last_error = f"Unexpected error: {type(error).__name__}: {error}"
            print(f"[RETRY] {url} -> {last_error}; retrying.")
            time.sleep(CRAWL_DELAY_MIN * attempt)

    return None, last_error or "Unknown error"


# ---------------------------------------------------------------------------
# Crawling
# ---------------------------------------------------------------------------


def process_url(url, saved_pages, saved_movie_links, referer=None):
    parsed_url = urllib.parse.urlsplit(url)
    path = parsed_url.path

    if is_disallowed(path):
        print(f"[SKIPPED] {url} -> disallowed_by_rules")
        append_failed(url, "disallowed_by_rules")
        return []

    status, body_or_error = fetch(url, referer=referer)

    if status is None:
        print(f"[FAILED] {url} -> {body_or_error}")
        append_failed(url, body_or_error)
        return []

    if status != 200:
        print(f"[FAILED] {url} -> {body_or_error}")
        append_failed(url, body_or_error)
        return []

    html = body_or_error

    if is_captcha(html):
        print(f"[CAPTCHA] CAPTCHA detected for: {url}")
        print(
            f"[WAIT] Sleeping for {CAPTCHA_BACKOFF_SECONDS} seconds because of CAPTCHA."
        )
        append_failed(url, "captcha")
        time.sleep(CAPTCHA_BACKOFF_SECONDS)
        return []

    # Save every successfully fetched page.
    if url not in saved_pages:
        save_page_html(url, html)
        append_txt(SAVED_PAGES_FILE, url)
        saved_pages.add(url)

    # Record the current URL if it is itself a movie-detail page.
    if MOVIE_LINK_RE.match(url) and url not in saved_movie_links:
        append_txt(MOVIE_LINKS_FILE, url)
        saved_movie_links.add(url)

    extracted_links = extract_links(html, url)
    valid_links = []

    movie_links_on_page = []
    new_movie_links_on_page = []

    for link in extracted_links:
        normalized = normalize_url(link)

        if normalized is None:
            continue

        link_path = urllib.parse.urlsplit(normalized).path

        if is_disallowed(link_path):
            continue

        valid_links.append(normalized)

        if MOVIE_LINK_RE.match(normalized):
            movie_links_on_page.append(normalized)

            if normalized not in saved_movie_links:
                new_movie_links_on_page.append(normalized)

    print(
        f"[MOVIE LINKS] {url} -> "
        f"total={len(movie_links_on_page)}, "
        f"new={len(new_movie_links_on_page)}"
    )

    # Persist newly discovered movie-detail links immediately.
    for movie_url in new_movie_links_on_page:
        append_txt(MOVIE_LINKS_FILE, movie_url)
        saved_movie_links.add(movie_url)

    return valid_links


def is_priority_url(url):
    parsed = urllib.parse.urlsplit(url)
    path = parsed.path.rstrip("/")

    return parsed.netloc.lower() == "www.omdb.org" and (
        path == "/en/de/movie" or path.startswith("/en/de/movie/")
    )


def pop_next_priority_url(queue):
    for index, url in enumerate(queue):
        if is_priority_url(url):
            del queue[index]
            return url

    return None


def add_start_urls_if_queue_empty(queue, queue_set, visited):
    """
    If the queue is empty, add all start URLs that have not
    been visited yet.

    Returns True if at least one new URL was added.
    """
    if queue:
        return False

    print("[INFO] Queue is empty. Trying start URLs again.")

    added_any = False

    for start_url in START_URLS:
        normalized_start_url = normalize_url(start_url)

        if normalized_start_url is None:
            continue

        if (
            normalized_start_url not in visited
            and normalized_start_url not in queue_set
        ):
            queue.append(normalized_start_url)
            queue_set.add(normalized_start_url)
            append_txt(QUEUE_FILE, normalized_start_url)
            added_any = True

    if added_any:
        print(f"[INFO] Added {len(queue)} start URL(s) back to the queue.")
    else:
        print("[INFO] Queue is still empty after checking start URLs. Stopping.")

    return added_any


def main():
    os.makedirs(PAGES_DIR, exist_ok=True)

    queue = load_txt_deque(QUEUE_FILE)
    visited = load_txt_set(VISITED_FILE)
    saved_pages = load_txt_set(SAVED_PAGES_FILE)
    saved_movie_links = load_txt_set(MOVIE_LINKS_FILE)

    if not queue:
        add_start_urls_if_queue_empty(queue, set(), visited)

    # Remove already visited URLs from the queue.
    queue = deque(url for url in queue if url not in visited)
    queue_set = set(queue)

    print(f"Starting/resuming crawler. Queue size: {len(queue)}")
    print(f"Already saved pages: {len(saved_pages)}")
    print(f"Already saved movie links: {len(saved_movie_links)}")

    try:
        previous_url = None

        while True:
            # If the queue is empty, try to refill it
            # from START_URLS.
            if not queue:
                should_continue = add_start_urls_if_queue_empty(
                    queue,
                    queue_set,
                    visited,
                )

                if not should_continue:
                    break

            url = pop_next_priority_url(queue)

            if url is None:
                # All priority movie URLs have been processed.
                # Continue with remaining non-priority URLs.
                url = queue.popleft()

            queue_set.discard(url)

            if url in visited:
                continue

            print(f"[CRAWL] {url}")

            referer = previous_url

            found_links = process_url(
                url,
                saved_pages,
                saved_movie_links,
                referer=referer,
            )

            visited.add(url)
            append_txt(VISITED_FILE, url)

            for link in found_links:
                if link not in visited and link not in queue_set:
                    queue.append(link)
                    queue_set.add(link)
                    append_txt(QUEUE_FILE, link)

            save_txt_deque(QUEUE_FILE, queue)

            previous_url = url
            wait_between_requests()

    except KeyboardInterrupt:
        print("\nStopped by user. Progress saved.")

    finally:
        save_txt_deque(QUEUE_FILE, queue)

        print(f"Queue size: {len(queue)}")
        print(f"Visited pages: {len(visited)}")
        print(f"Saved pages: {len(saved_pages)}")
        print(f"Saved movie links: {len(saved_movie_links)}")


if __name__ == "__main__":
    main()
