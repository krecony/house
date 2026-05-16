"""Kamernet.nl scraper implementation."""

import logging
import re
from typing import Optional
from urllib.parse import urljoin, urlencode

from bs4 import BeautifulSoup

from house_scraper.models import HousingListing
from house_scraper.scrapers.base import BaseScraper

logger = logging.getLogger(__name__)


class KamernetScraper(BaseScraper):
    """Scraper for Kamernet.nl housing listings."""

    name = "kamernet"
    base_url = "https://kamernet.nl"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._max_price_filter: Optional[int] = None
        self._min_price_filter: Optional[int] = None

    def get_search_url(
        self,
        city: str = "",
        min_price: Optional[int] = None,
        max_price: Optional[int] = None,
        min_area: Optional[int] = None,
        min_bedrooms: Optional[int] = None,
        listing_type: str = "room",  # room, apartment, studio, anti-squat, house
        page: int = 1,
        **kwargs,
    ) -> str:
        """
        Generate Kamernet search URL.

        Args:
            city: City name (e.g., "amsterdam", "rotterdam")
            min_price: Minimum monthly rent
            max_price: Maximum monthly rent
            min_area: Minimum area in m²
            min_bedrooms: Minimum number of bedrooms
            listing_type: Type of listing (room, apartment, studio, etc.)
            page: Page number

        Returns:
            Complete search URL
        """
        # Store price filters for client-side filtering
        self._max_price_filter = max_price
        self._min_price_filter = min_price

        # Build the path based on listing type and city
        if city:
            path = f"/en/for-rent/{listing_type}s-{city.lower()}"
        else:
            path = f"/en/for-rent/{listing_type}s-netherlands"

        # Build query parameters
        params = {}

        if city:
            params["radius"] = 1

        if min_price:
            params["minRent"] = min_price
        if max_price:
            params["maxRent"] = max_price
        if min_area:
            params["minSize"] = min_area
        if min_bedrooms:
            params["minBedrooms"] = min_bedrooms
        if page > 1:
            params["pageno"] = page

        url = f"{self.base_url}{path}"
        if params:
            url += "?" + urlencode(params)

        return url

    def parse_listings(self, soup: BeautifulSoup) -> list[HousingListing]:
        """Parse Kamernet search results page."""
        listings = []

        # Find all listing items - Kamernet uses SearchResultCard
        listing_elements = soup.select(
            "a[class*='SearchResultCard'], "
            "a[href*='/for-rent/room-'], "
            "a[href*='/for-rent/apartment-'], "
            "a[href*='/for-rent/studio-']"
        )

        if not listing_elements:
            # Fallback selectors
            listing_elements = soup.select("a[href*='/for-rent/']")

        # Deduplicate by href
        seen_hrefs = set()
        unique_elements = []
        for elem in listing_elements:
            href = elem.get("href") if elem.name == "a" else None
            if href and "/for-rent/" in href:
                # Skip navigation links
                if href.endswith("/for-rent/") or "?page" in href:
                    continue
                if href not in seen_hrefs:
                    seen_hrefs.add(href)
                    unique_elements.append(elem)

        listing_elements = unique_elements
        logger.debug(f"{self.log_prefix} Found {len(listing_elements)} listing elements")

        for element in listing_elements:
            try:
                # Client-side price filtering
                price_value = self._extract_price_value(element)
                if price_value:
                    if self._max_price_filter and price_value > self._max_price_filter:
                        logger.debug(
                            f"{self.log_prefix} Skipping listing with price {price_value} > {self._max_price_filter}"
                        )
                        continue
                    if self._min_price_filter and price_value < self._min_price_filter:
                        logger.debug(
                            f"{self.log_prefix} Skipping listing with price {price_value} < {self._min_price_filter}"
                        )
                        continue
                
                listing = self._parse_listing_element(element)
                if listing:
                    listings.append(listing)
            except Exception as e:
                logger.warning(f"{self.log_prefix} Error parsing listing element: {e}")
                continue

        return listings

    def _parse_listing_element(self, element) -> Optional[HousingListing]:
        """Parse a single listing element."""
        # Extract URL and determine if element is the link itself
        if element.name == "a":
            url = element.get("href", "")
        else:
            title_link = element.select_one(
                "a[href*='/for-rent/'], "
                "a.tile__link, "
                "a[class*='tile'], "
                "h2 a, h3 a"
            )
            if not title_link:
                return None
            url = title_link.get("href", "")

        if url and not url.startswith("http"):
            url = urljoin(self.base_url, url)

        if not url:
            return None

        # Generate unique ID from URL
        listing_id = self.generate_id(url)

        # Extract all details from the card
        location = self._extract_location(element)
        price = self._extract_price(element)
        area = self._extract_area(element)
        bedrooms = self._extract_bedrooms(element)
        image_url = self._extract_image(element)
        property_type = self._extract_property_type(element, url)
        rental_period = self._extract_rental_period(element)
        furnished = self._extract_furnished(element)
        
        # Generate title from location and type
        title = self._generate_title(location, property_type, url)

        return HousingListing(
            id=listing_id,
            title=title or "Room in Netherlands",
            url=url,
            source=self.name,
            location=location or "Netherlands",
            price=price or "Price on request",
            area=area,
            bedrooms=bedrooms,
            image_url=image_url,
            property_type=property_type,
            rental_period=rental_period,
            furnished=furnished,
        )

    def _generate_title(self, location: Optional[str], property_type: Optional[str], url: str) -> str:
        """Generate a readable title."""
        if location:
            street = location.split(",")[0].strip()
            return f"{property_type or 'Room'} on {street}"
        return self._extract_title_from_url(url)

    def _extract_title_from_url(self, url: str) -> str:
        """Extract a readable title from the URL."""
        # URLs like /for-rent/room-amsterdam-overtoom/12345
        match = re.search(r"/for-rent/([^/]+)", url)
        if match:
            slug = match.group(1)
            # Convert slug to title
            title = slug.replace("-", " ").title()
            return title
        return "Housing in Netherlands"

    def _extract_location(self, element) -> Optional[str]:
        """Extract location from listing element."""
        # Kamernet uses MuiTypography-subtitle1 for street and city
        subtitle_elems = element.select("[class*='subtitle1']")
        if len(subtitle_elems) >= 2:
            street = subtitle_elems[0].get_text(strip=True).rstrip(",")
            city = subtitle_elems[1].get_text(strip=True)
            return f"{street}, {city}"
        elif subtitle_elems:
            return subtitle_elems[0].get_text(strip=True)
        
        # Try content row for location
        content_rows = element.select("[class*='contentRow']")
        if content_rows:
            first_row = content_rows[0].get_text(strip=True)
            # Check if it looks like a location (contains comma or city name)
            cities = ["Amsterdam", "Rotterdam", "Utrecht", "Den Haag", "Delft", 
                     "Leiden", "Eindhoven", "Groningen", "The Hague"]
            for city in cities:
                if city.lower() in first_row.lower():
                    return first_row
        
        return None

    def _extract_price(self, element) -> Optional[str]:
        """Extract price from listing element."""
        all_text = element.get_text(" ", strip=True)

        def format_price(price_value: str, context: str) -> str:
            normalized_value = price_value.replace(" ", "")
            context_lower = context.lower()
            if "incl" in context_lower:
                return f"{normalized_value}/m (incl.)"
            if "excl" in context_lower:
                return f"{normalized_value}/m (excl.)"
            return f"{normalized_value}/m"

        # Kamernet typically uses h5 for amount and neighboring text for utilities
        price_elem = element.select_one("[class*='h5']")
        if price_elem:
            price_text = price_elem.get_text(strip=True)
            if "€" in price_text:
                return format_price(price_text, all_text)
        
        # Alternative selectors
        selectors = ["[class*='price']", "[class*='rent']"]
        for selector in selectors:
            price_elem = element.select_one(selector)
            if price_elem:
                price_text = price_elem.get_text(strip=True)
                if price_text and "€" in price_text:
                    return format_price(price_text, all_text)

        # Try to find price pattern in text
        price_match = re.search(r"€\s*(\d+(?:[.,]\d+)*)", all_text)
        if price_match:
            return format_price(f"€{price_match.group(1)}", all_text)

        return None

    def _extract_price_value(self, element) -> Optional[int]:
        """Extract numeric price value for filtering."""
        price_str = self._extract_price(element)
        if price_str:
            match = re.search(r"€\s*(\d+(?:[.,]\d+)?)", price_str.replace(",", ""))
            if match:
                try:
                    return int(float(match.group(1)))
                except ValueError:
                    pass
        return None

    def _extract_area(self, element) -> Optional[str]:
        """Extract area from listing element."""
        # Find all paragraph elements and look for m² pattern
        for p_elem in element.select("p"):
            text = p_elem.get_text(strip=True)
            if "m²" in text or "m2" in text:
                # Make sure it's not "New" or other label
                if re.match(r"^\d+\s*m[²2]$", text):
                    return text
        
        # Try to find area pattern in all text
        all_text = element.get_text()
        area_match = re.search(r"(\d+)\s*m[²2]", all_text)
        if area_match:
            return f"{area_match.group(1)} m²"

        return None

    def _extract_bedrooms(self, element) -> Optional[int]:
        """Extract number of bedrooms from listing element."""
        all_text = element.get_text(" ", strip=True)

        patterns = [
            r"(\d+)\s*(?:bedroom|bedrooms)\b",
            r"(\d+)\s*(?:slaapkamer|slaapkamers)\b",
            r"(\d+)\s*(?:room|rooms)\b",
        ]

        for pattern in patterns:
            match = re.search(pattern, all_text, re.IGNORECASE)
            if match:
                try:
                    return int(match.group(1))
                except ValueError:
                    continue

        return None

    def _extract_available_from(self, element) -> Optional[str]:
        """Extract availability date from listing element."""
        all_text = element.get_text()
        date_separator = r"(?:-|–|—)"
        
        # Month names pattern
        months = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*"
        
        # Look for "From X" or "Available from" patterns
        from_match = re.search(rf"(?:From|Available from)\s+(\d+\s+{months}\s+\d{{4}})", all_text, re.IGNORECASE)
        if from_match:
            return from_match.group(1)
        
        # Look for "From DD Mon" without year
        from_match2 = re.search(rf"From\s+(\d+\s+{months}(?:\s+\d{{4}})?)", all_text, re.IGNORECASE)
        if from_match2:
            return from_match2.group(1)
        
        # Look for date range pattern "DD Mon - DD Mon YYYY" 
        range_match = re.search(
            rf"(\d+\s+{months}(?:\s+\d{{4}})?)\s*{date_separator}\s*(\d+\s+{months}\s+\d{{4}})",
            all_text,
            re.IGNORECASE,
        )
        if range_match:
            return range_match.group(1)
        
        return None

    def _extract_rental_period(self, element) -> Optional[str]:
        """Extract rental period from listing element."""
        all_text = element.get_text()
        available_from = self._extract_available_from(element)
        date_separator = r"(?:-|–|—)"

        if available_from and available_from.lower().startswith("from "):
            available_from = available_from[5:].strip()
        
        # Month names pattern
        months = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*"
        
        # Look for indefinite period
        if "indefinite" in all_text.lower():
            if available_from:
                return f"{available_from} - indefinite"
            return "indefinite"
        
        # Look for date range pattern which indicates temporary "DD Mon - DD Mon YYYY"
        range_match = re.search(
            rf"(\d+\s+{months}(?:\s+\d{{4}})?)\s*{date_separator}\s*(\d+\s+{months}\s+\d{{4}})",
            all_text,
            re.IGNORECASE,
        )
        if range_match:
            return f"{range_match.group(1)} - {range_match.group(2)}"
        
        # Look for minimum period mentions
        min_match = re.search(r"(?:minimum|min\.?)\s*(\d+)\s*(?:month|months)", all_text, re.IGNORECASE)
        if min_match:
            if available_from:
                return f"{available_from} - Min. {min_match.group(1)} months"
            return f"Min. {min_match.group(1)} months"

        if available_from:
            return f"{available_from} - indefinite"
        
        return None

    def _extract_furnished(self, element) -> Optional[str]:
        """Extract furnished status from listing element."""
        all_text = element.get_text().lower()
        
        if "unfurnished" in all_text:
            return "Unfurnished"
        elif "furnished" in all_text:
            return "Furnished"
        
        return None

    def _extract_image(self, element) -> Optional[str]:
        """Extract image URL from listing element."""
        selectors = [
            "img.tile__image",
            "img[class*='tile']",
            "[class*='image'] img",
            "picture img",
            "img",
        ]

        for selector in selectors:
            img_elem = element.select_one(selector)
            if img_elem:
                for attr in ["src", "data-src", "data-lazy-src", "srcset"]:
                    img_url = img_elem.get(attr)
                    if img_url:
                        # Handle srcset - take first URL
                        if attr == "srcset":
                            img_url = img_url.split(",")[0].split()[0]
                        if not img_url.startswith("data:"):
                            if not img_url.startswith("http"):
                                img_url = urljoin(self.base_url, img_url)
                            return img_url

        # Check for background image style
        style_elem = element.select_one("[style*='background']")
        if style_elem:
            style = style_elem.get("style", "")
            match = re.search(r"url\(['\"]?([^'\")\s]+)['\"]?\)", style)
            if match:
                img_url = match.group(1)
                if not img_url.startswith("http"):
                    img_url = urljoin(self.base_url, img_url)
                return img_url

        return None

    def _extract_property_type(self, element, url: str = "") -> Optional[str]:
        """Extract property type from listing element or URL."""
        type_elem = element.select_one(
            "[class*='type'], "
            "[class*='category']"
        )

        if type_elem:
            return type_elem.get_text(strip=True)

        # Infer from URL
        url_lower = url.lower()
        if "room" in url_lower:
            return "Room"
        elif "apartment" in url_lower:
            return "Apartment"
        elif "studio" in url_lower:
            return "Studio"
        elif "house" in url_lower:
            return "House"
        elif "anti-squat" in url_lower or "antikraak" in url_lower:
            return "Anti-squat"

        return "Room"  # Default for Kamernet
