"""Huurzone.nl scraper implementation."""

from __future__ import annotations

import logging
import re
from typing import Optional

from bs4 import BeautifulSoup

from .base import BaseScraper
from ..models import HousingListing

logger = logging.getLogger(__name__)

class HuurzoneScraper(BaseScraper):
    """Scraper for Huurzone.nl housing listings."""

    name = "huurzone"
    base_url = "https://www.huurzone.nl"

    def get_search_url(
        self,
        city: str = "",
        min_price: Optional[int] = None,
        max_price: Optional[int] = None,
        **kwargs,
    ) -> str:
        """Build Huurzone.nl search URL."""
        if city:
            city_slug = city.strip().lower().replace(" ", "-")
            url = f"{self.base_url}/huurwoningen/heel-nederland?q={city_slug}"
        else:
            url = f"{self.base_url}/huurwoningen/heel-nederland"

        params: list[str] = []
        # Huurzone has dropdowns for prices like 100, 200, ... 1500, 2000, 2500
        # The url uses price_from and price_to if we would use their form, but q= param is easier for search query
        # Actually Huurzone uses path parameters too: /huurwoningen/rotterdam
        if city:
            city_slug = city.strip().lower().replace(" ", "-")
            url = f"{self.base_url}/huurwoningen/{city_slug}"
        else:
            url = f"{self.base_url}/huurwoningen/heel-nederland"
        
        # We will filter prices internally or add them to URL if needed
        if min_price:
            params.append(f"price_from={min_price}")
        if max_price:
            params.append(f"price_to={max_price}")
            
        if params:
            url += "?" + "&".join(params)
            
        return url

    def parse_listings(self, soup: BeautifulSoup) -> list[HousingListing]:
        listings = []
        # The items are a tags with these classes
        items = soup.find_all("a", class_=lambda c: c and "custom-box-shadow" in c)
        
        for item in items:
            try:
                url = item.get("href", "")
                if not url.startswith("http"):
                    url = self.base_url + url

                # Extract ID from URL (e.g. /huurwoningen/zuid-holland/rotterdam/854784)
                match = re.search(r"/(\d+)$", url)
                if not match:
                    continue
                listing_id = match.group(1)

                title_tag = item.find("h2", class_="heading-text")
                if not title_tag:
                    continue
                title = title_tag.get_text(strip=True)

                # Find all text parts to locate location, price, etc.
                text_content = item.get_text(" ", strip=True)

                # Try to find location using the marker icon SVG
                location = ""
                marker_svg = item.find("use", {"xlink:href": "#icon-marker"})
                if marker_svg and marker_svg.parent and marker_svg.parent.parent:
                    location_p = marker_svg.parent.parent.find("p")
                    if location_p:
                        location = location_p.get_text(strip=True)

                # Price is usually in a span containing €
                price_str = ""
                price_span = item.find(string=re.compile("€"))
                if price_span:
                    price_str = price_span.parent.get_text(strip=True)

                # Area using icon-size
                area_str = ""
                size_svg = item.find("use", {"xlink:href": "#icon-size"})
                if size_svg and size_svg.parent and size_svg.parent.parent:
                    area_p = size_svg.parent.parent.find("p")
                    if area_p:
                        area_str = area_p.get_text(strip=True).replace("m2", "m²")

                # Bedrooms using icon-bed
                bedrooms_str = ""
                bed_svg = item.find("use", {"xlink:href": "#icon-bed"})
                if bed_svg and bed_svg.parent and bed_svg.parent.parent:
                    bed_p = bed_svg.parent.parent.find("p")
                    if bed_p:
                        bedrooms_str = bed_p.get_text(strip=True)

                bedrooms = int(bedrooms_str) if bedrooms_str.isdigit() else None

                # Interior / Furnished using icon-chair
                furnished = ""
                chair_svg = item.find("use", {"xlink:href": "#icon-chair"})
                if chair_svg and chair_svg.parent and chair_svg.parent.parent:
                    chair_p = chair_svg.parent.parent.find("p")
                    if chair_p:
                        furnished = chair_p.get_text(strip=True)

                # Property type from title (e.g., "Appartement in Rotterdam met 3 kamers")
                prop_type = "unknown"
                if "appartement" in title.lower():
                    prop_type = "Apartment"
                elif "kamer" in title.lower():
                    prop_type = "Room"
                elif "woonhuis" in title.lower() or "house" in title.lower():
                    prop_type = "House"
                elif "studio" in title.lower():
                    prop_type = "Studio"

                listings.append(
                    HousingListing(
                        id=listing_id,
                        title=title,
                        url=url,
                        source=self.name,
                        location=location or city or "Netherlands",
                        price=price_str or "Price on request",
                        area=area_str or None,
                        bedrooms=bedrooms,
                        property_type=prop_type,
                        furnished=furnished or None,
                    )
                )

            except Exception as e:
                logger.warning("%s Error parsing a Huurzone listing: %s", self.log_prefix, e)

        return listings
