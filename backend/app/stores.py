"""Searching Indian stores for a product: fetch each store's own search page, then read the result cards.

Plain HTTP first (about a second per store). Stores that render results with JavaScript, or that block plain HTTP,
are fetched with headless Chromium (Playwright). Croma is left out: it blocks headless Chromium too."""

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import quote_plus, urlsplit

import httpx
from selectolax.lexbor import LexborHTMLParser
from app import runtime

USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/129.0 Safari/537.36")
MAX_RESULTS = 10
PRICE = re.compile(r"₹\s*([\d,]+(?:\.\d+)?)")
FLIPKART_RATING = re.compile(r"(\d(?:\.\d)?)\s+([\d,]+)\s+Ratings")  # "4.3 1,202 Ratings"


def rupees(text: str | None) -> float | None:
    match = PRICE.search(text or "")
    return float(match.group(1).replace(",", "")) if match else None


def count(text: str | None) -> int | None:
    digits = re.sub(r"\D", "", text or "")
    return int(digits) if digits else None


# Each parser turns a search page into [{name, price_inr, url}], plus rating (out of 5) and rating_count where the
# store shows them.
# ponytail: selectors are tied to each site's current markup and break on a redesign.
# tests/fixtures has a saved page per store; refresh it and the parser together.

def parse_amazon(html: str) -> list[dict]:
    offers = []
    for card in LexborHTMLParser(html).css('div[data-component-type="s-search-result"]'):
        name = " ".join(h2.text(strip=True) for h2 in card.css("h2"))  # brand and title are separate headings
        price = card.css_first("span.a-price span.a-offscreen")
        asin = card.attributes.get("data-asin")
        stars = card.css_first("span.a-icon-alt")  # "4.1 out of 5 stars"
        ratings = card.css_first("a[href*='customerReviews']")  # aria-label "1,234 ratings"
        if name and price and asin:
            offers.append({"name": name, "price_inr": rupees(price.text()), "url": f"https://www.amazon.in/dp/{asin}",
                           "rating": float(stars.text().split()[0]) if stars else None,
                           "rating_count": count(ratings.attributes.get("aria-label")) if ratings else None})
    return offers


def parse_flipkart(html: str) -> list[dict]:
    # Class names are obfuscated, so go by product links (/p/itm...): the name comes from the page's schema.org
    # ItemList, and the price is the first ₹ amount in a link to that product (the selling price comes first).
    tree = LexborHTMLParser(html)
    names = {}
    for script in tree.css('script[type="application/ld+json"]'):
        data = json.loads(script.text())
        for item in data if isinstance(data, list) else [data]:
            if item.get("@type") == "ItemList":
                names |= {urlsplit(e["url"]).path: e["name"] for e in item.get("itemListElement", []) if "url" in e}
    products: dict[str, dict] = {}
    for link in tree.css("a[href*='/p/itm']"):
        path = link.attributes["href"].split("?")[0]
        product = products.setdefault(path, {"url": f"https://www.flipkart.com{path}"})
        if name := names.get(path) or link.attributes.get("title"):
            product.setdefault("name", name)
        if (price := rupees(link.text())) is not None:
            product.setdefault("price_inr", price)
        if rating := FLIPKART_RATING.search(link.text(separator=" ")):
            product.setdefault("rating", float(rating[1]))
            product.setdefault("rating_count", count(rating[2]))
    return [p for p in products.values() if "name" in p and "price_inr" in p]


def parse_reliance(html: str) -> list[dict]:
    offers = []
    for card in LexborHTMLParser(html).css("div.product-card-details"):
        link = card.css_first("a.details-container")
        price = rupees(card.text())  # the selling price comes before the MRP
        if link and price:
            name = link.text(strip=True).split("₹")[0]
            offers.append({"name": name, "price_inr": price,
                           "url": "https://www.reliancedigital.in" + link.attributes["href"].split("?")[0]})
    return offers


def parse_vijaysales(html: str) -> list[dict]:
    offers = []
    for card in LexborHTMLParser(html).css("a.product-card__link"):
        name, price = card.css_first(".product-name"), card.css_first(".discountedPrice")
        if name and price:
            offers.append({"name": name.text(strip=True), "url": card.attributes["href"],
                           "price_inr": float(price.attributes["data-price"].replace(",", ""))})
    return offers


