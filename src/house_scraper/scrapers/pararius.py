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


class ParariusScraper(BaseScraper):
    """Scraper for Pararius.com housing listings."""

    name = "pararius"
    base_url = "https://www.pararius.com"
    
    # Rate limiting for detail page fetches
    detail_fetch_delay = 0.5  # seconds between detail page fetches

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

        logger.info(f"[{self.name}] Found {len(listing_elements)} listing elements on page")
        
        # Debug: log page info if no listings found
        if not listing_elements:
            title = soup.select_one("title")
            title_text = title.get_text(strip=True) if title else "No title"
            logger.warning(f"[{self.name}] Page title: {title_text}")
            # Check for common blocking indicators
            body_text = soup.get_text()[:500]
            if "captcha" in body_text.lower() or "robot" in body_text.lower():
                logger.warning(f"[{self.name}] Possible bot detection/captcha page")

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

        # Extract price
        price = self._extract_price(element)

        # Extract area
        area = self._extract_area(element)

        # Extract image
        image_url = self._extract_image(element)

        # Extract property type
        property_type = self._extract_property_type(element)

        # Extract bedrooms
        bedrooms = self._extract_bedrooms(element)

        # Extract rental period
        rental_period = self._extract_rental_period(element)

        # Extract furnished status
        furnished = self._extract_furnished(element)

        # Extract available from
        available_from = self._extract_available_from(element)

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
            available_from=available_from,
        )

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
                return price_text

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
        
        # Extract availability from detail page
        if not listing.available_from:
            listing.available_from = self._extract_detail_available_from(soup)
        
        # Extract rental period from detail page
        if not listing.rental_period:
            listing.rental_period = self._extract_detail_rental_period(soup)
        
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

    async def scrape(self, **kwargs) -> list[HousingListing]:
        """
        Perform the scraping and return new listings.
        
        Fetches detail pages to get availability information.
        """
        # Call parent scrape to get basic listings
        from house_scraper.scrapers.base import BaseScraper
        
        url = self.get_search_url(**kwargs)
        logger.info(f"[{self.name}] Scraping {url}")

        html = await self.fetch_page(url)
        if not html:
            logger.warning(f"[{self.name}] Failed to fetch page")
            return []

        logger.info(f"[{self.name}] Fetched {len(html)} bytes")
        soup = BeautifulSoup(html, "lxml")
        listings = self.parse_listings(soup)

        # Filter out already seen listings
        new_listings = []
        for listing in listings:
            if listing.id not in self._seen_ids:
                self._seen_ids.add(listing.id)
                new_listings.append(listing)

        logger.info(
            f"[{self.name}] Found {len(listings)} listings, "
            f"{len(new_listings)} are new"
        )
        
        # Enrich new listings with detail page info
        if new_listings:
            logger.info(f"[{self.name}] Fetching details for {len(new_listings)} listings...")
            enriched = []
            for listing in new_listings:
                enriched_listing = await self.enrich_listing(listing)
                enriched.append(enriched_listing)
                # Rate limiting
                await asyncio.sleep(self.detail_fetch_delay)
            return enriched
        
        return new_listings
