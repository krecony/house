"""Pararius.com scraper implementation."""

import asyncio
import logging
import re
from typing import Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from house_scraper.models import HousingListing
from house_scraper.scrapers.base import BaseScraper

logger = logging.getLogger(__name__)

# Pararius-specific browser headers that pass their bot filter
_PARARIUS_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;"
        "q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,"
        "application/signed-exchange;v=b3;q=0.7"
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
    "DNT": "1",
    "Connection": "keep-alive",
}


class ParariusScraper(BaseScraper):
    """Scraper for Pararius.com housing listings."""

    name = "pararius"
    base_url = "https://www.pararius.com"
    
    # Rate limiting for detail page fetches
    detail_fetch_delay = 0.5  # seconds between detail page fetches

    async def fetch_listings(self, **kwargs) -> list[HousingListing]:
        """Fetch listings using a headless Playwright browser to bypass bot detection."""
        from playwright.async_api import async_playwright

        url = self.get_search_url(**kwargs)
        logger.info("%s Scraping %s (via Playwright)", self.log_prefix, url)

        for attempt in range(self.max_retries):
            try:
                async with async_playwright() as p:
                    # Launch a Chromium browser with stealthy arguments
                    browser = await p.chromium.launch(
                        headless=True,
                        args=["--disable-blink-features=AutomationControlled"]
                    )
                    # Create a context that mimics a real user
                    context = await browser.new_context(
                        user_agent=_PARARIUS_HEADERS["User-Agent"],
                        viewport={"width": 1920, "height": 1080},
                        locale="nl-NL",
                        color_scheme="dark",
                    )
                    page = await context.new_page()

                    # Step 1: session warmup
                    warmup_url = f"{self.base_url}/apartments/nederland"
                    logger.debug("%s Warming up session at %s", self.log_prefix, warmup_url)
                    await page.goto(warmup_url, wait_until="domcontentloaded", timeout=self.timeout * 1000)
                    await asyncio.sleep(1.5)

                    # Step 2: actual search page
                    logger.debug("%s Navigating to target %s", self.log_prefix, url)
                    response = await page.goto(url, wait_until="domcontentloaded", timeout=self.timeout * 1000)

                    if response and response.status in (403, 404):
                        logger.warning("%s Playwright got HTTP %s", self.log_prefix, response.status)
                    else:
                        # Wait a bit for dynamic content / anti-bot challenges to settle
                        await page.wait_for_timeout(2000)
                        html = await page.content()
                        logger.info("%s Fetched %d bytes via Playwright", self.log_prefix, len(html))
                        
                        soup = BeautifulSoup(html, "lxml")
                        listings = self.parse_listings(soup)
                        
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

    def _format_price(self, amount_text: str, context_text: str = "") -> str:
        """Format price as €X/m (incl.) or €X/m (excl.)."""
        amount_match = re.search(r"([\d][\d.,]*)", amount_text)
        if not amount_match:
            return amount_text.strip()

        amount = amount_match.group(1)
        context_lower = context_text.lower()
        status = "excl." if any(token in context_lower for token in ["excluding", "excl"]) else "incl."
        return f"€{amount}/m ({status})"

    def _extract_city_from_url(self, url: str) -> Optional[str]:
        """Extract city name from Pararius listing URL."""
        match = re.search(r"/[^/]+-for-rent/([^/]+)/", url)
        if not match:
            return None
        return match.group(1).replace("-", " ").title()

    def _extract_street_from_url(self, url: str) -> Optional[str]:
        """Extract street slug from Pararius listing URL."""
        match = re.search(r"/[^/]+-for-rent/[^/]+/[^/]+/([^/?]+)", url)
        if not match:
            return None
        return match.group(1).replace("-", " ").title()

    def _extract_city_from_location(self, location: Optional[str]) -> Optional[str]:
        """Extract clean city name from location text."""
        if not location:
            return None

        clean_location = re.sub(r"\([^)]*\)", "", location)
        clean_location = re.sub(r"\b\d{4}\s?[A-Za-z]{2}\b", "", clean_location)
        clean_location = re.sub(r"\s+", " ", clean_location).strip(" ,")
        if not clean_location:
            return None

        parts = [part.strip() for part in clean_location.split(",") if part.strip()]
        return parts[-1] if parts else clean_location

    def _build_kamernet_style_title(
        self,
        title: str,
        property_type: Optional[str],
        location: Optional[str],
        url: str,
    ) -> str:
        """Build title in style: {Type} on {Street}, {City}."""
        inferred_type = property_type
        if not inferred_type:
            title_match = re.match(r"^(Room|Studio|Apartment|Flat|House)\b", title, re.IGNORECASE)
            if title_match:
                inferred_type = title_match.group(1).title()
            else:
                url_match = re.search(r"/([^/]+)-for-rent/", url)
                if url_match:
                    inferred_type = url_match.group(1).replace("-", " ").title()

        listing_type = inferred_type or "Room"
        street = title.strip()

        street = re.sub(r"^(Room|Studio|Apartment|Flat|House)\s+", "", street, flags=re.IGNORECASE)

        street = re.sub(r"\([^)]*\)", "", street)
        street = re.sub(r"\b\d{4}\s?[A-Za-z]{2}\b", "", street)
        street = re.sub(r"\s+", " ", street).strip(" ,-:")

        if not street:
            street = self._extract_street_from_url(url) or "Unknown street"

        city = self._extract_city_from_location(location) or self._extract_city_from_url(url)
        if city:
            return f"{listing_type} on {street}, {city}"

        return f"{listing_type} on {street}"

    def get_search_url(
        self,
        city: str = "",
        min_price: Optional[int] = None,
        max_price: Optional[int] = None,
        min_area: Optional[int] = None,
        min_bedrooms: Optional[int] = None,
        page: int = 1,
        **kwargs,
    ) -> str:
        """
        Generate Pararius search URL.

        Args:
            city: City name (e.g., "amsterdam", "rotterdam")
            min_price: Minimum monthly rent
            max_price: Maximum monthly rent
            min_area: Minimum area in m²
            min_bedrooms: Minimum number of bedrooms
            page: Page number

        Returns:
            Complete search URL
        """
        # Base path for English rental listings
        if city:
            path = f"/apartments/{city.lower()}"
        else:
            path = "/apartments/nederland"

        # Add price range
        if min_price and max_price:
            path += f"/{min_price}-{max_price}"
        elif max_price:
            path += f"/0-{max_price}"
        elif min_price:
            path += f"/{min_price}-up"

        # Add area filter
        if min_area:
            path += f"/{min_area}m2"

        # Add bedroom filter
        if min_bedrooms:
            path += f"/{min_bedrooms}-bedrooms"

        # Add page number
        if page > 1:
            path += f"/page-{page}"

        return f"{self.base_url}{path}"

    def parse_listings(self, soup: BeautifulSoup) -> list[HousingListing]:
        """Parse Pararius search results page."""
        listings = []

        # Find all listing items - use only section to avoid duplicates
        # (sections are inside li elements, so selecting both would duplicate)
        listing_elements = soup.select("section.listing-search-item")

        if not listing_elements:
            # Try alternative selectors
            listing_elements = soup.select("[class*='listing-search-item']")

        logger.info(f"{self.log_prefix} Found {len(listing_elements)} listing elements on page")
        
        # Debug: log page info if no listings found
        if not listing_elements:
            title = soup.select_one("title")
            title_text = title.get_text(strip=True) if title else "No title"
            logger.warning(f"{self.log_prefix} Page title: {title_text}")
            # Check for common blocking indicators
            body_text = soup.get_text()[:500]
            if "captcha" in body_text.lower() or "robot" in body_text.lower():
                logger.warning(f"{self.log_prefix} Possible bot detection/captcha page")

        for element in listing_elements:
            try:
                listing = self._parse_listing_element(element)
                if listing:
                    listings.append(listing)
            except Exception as e:
                logger.warning(f"Error parsing listing element: {e}")
                continue

        return listings

    def _parse_listing_element(self, element) -> Optional[HousingListing]:
        """Parse a single listing element."""
        # Extract URL and title - try title link first, then depiction link
        title_link = element.select_one("a.listing-search-item__link--title")
        
        if not title_link:
            # Fall back to depiction link which has aria-label as title
            title_link = element.select_one("a.listing-search-item__link--depiction")

        if not title_link:
            # Final fallback - any link to a rental listing
            title_link = element.select_one(
                "a[href*='-for-rent/'], "
                "a[href*='/apartment'], "
                "a[href*='/studio'], "
                "a[href*='/room']"
            )

        if not title_link:
            return None

        url = title_link.get("href", "")
        if url and not url.startswith("http"):
            url = urljoin(self.base_url, url)

        # Get title from text content or aria-label
        title = title_link.get_text(strip=True)
        if not title:
            title = title_link.get("aria-label", "")
        
        if not url:
            return None
        
        # Generate title from URL if still empty
        if not title:
            title = self._title_from_url(url)

        # Generate unique ID from URL
        listing_id = self.generate_id(url)

        # Extract location
        location = self._extract_location(element)

        # Extract property type
        property_type = self._extract_property_type(element)

        # Build consistent title format
        title = self._build_kamernet_style_title(
            title=title,
            property_type=property_type,
            location=location,
            url=url,
        )

        # Extract price
        price = self._extract_price(element)

        # Extract area
        area = self._extract_area(element)

        # Extract image
        image_url = self._extract_image(element)

        # Extract bedrooms
        bedrooms = self._extract_bedrooms(element)

        # Extract rental period
        rental_period = self._compose_rental_period(
            available_from=self._extract_available_from(element),
            rental_period=self._extract_rental_period(element),
        )

        # Extract furnished status
        furnished = self._extract_furnished(element)

        return HousingListing(
            id=listing_id,
            title=title,
            url=url,
            source=self.name,
            location=location or "Netherlands",
            price=price or "Price on request",
            area=area,
            image_url=image_url,
            property_type=property_type,
            bedrooms=bedrooms,
            rental_period=rental_period,
            furnished=furnished,
        )

    def _compose_rental_period(
        self,
        available_from: Optional[str],
        rental_period: Optional[str],
    ) -> Optional[str]:
        """Merge start date and rental period into a single rental_period value."""
        start = available_from.strip() if available_from else None
        period = rental_period.strip() if rental_period else None

        if start and period:
            if "-" in period:
                return period
            if period.lower() == "indefinite":
                return f"{start} - indefinite"
            return f"{start} - {period}"

        if period:
            return period

        if start:
            return start

        return None

    def _title_from_url(self, url: str) -> str:
        """Generate a readable title from URL slug."""
        # URLs like /apartment-for-rent/amsterdam/abc123/streetname
        match = re.search(r"/([^/]+)-for-rent/([^/]+)/[^/]+/([^/?]+)", url)
        if match:
            property_type = match.group(1).title()
            city = match.group(2).title()
            street = match.group(3).replace("-", " ").title()
            return f"{property_type} {street}"
        return "Rental in Netherlands"

    def _extract_location(self, element) -> Optional[str]:
        """Extract location from listing element."""
        selectors = [
            "div.listing-search-item__sub-title",
            "[class*='listing-search-item__sub-title']",
            ".listing-search-item__location",
            "[class*='location']",
        ]

        for selector in selectors:
            location_elem = element.select_one(selector)
            if location_elem:
                return location_elem.get_text(strip=True)

        return None

    def _extract_price(self, element) -> Optional[str]:
        """Extract price from listing element."""
        selectors = [
            "span.listing-search-item__price-main",
            "div.listing-search-item__price",
            "[class*='listing-search-item__price']",
            ".price",
            "[class*='price']",
        ]

        for selector in selectors:
            price_elem = element.select_one(selector)
            if price_elem:
                price_text = price_elem.get_text(strip=True)
                # Clean up price text
                price_text = re.sub(r"\s+", " ", price_text)
                if "€" in price_text:
                    context_text = element.get_text(" ", strip=True)
                    return self._format_price(price_text, context_text)

        all_text = element.get_text(" ", strip=True)
        price_match = re.search(r"€\s*([\d][\d.,]*)", all_text)
        if price_match:
            return self._format_price(price_match.group(1), all_text)

        return None

    def _extract_area(self, element) -> Optional[str]:
        """Extract area from listing element."""
        selectors = [
            "li.illustrated-features__item--surface-area",
            "[class*='surface-area']",
            "[class*='illustrated-features__item']",
        ]

        for selector in selectors:
            area_elems = element.select(selector)
            for area_elem in area_elems:
                text = area_elem.get_text(strip=True)
                if "m²" in text or "m2" in text.lower():
                    return text

        # Try to find area in any element with m²
        all_text = element.get_text()
        area_match = re.search(r"(\d+)\s*m[²2]", all_text)
        if area_match:
            return f"{area_match.group(1)} m²"

        return None

    def _extract_image(self, element) -> Optional[str]:
        """Extract image URL from listing element."""
        img_elem = element.select_one(
            "img.listing-search-item__image, "
            "img[class*='listing-search-item__image'], "
            "picture img, "
            "img[src*='pararius'], "
            "img"
        )

        if img_elem:
            # Try different image attributes
            for attr in ["src", "data-src", "data-lazy-src"]:
                img_url = img_elem.get(attr)
                if img_url and not img_url.startswith("data:"):
                    if not img_url.startswith("http"):
                        img_url = urljoin(self.base_url, img_url)
                    return img_url

        return None

    def _extract_property_type(self, element) -> Optional[str]:
        """Extract property type from listing element."""
        type_elem = element.select_one(
            ".listing-search-item__property-type, "
            "[class*='property-type']"
        )

        if type_elem:
            return type_elem.get_text(strip=True)

        return None

    def _extract_bedrooms(self, element) -> Optional[int]:
        """Extract number of bedrooms from listing element."""
        selectors = [
            "li.illustrated-features__item--number-of-rooms",
            "[class*='number-of-rooms']",
            "[class*='bedrooms']",
        ]

        for selector in selectors:
            room_elem = element.select_one(selector)
            if room_elem:
                text = room_elem.get_text(strip=True)
                match = re.search(r"(\d+)", text)
                if match:
                    return int(match.group(1))

        return None

    def _extract_rental_period(self, element) -> Optional[str]:
        """Extract rental period from listing element."""
        # Look for rental period in features list
        selectors = [
            "li.illustrated-features__item--rental-agreement",
            "li.illustrated-features__item--contract",
            "[class*='rental-agreement']",
            "[class*='contract']",
        ]
        
        for selector in selectors:
            elem = element.select_one(selector)
            if elem:
                text = elem.get_text(strip=True)
                if text:
                    return text
        
        all_text = element.get_text().lower()
        
        # Look for indefinite/permanent
        if "indefinite" in all_text or "permanent" in all_text:
            return "Indefinite"
        
        # Look for temporary indicators
        if "temporary" in all_text:
            return "Temporary"
        
        # Look for minimum period
        min_match = re.search(r"(?:min(?:imum)?\.?)\s*(\d+)\s*(?:month|months)", all_text)
        if min_match:
            return f"Min. {min_match.group(1)} months"
        
        return None

    def _extract_furnished(self, element) -> Optional[str]:
        """Extract furnished status from listing element."""
        selectors = [
            "li.illustrated-features__item--interior",
            "[class*='interior']",
            "[class*='furnished']",
        ]
        
        for selector in selectors:
            elem = element.select_one(selector)
            if elem:
                text = elem.get_text(strip=True).lower()
                if "unfurnished" in text or "kaal" in text:
                    return "Unfurnished"
                elif "furnished" in text or "gemeubileerd" in text:
                    return "Furnished"
                elif "upholstered" in text or "gestoffeerd" in text:
                    return "Upholstered"
        
        return None

    def _extract_available_from(self, element) -> Optional[str]:
        """Extract availability date from listing element."""
        selectors = [
            "li.illustrated-features__item--available",
            "li.illustrated-features__item--availability",
            "[class*='illustrated-features__item--available']",
            "[class*='available']",
            "[class*='availability']",
        ]
        
        for selector in selectors:
            elem = element.select_one(selector)
            if elem:
                text = elem.get_text(strip=True)
                if text:
                    return text
        
        # Check all illustrated features for availability info
        features = element.select("li.illustrated-features__item")
        for feature in features:
            text = feature.get_text(strip=True).lower()
            # Skip already-processed features
            if any(x in text for x in ["m²", "room", "furnished", "upholstered", "unfurnished"]):
                continue
            # Look for date patterns or "available" mentions
            if "available" in text or "immediately" in text or re.search(r"\d{1,2}\s+\w+\s+\d{4}", text):
                return feature.get_text(strip=True)
        
        # Try to find date pattern in text
        all_text = element.get_text()
        date_match = re.search(r"(?:available|from)\s+(\d+\s+\w+(?:\s+\d{4})?)", all_text, re.IGNORECASE)
        if date_match:
            return date_match.group(1)
        
        # Check for "Immediately" available
        if re.search(r"\bimmediately\b", all_text, re.IGNORECASE):
            return "Immediately"
        
        return None

    async def enrich_listing(self, listing: HousingListing) -> HousingListing:
        """
        Fetch the listing detail page to get additional info like availability.
        
        Args:
            listing: The listing to enrich
            
        Returns:
            Updated listing with additional details
        """
        html = await self.fetch_page(listing.url)
        if not html:
            return listing
        
        soup = BeautifulSoup(html, "lxml")

        detail_price = self._extract_detail_price(soup)
        if detail_price:
            listing.price = detail_price
        
        detail_available_from = self._extract_detail_available_from(soup)
        detail_rental_period = self._extract_detail_rental_period(soup)

        if detail_available_from or detail_rental_period:
            listing.rental_period = self._compose_rental_period(
                available_from=detail_available_from,
                rental_period=detail_rental_period,
            )
        
        return listing

    def _extract_detail_available_from(self, soup: BeautifulSoup) -> Optional[str]:
        """Extract availability date from detail page."""
        # Look in the features list
        dt_elements = soup.select("dt.listing-features__term")
        for dt in dt_elements:
            text = dt.get_text(strip=True).lower()
            if text == "available":
                dd = dt.find_next_sibling("dd")
                if dd:
                    return dd.get_text(strip=True)
        
        # Look for status section
        status_elem = soup.select_one(".listing-detail-summary__status")
        if status_elem:
            text = status_elem.get_text(strip=True)
            if "available" in text.lower():
                date_match = re.search(r"(\d{1,2}[-/]\d{1,2}[-/]\d{4}|\d{1,2}\s+\w+\s+\d{4})", text)
                if date_match:
                    return date_match.group(1)
                return text
        
        return None

    def _extract_detail_rental_period(self, soup: BeautifulSoup) -> Optional[str]:
        """Extract rental period/contract type from detail page."""
        # Look in the features list for contract/rental agreement terms
        dt_elements = soup.select("dt.listing-features__term")
        for dt in dt_elements:
            text = dt.get_text(strip=True).lower()
            if any(x in text for x in ["rental agreement", "contract", "duration", "rental period", "minimum period"]):
                dd = dt.find_next_sibling("dd")
                if dd:
                    return dd.get_text(strip=True)
        
        # Look for rental agreement info in the whole page text
        page_text = soup.get_text().lower()
        
        # Check for specific contract types
        if "indefinite" in page_text or "permanent contract" in page_text:
            return "Indefinite"
        
        if "temporary" in page_text:
            match = re.search(r"temporary[^.]*?(\d+\s*(?:month|year)s?)", page_text)
            if match:
                return f"Temporary ({match.group(1)})"
            return "Temporary"
        
        # Check for minimum period mentions
        min_match = re.search(r"minim(?:um|al)\s*(?:period|rental)?\s*(?:of\s*)?(\d+)\s*(?:month|year)s?", page_text)
        if min_match:
            return f"Min. {min_match.group(1)} months"
        
        # If no explicit contract info found, default to Indefinite (most common in NL)
        return "Indefinite"

    def _extract_detail_price(self, soup: BeautifulSoup) -> Optional[str]:
        """Extract and format detail-page price in Kamernet style."""
        summary = soup.select_one(".listing-detail-summary__price")
        if summary:
            summary_text = summary.get_text(" ", strip=True)
            price_match = re.search(r"€\s*([\d][\d.,]*)", summary_text)
            if price_match:
                return self._format_price(price_match.group(1), summary_text)

        spec = soup.select_one("section#price-specification")
        if spec:
            for term, status in [
                ("rent (excluding bills)", "excluding"),
                ("rent (all bills included)", "included"),
            ]:
                term_elem = spec.find("dt", string=re.compile(rf"^{re.escape(term)}$", re.IGNORECASE))
                if term_elem:
                    value_elem = term_elem.find_next_sibling("dd")
                    if value_elem:
                        value_text = value_elem.get_text(" ", strip=True)
                        return self._format_price(value_text, status)

        return None

    async def scrape(self, **kwargs) -> list[HousingListing]:
        """Perform scraping: fetch → filter new → enrich with detail pages.

        Uses the base-class ``fetch_listings`` + ``filter_new_listings`` pair
        so that seen-ID state is managed in one place and persisted correctly
        by the bot's cache layer.
        """
        listings = await self.fetch_listings(**kwargs)

        new_listings = self.filter_new_listings(listings)

        logger.info(
            "%s Found %d listings, %d are new",
            self.log_prefix,
            len(listings),
            len(new_listings),
        )

        if not new_listings:
            return new_listings

        # Enrich new listings with detail-page data (availability, exact price)
        logger.info("%s Fetching detail pages for %d new listings…", self.log_prefix, len(new_listings))
        enriched: list[HousingListing] = []
        for listing in new_listings:
            enriched_listing = await self.enrich_listing(listing)
            enriched.append(enriched_listing)
            await asyncio.sleep(self.detail_fetch_delay)
        return enriched