@dataclass(frozen=True)
class Store:
    search_url: str  # {q} is replaced by the product
    parse: Callable[[str], list[dict]]
    browser: bool = False  # results are rendered by JavaScript, so plain HTTP never sees them


STORES: dict[str, Store] = {
    "amazon": Store("https://www.amazon.in/s?k={q}", parse_amazon),
    "flipkart": Store("https://www.flipkart.com/search?q={q}", parse_flipkart),
    "reliancedigital": Store("https://www.reliancedigital.in/products?q={q}", parse_reliance),
    "vijaysales": Store("https://www.vijaysales.com/search-listing?q={q}", parse_vijaysales, browser=True),
}


def short_name(name: str) -> str:
    """The product without the spec list stores append to it: "ASUS TUF A15 (2026),Smartchoice,..." -> "ASUS TUF A15"."""
    return " ".join(re.split(r"[,(|]| - | with ", name)[0].split()[:8])


MAX_PAGE_BYTES = 5_000_000  # store search pages run to a few MB; anything bigger isn't a page worth reading
FETCH_SECONDS = 30  # the whole download; httpx's timeout only bounds each wait, so a slow drip could run forever


def fetch_http(url: str, allowed: Callable[[str], bool] | None = None) -> str:
    """`allowed` is checked for every request, redirects included. URLs come from search results, so a body that
    isn't text, is over MAX_PAGE_BYTES or takes over FETCH_SECONDS is refused (ValueError) rather than read."""
    def check(request: httpx.Request) -> None:
        if allowed and not allowed(str(request.url)):
            raise ValueError(f"refused to fetch {request.url}")

    started = time.monotonic()
    with httpx.Client(headers={"User-Agent": USER_AGENT, "Accept-Language": "en-IN,en;q=0.9"},
                      follow_redirects=True, timeout=15, event_hooks={"request": [check]}) as client:
        with client.stream("GET", url) as response:
            response.raise_for_status()
            kind = response.headers.get("content-type", "text/html").lower()
            if not (kind.startswith("text/") or any(t in kind for t in ("html", "xml", "json"))):
                raise ValueError(f"not a text page ({kind}): {url}")
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > MAX_PAGE_BYTES:
                    raise ValueError(f"page over {MAX_PAGE_BYTES} bytes: {url}")
                if time.monotonic() - started > FETCH_SECONDS:
                    raise ValueError(f"page took over {FETCH_SECONDS}s: {url}")
            return bytes(body).decode(response.encoding or "utf-8", errors="replace")


def fetch_browser(url: str, allowed: Callable[[str], bool] | None = None) -> str:
    with runtime.browser_slot():
        return _fetch_browser(url, allowed=allowed)


def _fetch_browser(url: str, allowed: Callable[[str], bool] | None = None) -> str:
    """`allowed` is checked for every request the page makes; the others are blocked. Service workers are blocked
    too, since their requests skip the check. ponytail: WebSockets aren't checked; route_web_socket if that matters."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(user_agent=USER_AGENT, locale="en-IN", service_workers="block" if allowed else "allow")
            if allowed:
                page.route("**/*", lambda route: route.continue_() if allowed(route.request.url) else route.abort())
            response = page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            if response and response.status >= 400:
                raise RuntimeError(f"HTTP {response.status}")
            page.wait_for_timeout(4_000)  # let the store's JavaScript render the results
            return page.content()
        finally:
            browser.close()


def search_store(name: str, product: str) -> list[dict]:
    """The store's top results. Falls back to the browser when plain HTTP is blocked or finds nothing."""
    store = STORES[name]
    url = store.search_url.format(q=quote_plus(product))
    offers = []
    if not store.browser:
        try:
            offers = store.parse(fetch_http(url))
        except httpx.HTTPError:
            pass
    if not offers:
        offers = store.parse(fetch_browser(url))
    return [{"store": name, **offer} for offer in offers[:MAX_RESULTS]]
