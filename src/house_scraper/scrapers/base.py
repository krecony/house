"""Base scraper class for housing websites."""

import asyncio
import hashlib
import logging
from abc import ABC, abstractmethod
from typing import Optional

import httpx
from bs4 import BeautifulSoup

from house_scraper.models import HousingListing

logger = logging.getLogger(__name__)


class BaseScraper(ABC):
    """
    Abstract base class for housing website scrapers.

    To implement a new scraper:
    1. Inherit from BaseScraper
    2. Set the `name` and `base_url` class attributes
    3. Implement the `parse_listings` method
    4. Optionally override `get_search_url` for custom search parameters
    """

    # Class attributes to be set by subclasses
    name: str = "base"
    base_url: str = ""

    # Default headers to mimic a browser
    DEFAULT_HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/122.0.0.0 Safari/537.36"
        ),
        "Accept": (
            "text/html,application/xhtml+xml,application/xml;q=0.9,"
            "image/avif,image/webp,image/apng,*/*;q=0.8"
        ),
        "Accept-Language": "en-US,en;q=0.9,nl;q=0.8",
        "Accept-Encoding": "gzip, deflate",
        "DNT": "1",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
        "Cache-Control": "max-age=0",
    }

    def __init__(
        self,
        timeout: float = 30.0,
        max_retries: int = 3,
        retry_delay: float = 5.0,
        headers: Optional[dict] = None,
        instance_name: Optional[str] = None,
    ):
        """
        Initialize the scraper.

        Args:
            timeout: Request timeout in seconds
            max_retries: Maximum number of retry attempts
            retry_delay: Delay between retries in seconds
            headers: Custom headers to merge with defaults
        """
        self.timeout = timeout
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self.headers = {**self.DEFAULT_HEADERS, **(headers or {})}
        self.instance_name = instance_name or self.name
        self._seen_ids: set[str] = set()

    @property
    def log_prefix(self) -> str:
        """Logging prefix identifying scraper source and instance."""
        return f"[{self.name}:{self.instance_name}]"

    @abstractmethod
    def get_search_url(self, **kwargs) -> str:
        """
        Generate the search URL with optional query parameters.

        Args:
            **kwargs: Search parameters (city, price range, etc.)

        Returns:
            The complete search URL
        """
        ...

    @abstractmethod
    def parse_listings(self, soup: BeautifulSoup) -> list[HousingListing]:
        """
        Parse the HTML and extract housing listings.

        Args:
            soup: BeautifulSoup object of the page

        Returns:
            List of HousingListing objects
        """
        ...

    def generate_id(self, *args) -> str:
        """
        Generate a unique ID from the given arguments.

        Args:
            *args: Values to hash together

        Returns:
            A unique hash string
        """
        combined = "|".join(str(arg) for arg in args)
        return hashlib.md5(combined.encode()).hexdigest()[:16]

    async def fetch_page(self, url: str) -> Optional[str]:
        """
        Fetch a page with retries.

        Args:
            url: URL to fetch

        Returns:
            HTML content or None if failed
        """
        # Add cookies that mimic accepting cookie consent
        cookies = {
            "cookie_consent": "true",
            "euconsent-v2": "true",
        }
        
        for attempt in range(self.max_retries):
            try:
                async with httpx.AsyncClient(
                    timeout=self.timeout,
                    headers=self.headers,
                    cookies=cookies,
                    follow_redirects=True,
                ) as client:
                    response = await client.get(url)
                    response.raise_for_status()
                    return response.text

            except httpx.HTTPStatusError as e:
                logger.warning(
                    f"{self.log_prefix} HTTP error {e.response.status_code} "
                    f"fetching {url} (attempt {attempt + 1}/{self.max_retries})"
                )
            except httpx.RequestError as e:
                logger.warning(
                    f"{self.log_prefix} Request error fetching {url}: {e} "
                    f"(attempt {attempt + 1}/{self.max_retries})"
                )
            except Exception as e:
                logger.error(f"{self.log_prefix} Unexpected error fetching {url}: {e}")
                return None

            if attempt < self.max_retries - 1:
                await asyncio.sleep(self.retry_delay)

        logger.error(f"{self.log_prefix} Failed to fetch {url} after {self.max_retries} attempts")
        return None

    async def fetch_listings(self, **kwargs) -> list[HousingListing]:
        """
        Fetch the current listings without applying seen-ID filtering.

        Args:
            **kwargs: Search parameters to pass to get_search_url

        Returns:
            List of current HousingListing objects
        """
        url = self.get_search_url(**kwargs)
        logger.info(f"{self.log_prefix} Scraping {url}")

        html = await self.fetch_page(url)
        if not html:
            return []

        soup = BeautifulSoup(html, "lxml")
        return self.parse_listings(soup)

    def filter_new_listings(self, listings: list[HousingListing]) -> list[HousingListing]:
        """Return only unseen listings and mark them as seen."""
        new_listings = []
        for listing in listings:
            if listing.id not in self._seen_ids:
                self._seen_ids.add(listing.id)
                new_listings.append(listing)
        return new_listings

    async def scrape(self, **kwargs) -> list[HousingListing]:
        """
        Perform the scraping and return new listings.

        Args:
            **kwargs: Search parameters to pass to get_search_url

        Returns:
            List of new HousingListing objects (not seen before)
        """
        listings = await self.fetch_listings(**kwargs)

        new_listings = self.filter_new_listings(listings)

        logger.info(
            f"{self.log_prefix} Found {len(listings)} listings, "
            f"{len(new_listings)} are new"
        )
        return new_listings

    def reset_seen(self):
        """Clear the set of seen listing IDs."""
        self._seen_ids.clear()

    def mark_as_seen(self, listing_ids: set[str]):
        """Mark listing IDs as already seen."""
        self._seen_ids.update(listing_ids)

    def get_seen_ids(self) -> set[str]:
        """Get currently tracked seen listing IDs."""
        return set(self._seen_ids)
