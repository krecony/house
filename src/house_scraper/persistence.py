"""Persistence helpers for scraper runtime state."""

import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)


class SeenListingsCache:
    """JSON-backed cache for storing seen listing IDs per scraper instance."""

    def __init__(self, cache_file: Path, max_ids_per_scraper: int = 10000):
        self.cache_file = cache_file
        self.max_ids_per_scraper = max_ids_per_scraper
        self._store: dict[str, set[str]] = {}

    def _bounded_ids(self, listing_ids: set[str]) -> set[str]:
        """Bound IDs to configured limit using deterministic ordering."""
        if len(listing_ids) <= self.max_ids_per_scraper:
            return set(listing_ids)
        return set(sorted(listing_ids)[-self.max_ids_per_scraper :])

    def load(self):
        """Load cache from disk if available."""
        if not self.cache_file.exists():
            return

        try:
            with self.cache_file.open("r", encoding="utf-8") as f:
                payload = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            logger.warning("Could not load seen listings cache from %s: %s", self.cache_file, e)
            return

        scrapers_payload = payload.get("scrapers", {})
        if not isinstance(scrapers_payload, dict):
            return

        loaded: dict[str, set[str]] = {}
        for key, ids in scrapers_payload.items():
            if not isinstance(key, str) or not isinstance(ids, list):
                continue
            parsed_ids = {value for value in ids if isinstance(value, str)}
            loaded[key] = self._bounded_ids(parsed_ids)

        self._store = loaded

    def save(self):
        """Persist cache to disk atomically."""
        self.cache_file.parent.mkdir(parents=True, exist_ok=True)

        payload = {
            "version": 1,
            "scrapers": {
                key: sorted(values)
                for key, values in self._store.items()
            },
        }

        temp_file = self.cache_file.with_suffix(f"{self.cache_file.suffix}.tmp")
        with temp_file.open("w", encoding="utf-8") as f:
            json.dump(payload, f)
        temp_file.replace(self.cache_file)

    def get_seen_ids(self, scraper_key: str) -> set[str]:
        """Get seen IDs for a scraper key."""
        return set(self._store.get(scraper_key, set()))

    def set_seen_ids(self, scraper_key: str, listing_ids: set[str]):
        """Replace seen IDs for a scraper key."""
        self._store[scraper_key] = self._bounded_ids(listing_ids)
