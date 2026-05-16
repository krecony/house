"""HousingAnywhere.com scraper implementation."""

import asyncio
import json
import logging
import re
from typing import Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from house_scraper.models import HousingListing
from house_scraper.scrapers.base import BaseScraper

logger = logging.getLogger(__name__)

# City slug mappings for HousingAnywhere URL format
_CITY_SLUGS: dict[str, str] = {
    "delft": "Delft--Netherlands",
    "rotterdam": "Rotterdam--Netherlands",
    "amsterdam": "Amsterdam--Netherlands",
    "den-haag": "The-Hague--Netherlands",
    "the-hague": "The-Hague--Netherlands",
    "leiden": "Leiden--Netherlands",
    "eindhoven": "Eindhoven--Netherlands",
    "utrecht": "Utrecht--Netherlands",
    "groningen": "Groningen--Netherlands",
    "nijmegen": "Nijmegen--Netherlands",
    "maastricht": "Maastricht--Netherlands",
    "tilburg": "Tilburg--Netherlands",
}


class HousingAnywhereScraper(BaseScraper):
    """Scraper for HousingAnywhere.com housing listings.

    Parses the embedded Next.js ``__NEXT_DATA__`` JSON blob on the search
    results page.  Falls back to basic HTML parsing when the JSON is absent or
    its schema changes.
    """

    name = "housinganywhere"
    base_url = "https://housinganywhere.com"

    def get_search_url(
        self,
        city: str = "",
        min_price: Optional[int] = None,
        max_price: Optional[int] = None,
        **kwargs,
    ) -> str:
        city_lower = city.strip().lower()
        city_slug = _CITY_SLUGS.get(city_lower)
        if not city_slug:
            city_slug = city.replace("-", " ").title().replace(" ", "-") + "--Netherlands" if city else "Netherlands"

        url = f"{self.base_url}/s/{city_slug}"
        params: list[str] = []
        if min_price:
            params.append(f"priceMin={min_price}")
        if max_price:
            params.append(f"priceMax={max_price}")
        if params:
            url += "?" + "&".join(params)
        return url

    async def fetch_listings(self, **kwargs) -> list[HousingListing]:
        """Fetch HousingAnywhere listings using Playwright.
        
        Loads the page in a headless browser, waits for the content to render,
        then tries to extract data from __NEXT_DATA__ or the fully rendered HTML.
        """
        from playwright.async_api import async_playwright

        url = self.get_search_url(**kwargs)
        logger.info("%s Scraping %s (via Playwright)", self.log_prefix, url)

        for attempt in range(self.max_retries):
            try:
                async with async_playwright() as p:
                    browser = await p.chromium.launch(
                        headless=True,
                        args=["--disable-blink-features=AutomationControlled"]
                    )
                    context = await browser.new_context(
                        viewport={"width": 1920, "height": 1080},
                        locale="en-US",
                    )
                    page = await context.new_page()

                    logger.debug("%s Navigating to target %s", self.log_prefix, url)
                    response = await page.goto(url, wait_until="domcontentloaded", timeout=self.timeout * 1000)

                    if response and response.status in (403, 404):
                        logger.warning("%s Playwright got HTTP %s", self.log_prefix, response.status)
                    else:
                        # Wait for either __NEXT_DATA__ script or listing cards to appear
                        try:
                            # Wait up to 5s for the main content to load
                            await page.wait_for_selector(
                                "#__NEXT_DATA__, [data-testid='listing-card'], [class*='ListingCard']",
                                timeout=5000
                            )
                        except Exception:
                            logger.debug("%s Wait for selector timed out, proceeding anyway", self.log_prefix)
                        
                        # Wait a bit extra for dynamic content
                        await page.wait_for_timeout(2000)
                        html = await page.content()
                        logger.info("%s Fetched %d bytes via Playwright", self.log_prefix, len(html))
                        
                        soup = BeautifulSoup(html, "lxml")
                        
                        # Try __NEXT_DATA__ first
                        listings = self.parse_listings(soup)
                        
                        # Try HTML fallback if JSON failed
                        if not listings:
                            logger.debug("%s Falling back to HTML parsing", self.log_prefix)
                            listings = self._parse_html(soup)
                            
                        await browser.close()
                        if listings:
                            return listings
                            
                    await browser.close()

            except Exception as exc:
                logger.error("%s Playwright error on attempt %d: %s", self.log_prefix, attempt + 1, exc)

            if attempt < self.max_retries - 1:
                await asyncio.sleep(self.retry_delay)

        logger.error("%s Failed after %d attempts", self.log_prefix, self.max_retries)
        return []

    def _extract_build_id(self, soup: BeautifulSoup) -> Optional[str]:
        """Extract the Next.js buildId from the page."""
        # Primary: __NEXT_DATA__ contains buildId even when pageProps is empty
        script = soup.find("script", id="__NEXT_DATA__")
        if script and script.string:
            try:
                data = json.loads(script.string)
                build_id = data.get("buildId")
                if build_id:
                    return str(build_id)
            except (json.JSONDecodeError, TypeError):
                pass

        # Fallback: find it in script src paths like /_next/static/{buildId}/
        for tag in soup.find_all("script", src=True):
            src = tag.get("src", "")
            match = re.search(r"/_next/static/([A-Za-z0-9_-]{8,})/", src)
            if match and match.group(1) not in ("chunks", "css", "pages", "runtime"):
                return match.group(1)

        return None


    # ------------------------------------------------------------------
    # parse_listings – required by BaseScraper
    # ------------------------------------------------------------------

    def parse_listings(self, soup: BeautifulSoup) -> list[HousingListing]:
        """Parse HousingAnywhere search results page."""
        # Primary: extract listings from embedded Next.js JSON
        next_script = soup.find("script", id="__NEXT_DATA__")
        if next_script and next_script.string:
            try:
                data = json.loads(next_script.string)
                listings = self._parse_next_data(data)
                if listings:
                    logger.info(
                        "%s Parsed %s listings from __NEXT_DATA__",
                        self.log_prefix,
                        len(listings),
                    )
                    return listings
            except (json.JSONDecodeError, TypeError) as exc:
                logger.warning("%s Failed to parse __NEXT_DATA__: %s", self.log_prefix, exc)

        # Fallback: HTML card parsing
        return self._parse_html(soup)

    # ------------------------------------------------------------------
    # Next.js data parsing
    # ------------------------------------------------------------------

    def _parse_next_data(self, data: dict) -> list[HousingListing]:
        """Walk the Next.js page-props tree looking for listing arrays."""
        page_props: dict = data.get("props", {}).get("pageProps", {})

        # Try several common keys for listing collections
        candidates = [
            page_props.get("listings"),
            page_props.get("searchResults"),
            page_props.get("results"),
            page_props.get("items"),
            (page_props.get("initialState") or {}).get("listings"),
            (page_props.get("data") or {}).get("listings"),
        ]

        for candidate in candidates:
            if isinstance(candidate, list) and candidate:
                return [
                    listing
                    for item in candidate
                    if (listing := self._item_to_listing(item)) is not None
                ]
            if isinstance(candidate, dict):
                inner = candidate.get("listings") or candidate.get("items") or []
                if inner:
                    return [
                        listing
                        for item in inner
                        if (listing := self._item_to_listing(item)) is not None
                    ]

        return []

    def _item_to_listing(self, item: dict) -> Optional[HousingListing]:
        """Convert a single JSON listing object to a HousingListing."""
        try:
            listing_id = str(item.get("id") or item.get("listingId") or "")
            if not listing_id:
                return None

            # URL
            url = item.get("url") or item.get("listingUrl") or item.get("slug") or ""
            if url and not url.startswith("http"):
                url = urljoin(self.base_url, url)
            if not url:
                return None

            # Title
            title = item.get("title") or item.get("name") or ""

            # Location
            location_raw = item.get("address") or item.get("location") or item.get("city") or {}
            if isinstance(location_raw, dict):
                street = location_raw.get("street") or location_raw.get("streetName") or ""
                city = location_raw.get("city") or location_raw.get("name") or ""
                location = f"{street}, {city}".strip(", ") if street else city
            else:
                location = str(location_raw)

            # Price
            price_raw = item.get("price") or item.get("rent") or {}
            if isinstance(price_raw, dict):
                amount = price_raw.get("amount") or price_raw.get("value") or 0
                price = f"€{int(amount)}/m"
            elif isinstance(price_raw, (int, float)) and price_raw > 0:
                price = f"€{int(price_raw)}/m"
            else:
                price = "Price on request"

            # Area
            area_raw = item.get("size") or item.get("area") or item.get("squareMeters")
            area: Optional[str] = None
            if isinstance(area_raw, (int, float)) and area_raw > 0:
                area = f"{int(area_raw)} m²"
            elif isinstance(area_raw, str) and area_raw:
                area = area_raw

            # Property type
            type_raw = item.get("type") or item.get("propertyType") or item.get("category") or "Room"
            property_type = (
                type_raw.get("name") if isinstance(type_raw, dict) else str(type_raw)
            ).title()

            # Furnished
            furnished_raw = item.get("furnished") or item.get("interior") or ""
            if isinstance(furnished_raw, bool):
                furnished: Optional[str] = "Furnished" if furnished_raw else "Unfurnished"
            elif isinstance(furnished_raw, str) and furnished_raw:
                furnished = furnished_raw.title()
            else:
                furnished = None

            # Bedrooms
            bed_raw = item.get("bedrooms") or item.get("numberOfBedrooms") or item.get("rooms")
            bedrooms: Optional[int] = int(bed_raw) if isinstance(bed_raw, (int, float)) else None

            # Image
            images = item.get("images") or item.get("photos") or []
            image_url: Optional[str] = None
            if images and isinstance(images, list):
                first = images[0]
                if isinstance(first, dict):
                    image_url = first.get("url") or first.get("src") or first.get("thumb")
                elif isinstance(first, str):
                    image_url = first

            if not title:
                title = f"{property_type} in {location}" if location else "Room in Netherlands"

            return HousingListing(
                id=listing_id,
                title=title,
                url=url,
                source=self.name,
                location=location or "Netherlands",
                price=price,
                area=area,
                image_url=image_url,
                property_type=property_type,
                bedrooms=bedrooms,
                furnished=furnished,
            )
        except Exception as exc:
            logger.debug("%s Skipping item due to parse error: %s", self.log_prefix, exc)
            return None

    # ------------------------------------------------------------------
    # HTML fallback parsing
    # ------------------------------------------------------------------

    def _parse_html(self, soup: BeautifulSoup) -> list[HousingListing]:
        """Fallback HTML parser for HousingAnywhere listing cards."""
        card_selectors = [
            "[data-testid='listing-card']",
            "[class*='ListingCard']",
            "[class*='listing-card']",
            "article[class*='listing']",
            "[class*='SearchResult']",
        ]
        for selector in card_selectors:
            cards = soup.select(selector)
            if cards:
                listings = [lst for card in cards if (lst := self._parse_html_card(card))]
                if listings:
                    return listings
        return []

    def _parse_html_card(self, element) -> Optional[HousingListing]:
        """Parse a single HTML listing card."""
        link = element.select_one("a[href*='/r/']") or element.select_one("a[href]")
        if not link:
            return None

        url = link.get("href", "")
        if url and not url.startswith("http"):
            url = urljoin(self.base_url, url)
        if not url:
            return None

        listing_id = self.generate_id(url)

        title_elem = element.select_one("h2, h3, [class*='title'], [class*='Title']")
        title = title_elem.get_text(strip=True) if title_elem else ""

        loc_elem = element.select_one("[class*='location'], [class*='Location'], [class*='city']")
        location = loc_elem.get_text(strip=True) if loc_elem else ""

        price_elem = element.select_one("[class*='price'], [class*='Price'], [class*='rent']")
        price_text = price_elem.get_text(strip=True) if price_elem else ""
        price = price_text if "€" in price_text else "Price on request"

        img = element.select_one("img")
        image_url: Optional[str] = None
        if img:
            raw = img.get("src") or img.get("data-src")
            if raw and not raw.startswith("data:"):
                image_url = raw if raw.startswith("http") else urljoin(self.base_url, raw)

        return HousingListing(
            id=listing_id,
            title=title or "Room in Netherlands",
            url=url,
            source=self.name,
            location=location or "Netherlands",
            price=price,
            image_url=image_url,
        )
