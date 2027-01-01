"""Read the public Reel cards Instagram renders for signed-out visitors."""

import re
import unicodedata
from urllib.parse import quote, urljoin

from common import Problem, checked, url_parts

ORIGIN = "https://www.instagram.com"
HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com"}
TOPIC = "instagram-public-topic"
PROFILE = "instagram-public-profile"
LINKS = 'a[href*="/reel/"], a[href*="/reels/"]'
PROFILE_LINKS = LINKS + ', a[href*="/p/"]'
COUNT = re.compile(r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?[KMB]?", re.IGNORECASE)

# Read the public DOM only. The accessible view label also works on profile grids.
CARD_DATA = """links => links.slice(0, 24).map(a => {
    const label = a.querySelector('[aria-label="views" i], [aria-label="View Count Icon" i]');
    const owner = [...a.querySelectorAll('a[href]')]
        .find(el => /^\\/[A-Za-z0-9._]{1,30}\\/?$/.test(el.getAttribute('href')));
    return {
        href: a.href,
        caption: a.querySelector('img[alt]')?.alt || "",
        creator: owner?.pathname.replaceAll("/", "") || "",
        view_labels: label ? [label.parentElement.innerText,
                             label.parentElement.parentElement.innerText] : [],
        text: a.innerText.slice(0, 650),
    };
})"""


def page_targets(term, search_type):
    if search_type in ("profile", "username"):
        handle = checked(
            term.removeprefix("@"), r"[A-Za-z0-9._]{1,30}", "Invalid Instagram username."
        )
        if handle.strip(".") == "":
            raise Problem("Invalid Instagram username.")
        return PROFILE, [f"{ORIGIN}/{handle}/reels/"]
    term = unicodedata.normalize("NFKC", term.removeprefix("#")).casefold()
    slug = "-".join(re.findall(r"[^\W_]+", term))
    if not slug or len(slug) > 120:
        raise Problem("Use a shorter topic containing letters or numbers.")
    variants = (
        (term, slug)
        if search_type == "hashtag" and re.fullmatch(r"\w{1,120}", term)
        else (slug, slug.replace("-", ""))
    )
    return TOPIC, [f"{ORIGIN}/popular/{quote(s)}/" for s in dict.fromkeys(variants)]


def parse_cards(cards, source, page_url):
    items = []
    for card in cards:
        try:
            parts = url_parts(urljoin(ORIGIN, card["href"]))
        except Problem:
            continue
        pattern = "reels?|p" if source == PROFILE else "reels?"
        match = re.fullmatch(
            rf"/(?:[A-Za-z0-9._]{{1,30}}/)?(?:{pattern})/([A-Za-z0-9_-]{{5,32}})/?", parts.path
        )
        if parts.hostname not in HOSTS or not match:
            continue
        creator = card["creator"]
        if source == PROFILE:
            creator = url_parts(page_url).path.split("/")[1]
        view_label = next(
            (
                label.strip()
                for label in card["view_labels"]
                if label and COUNT.fullmatch(label.strip())
            ),
            None,
        )
        views = None
        if view_label:
            number = view_label.replace(",", "").upper()
            multiplier = {"K": 1000, "M": 1000000, "B": 1000000000}.get(number[-1])
            views = round(float(number[:-1] if multiplier else number) * (multiplier or 1))
        caption = card["caption"].strip()
        if caption.startswith("Photo by ") or caption.endswith("'s profile picture"):
            caption = ""
        if not caption and source == TOPIC and creator:
            lines = card["text"].splitlines()
            if lines and lines[0].strip() == creator:
                caption = "\n".join(
                    lines[2 if len(lines) > 1 and lines[1].strip() == view_label else 1 :]
                )
        items.append(
            {
                "url": f"{ORIGIN}/reel/{match[1]}/",
                "caption": caption[:2200] or None,
                "ownerUsername": creator or None,
                "videoViewCount": views,
                "public_views_display": view_label,
                "public_page": page_url,
            }
        )
    return items


def read_pages(requests):
    """Reuse one ephemeral browser, bounded to two public topic URLs per query."""
    from playwright.sync_api import Error as BrowserError
    from playwright.sync_api import TimeoutError as BrowserTimeout
    from playwright.sync_api import sync_playwright

    results, warnings = [], []
    seen_pages = {}
    rate_limited = False

    def route_request(route):
        request = route.request
        try:
            host = url_parts(request.url).hostname
        except Problem:
            route.abort()
            return
        allowed = host in HOSTS or host.endswith((".cdninstagram.com", ".fbcdn.net"))
        if (
            not allowed
            or request.resource_type in {"image", "media", "font"}
            or (request.is_navigation_request() and host not in HOSTS)
        ):
            route.abort()
        else:
            route.continue_()

    try:
        with sync_playwright() as playwright, playwright.chromium.launch(timeout=15000) as browser:
            context = browser.new_context(
                locale="en-US", accept_downloads=False, service_workers="block"
            )
            context.route("**/*", route_request)
            page = context.new_page()
            for term, search_type in requests:
                if rate_limited:
                    break
                try:
                    source, targets = page_targets(term, search_type)
                except Problem as exc:
                    warnings.append(str(exc))
                    continue
                for url in targets:
                    if url not in seen_pages:
                        seen_pages[url] = []
                        try:
                            response = page.goto(url, wait_until="commit", timeout=10000)
                            if response and response.status == 429:
                                rate_limited = True
                                warnings.append(
                                    "Instagram rate limited public discovery. Try again later."
                                )
                                break
                            if not response or response.status >= 400:
                                continue
                            landing = url_parts(page.url)
                            path = landing.path.rstrip("/")
                            if (
                                landing.hostname not in HOSTS
                                or (source == PROFILE and not path.endswith("/reels"))
                                or (source == TOPIC and not path.startswith("/popular/"))
                            ):
                                continue
                            links = page.locator(PROFILE_LINKS if source == PROFILE else LINKS)
                            links.first.wait_for(state="attached", timeout=6500)
                            cards = links.evaluate_all(CARD_DATA)
                            seen_pages[url] = parse_cards(cards, source, url)
                        except BrowserTimeout:
                            continue
                        except BrowserError:
                            warnings.append("Instagram interrupted a public page request.")
                            continue
                    rows = seen_pages[url]
                    if rows:
                        results.extend((term, source, row) for row in rows)
                        break
                else:
                    warnings.append(f"No visible public Reel cards for {term!r}.")
    except BrowserError as exc:
        if "Executable doesn't exist" in str(exc):
            raise Problem("Install the browser with uv run playwright install chromium.") from None
        raise Problem("Could not start the local Chromium browser for public discovery.") from None
    return results, warnings
