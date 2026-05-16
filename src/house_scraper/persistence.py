"""Persistence helpers for scraper runtime state."""

import json
import logging
from pathlib import Path
from typing import Optional

from house_scraper.models import SharedLandmark, UserHousingFilter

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


class UserHousingFilterStore:
    """JSON-backed store for per-user per-channel alert preferences."""

    def __init__(self, store_file: Path):
        self.store_file = store_file
        self._store: dict[str, UserHousingFilter] = {}

    def _make_key(self, channel_id: int, user_id: int, name: str) -> str:
        return f"{channel_id}:{user_id}:{name.lower().strip()}"

    def load(self):
        """Load saved user filters from disk."""
        if not self.store_file.exists():
            return

        try:
            with self.store_file.open("r", encoding="utf-8") as f:
                payload = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            logger.warning("Could not load user housing filters from %s: %s", self.store_file, e)
            return

        filters_payload = payload.get("filters", [])
        if not isinstance(filters_payload, list):
            return

        loaded: dict[str, UserHousingFilter] = {}
        for item in filters_payload:
            if not isinstance(item, dict):
                continue
            try:
                filter_model = UserHousingFilter.from_dict(item)
            except (TypeError, ValueError):
                continue
            if filter_model.user_id <= 0 or filter_model.channel_id <= 0:
                continue
            loaded[self._make_key(filter_model.channel_id, filter_model.user_id, filter_model.name)] = filter_model

        self._store = loaded

    def save(self):
        """Persist user housing filters atomically."""
        self.store_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "filters": [
                filter_model.to_dict()
                for _, filter_model in sorted(self._store.items(), key=lambda item: item[0])
            ],
        }

        temp_file = self.store_file.with_suffix(f"{self.store_file.suffix}.tmp")
        with temp_file.open("w", encoding="utf-8") as f:
            json.dump(payload, f)
        temp_file.replace(self.store_file)

    def get_filter(self, channel_id: int, user_id: int, name: str = "Default") -> UserHousingFilter:
        """Return the stored filter or a disabled default."""
        key = self._make_key(channel_id, user_id, name)
        stored = self._store.get(key)
        if stored:
            return UserHousingFilter.from_dict(stored.to_dict())
        return UserHousingFilter(user_id=user_id, channel_id=channel_id, name=name)

    def set_filter(self, filter_model: UserHousingFilter):
        """Upsert a user's filter preferences."""
        filter_model.normalize()
        self._store[self._make_key(filter_model.channel_id, filter_model.user_id, filter_model.name)] = filter_model

    def clear_filter(self, channel_id: int, user_id: int, name: str = "Default"):
        """Delete a user's saved filter preferences."""
        self._store.pop(self._make_key(channel_id, user_id, name), None)

    def get_filters_for_channel(self, channel_id: int) -> list[UserHousingFilter]:
        """Return saved filters scoped to a Discord channel."""
        return [
            UserHousingFilter.from_dict(filter_model.to_dict())
            for filter_model in self._store.values()
            if filter_model.channel_id == channel_id
        ]


class SharedLandmarkStore:
    """JSON-backed store for global shared landmarks."""

    def __init__(self, store_file: Path):
        self.store_file = store_file
        self._store: dict[str, SharedLandmark] = {}

    def load(self):
        """Load built-in and custom landmarks."""
        loaded = {
            landmark.key: landmark
            for landmark in SharedLandmark.default_landmarks()
            if landmark.key
        }

        if self.store_file.exists():
            try:
                with self.store_file.open("r", encoding="utf-8") as f:
                    payload = json.load(f)
            except (OSError, json.JSONDecodeError) as e:
                logger.warning("Could not load shared landmarks from %s: %s", self.store_file, e)
                payload = {}

            landmarks_payload = payload.get("landmarks", [])
            if isinstance(landmarks_payload, list):
                for item in landmarks_payload:
                    if not isinstance(item, dict):
                        continue
                    try:
                        landmark = SharedLandmark.from_dict(item)
                    except (TypeError, ValueError):
                        continue
                    if landmark.key and landmark.name and landmark.query:
                        loaded[landmark.key] = landmark

        self._store = loaded

    def save(self):
        """Persist shared landmarks atomically."""
        self.store_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "landmarks": [
                landmark.to_dict()
                for _, landmark in sorted(self._store.items(), key=lambda item: item[0])
            ],
        }
        temp_file = self.store_file.with_suffix(f"{self.store_file.suffix}.tmp")
        with temp_file.open("w", encoding="utf-8") as f:
            json.dump(payload, f)
        temp_file.replace(self.store_file)

    def list_landmarks(self) -> list[SharedLandmark]:
        """Return all shared landmarks sorted by name."""
        return sorted(
            (SharedLandmark.from_dict(item.to_dict()) for item in self._store.values()),
            key=lambda landmark: landmark.name.lower(),
        )

    def get_landmark(self, key: str) -> Optional[SharedLandmark]:
        """Look up a landmark by key."""
        landmark = self._store.get(key)
        if not landmark:
            return None
        return SharedLandmark.from_dict(landmark.to_dict())

    def upsert_landmark(self, landmark: SharedLandmark):
        """Create or replace a shared landmark."""
        self._store[landmark.key] = landmark
