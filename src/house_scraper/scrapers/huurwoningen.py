"""Huurwoningen.nl scraper implementation."""

import asyncio
import logging
import re
from typing import Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from house_scraper.models import HousingListing
from house_scraper.scrapers.base import BaseScraper

logger = logging.getLogger(__name__)


# Huurwoningen needs browser-like headers (Cloudflare protected)
_HUURWONINGEN_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;"
        "q=0.9,image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "nl-NL,nl;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept-Encoding": "gzip, deflate, br",
    "Sec-Ch-Ua": '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"Windows"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
    "Cache-Control": "max-age=0",
    "Connection": "keep-alive",
}

# URL path patterns to try in order (site restructures occasionally)
_CITY_PATH_PATTERNS = [
    "/in/{city}/huurhuizen/",
    "/in/{city}/",
    "/huur/{city}/",
    "/huurwoningen/{city}/",
]


class HuurwoningenScraper(BaseScraper):
    """Scraper for Huurwoningen.nl housing listings."""

    name = "huurwoningen"
    base_url = "https://www.huurwoningen.nl"

    def get_search_url(
        self,
        city: str = "",
        min_price: Optional[int] = None,
        max_price: Optional[int] = None,
        min_area: Optional[int] = None,
        **kwargs,
    ) -> str:
        """Return the primary search URL (first pattern). fetch_listings tries fallbacks."""
        city_slug = city.strip().lower().replace(" ", "-") if city else ""
        path = _CITY_PATH_PATTERNS[0].format(city=city_slug) if city_slug else "/huurhuizen/"

        params: list[str] = []
        if min_price:
            params.append(f"price_min={min_price}")
        if max_price:
            params.append(f"price_max={max_price}")
        if min_area:
            params.append(f"size_min={min_area}")

        url = self.base_url + path
        if params:
            url += "?" + "&".join(params)
        return url

    async def fetch_listings(self, **kwargs) -> list[HousingListing]:
        """Fetch Huurwoningen listings with Playwright and URL fallbacks."""
        from playwright.async_api import async_playwright

        city: str = kwargs.get("city", "")
        city_slug = city.strip().lower().replace(" ", "-") if city else ""

        params: list[str] = []
        if kwargs.get("min_price"):
            params.append(f"price_min={kwargs['min_price']}")
        if kwargs.get("max_price"):
            params.append(f"price_max={kwargs['max_price']}")
        if kwargs.get("min_area"):
            params.append(f"size_min={kwargs['min_area']}")
        qs = ("?" + "&".join(params)) if params else ""

        candidate_paths = (
            [p.format(city=city_slug) for p in _CITY_PATH_PATTERNS]
            if city_slug
            else ["/huurhuizen/"]
        )

        for attempt in range(self.max_retries):
            try:
                async with async_playwright() as p:
                    browser = await p.chromium.launch(
                        headless=True,
                        args=["--disable-blink-features=AutomationControlled"]
                    )
                    context = await browser.new_context(
                        user_agent=_HUURWONINGEN_HEADERS["User-Agent"],
                        viewport={"width": 1920, "height": 1080},
                        locale="nl-NL",
                    )
                    page = await context.new_page()

                    # Warmup: establish session on homepage
                    logger.debug("%s Warming up session on homepage via Playwright", self.log_prefix)
                    await page.goto(self.base_url, wait_until="domcontentloaded", timeout=self.timeout * 1000)
                    await asyncio.sleep(1.5)

                    # Try each URL pattern until one works
                    for path in candidate_paths:
                        url = self.base_url + path + qs
                        logger.info("%s Trying URL: %s", self.log_prefix, url)
                        response = await page.goto(url, wait_until="domcontentloaded", timeout=self.timeout * 1000)
                        
                        if response and response.status == 200:
                            # Wait for JS to render
                            await page.wait_for_timeout(2000)
                            html = await page.content()
                            
                            logger.info(
                                "%s Got HTTP 200 via Playwright from %s (%d bytes)",
                                self.log_prefix, url, len(html),
                            )
                            soup = BeautifulSoup(html, "lxml")
                            listings = self.parse_listings(soup)
                            if listings:
                                await browser.close()
                                return listings
                        else:
                            status = response.status if response else "Unknown"
                            logger.debug("%s HTTP %s for %s", self.log_prefix, status, url)
                            
                    await browser.close()

            except Exception as exc:
                logger.error("%s Playwright error on attempt %d: %s", self.log_prefix, attempt + 1, exc)

            if attempt < self.max_retries - 1:
                await asyncio.sleep(self.retry_delay)

        logger.error("%s Failed to fetch listings after %d attempts", self.log_prefix, self.max_retries)
        return []

    # ------------------------------------------------------------------
    # parse_listings – required by BaseScraper
    # ------------------------------------------------------------------

    def parse_listings(self, soup: BeautifulSoup) -> list[HousingListing]:
        """Parse Huurwoningen.nl search results page."""
        listings: list[HousingListing] = []

        # Primary selectors for listing cards
        card_selectors = [
            "li.search-result",
            "div.search-result",
            "[class*='search-result-item']",
            "article.listing",
            "[class*='PropertyCard']",
            "[class*='property-card']",
            "section.properties__list-item",
        ]

        elements: list = []
        for selector in card_selectors:
            elements = soup.select(selector)
            if elements:
                logger.debug(
                    "%s Found %d elements with selector '%s'",
                    self.log_prefix,
                    len(elements),
                    selector,
                )
                break

        if not elements:
            # Log page title to help diagnose blocks/redirects
            title_tag = soup.select_one("title")
            logger.warning(
                "%s No listing elements found. Page title: %s",
                self.log_prefix,
                title_tag.get_text(strip=True) if title_tag else "(no title)",
            )
            page_text = soup.get_text()[:300].lower()
            if "captcha" in page_text or "robot" in page_text:
                logger.warning("%s Possible bot detection/CAPTCHA page", self.log_prefix)

        for element in elements:
            try:
                listing = self._parse_element(element)
                if listing:
                    listings.append(listing)
            except Exception as exc:
                logger.debug("%s Skipping element: %s", self.log_prefix, exc)

        return listings

    # ------------------------------------------------------------------
    # Element parser
    # ------------------------------------------------------------------

    def _parse_element(self, element) -> Optional[HousingListing]:
        """Parse a single search-result card."""
        # --- URL ---
        link = (
            element.select_one("a.search-result__content-link")
            or element.select_one("a[href*='/huur/']")
            or element.select_one("a[href*='/aanbod/']")
            or element.select_one("a[href]")
        )
        if not link:
            return None

        url = link.get("href", "")
        if url and not url.startswith("http"):
            url = urljoin(self.base_url, url)
        if not url or url == self.base_url:
            return None

        listing_id = self.generate_id(url)

        # --- Title ---
        title_elem = (
            element.select_one("h2.search-result__header-title")
            or element.select_one("h2.listing-detail-summary__title")
            or element.select_one("h3")
            or element.select_one("h2")
            or element.select_one("[class*='title']")
        )
        title = title_elem.get_text(strip=True) if title_elem else self._title_from_url(url)

        # --- Location ---
        location_elem = (
            element.select_one(".search-result__sub-header")
            or element.select_one("[class*='location']")
            or element.select_one("[class*='address']")
            or element.select_one("[class*='city']")
        )
        location = location_elem.get_text(strip=True) if location_elem else self._location_from_url(url)

        # --- Price ---
        price_elem = (
            element.select_one(".search-result__price")
            or element.select_one("[class*='price']")
            or element.select_one("[class*='rent']")
        )
        price = self._clean_price(price_elem.get_text(strip=True) if price_elem else "")

        # --- Area ---
        area = self._find_by_pattern(element, r"(\d+)\s*m[²2]", suffix=" m²")

        # --- Bedrooms ---
        bedrooms = self._extract_bedrooms(element)

        # --- Furnished ---
        furnished = self._extract_furnished(element)

        # --- Rental period ---
        rental_period = self._extract_rental_period(element)

        # --- Property type ---
        property_type = self._extract_property_type(element, url)

        # --- Image ---
        image_url = self._extract_image(element)

        return HousingListing(
            id=listing_id,
            title=title,
            url=url,
            source=self.name,
            location=location or "Netherlands",
            price=price or "Price on request",
            area=area,
            bedrooms=bedrooms,
            furnished=furnished,
            rental_period=rental_period,
            property_type=property_type,
            image_url=image_url,
        )

    # ------------------------------------------------------------------
    # Field extractors
    # ------------------------------------------------------------------

    def _clean_price(self, raw: str) -> Optional[str]:
        """Normalise a price string to '€X/m' format."""
        if not raw:
            return None
        match = re.search(r"€?\s*([\d][.\d,]*)", raw.replace("\u00a0", ""))
        if not match:
            return raw.strip() or None
        amount = match.group(1).replace(".", "").replace(",", "")
        suffix = ""
        lower = raw.lower()
        if "incl" in lower:
            suffix = " (incl.)"
        elif "excl" in lower:
            suffix = " (excl.)"
        return f"€{amount}/m{suffix}"

    def _find_by_pattern(self, element, pattern: str, suffix: str = "") -> Optional[str]:
        """Search all text in element for a regex pattern, return formatted value."""
        all_text = element.get_text(" ", strip=True)
        match = re.search(pattern, all_text, re.IGNORECASE)
        if match:
            return match.group(1) + suffix
        return None

    def _extract_bedrooms(self, element) -> Optional[int]:
        all_text = element.get_text(" ", strip=True)
        for pattern in [
            r"(\d+)\s*(?:bedroom|bedrooms|slaapkamer|slaapkamers)",
            r"(\d+)\s*(?:kamer|kamers|room|rooms)\b",
        ]:
            match = re.search(pattern, all_text, re.IGNORECASE)
            if match:
                try:
                    return int(match.group(1))
                except ValueError:
                    continue
        return None

    def _extract_furnished(self, element) -> Optional[str]:
        text = element.get_text().lower()
        if "gemeubileerd" in text or "furnished" in text:
            if "onge" in text or "un" in text:
                return "Unfurnished"
            return "Furnished"
        if "gestoffeerd" in text or "upholstered" in text:
            return "Upholstered"
        if "kaal" in text or "unfurnished" in text:
            return "Unfurnished"
        return None

    def _extract_rental_period(self, element) -> Optional[str]:
        text = element.get_text().lower()
        if "onbepaald" in text or "indefinite" in text:
            return "Indefinite"
        if "tijdelijk" in text or "temporary" in text:
            return "Temporary"
        min_match = re.search(r"min(?:imaal|imum|\.?)?\s*(\d+)\s*(?:maand|month)s?", text, re.IGNORECASE)
        if min_match:
            return f"Min. {min_match.group(1)} months"
        return None

    def _extract_property_type(self, element, url: str) -> Optional[str]:
        type_elem = element.select_one(
            "[class*='type'], [class*='category'], [class*='property-type']"
        )
        if type_elem:
            return type_elem.get_text(strip=True)
        url_lower = url.lower()
        for kw, label in [
            ("studio", "Studio"),
            ("appartement", "Apartment"),
            ("apartment", "Apartment"),
            ("kamer", "Room"),
            ("room", "Room"),
            ("woning", "House"),
            ("house", "House"),
        ]:
            if kw in url_lower:
                return label
        return None

    def _extract_image(self, element) -> Optional[str]:
        for selector in ["img.search-result__image", "picture img", "img"]:
            img = element.select_one(selector)
            if img:
                for attr in ["src", "data-src", "data-lazy-src"]:
                    val = img.get(attr)
                    if val and not val.startswith("data:"):
                        return val if val.startswith("http") else urljoin(self.base_url, val)
        return None

    def _title_from_url(self, url: str) -> str:
        """Derive a human-readable title from the URL slug."""
        match = re.search(r"/(?:huur|aanbod)/([^/?]+)", url)
        if match:
            return match.group(1).replace("-", " ").title()
        return "Rental in Netherlands"

    def _location_from_url(self, url: str) -> str:
        """Derive a city name from the URL."""
        match = re.search(r"/huur/([^/?]+)/", url)
        if match:
            return match.group(1).replace("-", " ").title()
        return ""
