"""Geocoding utilities for address-to-coordinate conversion."""

import logging
import re
from functools import lru_cache
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"
DEFAULT_USER_AGENT = "house-scraper/0.1 (+https://github.com/)"


def _normalize_address(address: str) -> str:
    """Normalize address before geocoding."""
    normalized = " ".join(address.split()).strip(" ,")
    if not normalized:
        return ""

    normalized = re.sub(r"^(room|studio|apartment|flat|house)\s+on\s+", "", normalized, flags=re.IGNORECASE)
    normalized = re.sub(r"\([^)]*\)", "", normalized)
    normalized = re.sub(r"\b\d{4}\s?[A-Za-z]{2}\b", "", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip(" ,")
    if not normalized:
        return ""

    normalized_lower = normalized.lower()
    if "netherlands" not in normalized_lower and "nederland" not in normalized_lower:
        normalized = f"{normalized}, Netherlands"

    return normalized


def _build_query_candidates(address: str) -> list[str]:
    """Build geocoding query candidates from the same input text."""
    primary = _normalize_address(address)
    if not primary:
        return []

    candidates: list[str] = [primary]

    # Fallback to city-only query from the rightmost comma-separated part.
    parts = [part.strip() for part in primary.split(",") if part.strip()]
    if len(parts) >= 2:
        city = parts[-2] if parts[-1].lower() == "netherlands" else parts[-1]
        city_query = city if city.lower().endswith("netherlands") else f"{city}, Netherlands"
        if city_query not in candidates:
            candidates.append(city_query)

    return candidates


@lru_cache(maxsize=4096)
def geocode_address(address: str) -> Optional[tuple[float, float]]:
    """Geocode an address into latitude/longitude using OpenStreetMap Nominatim."""
    query_candidates = _build_query_candidates(address)
    if not query_candidates:
        return None

    headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept": "application/json",
    }

    try:
        with httpx.Client(timeout=8.0, follow_redirects=True, headers=headers) as client:
            for query in query_candidates:
                params = {
                    "q": query,
                    "format": "jsonv2",
                    "limit": 1,
                    "countrycodes": "nl",
                    "addressdetails": 0,
                }
                response = client.get(NOMINATIM_SEARCH_URL, params=params)
                response.raise_for_status()
                payload = response.json()

                if not payload:
                    continue

                first_result = payload[0]
                try:
                    return float(first_result["lat"]), float(first_result["lon"])
                except (KeyError, TypeError, ValueError):
                    logger.debug("Invalid geocoding payload for query '%s': %s", query, first_result)
                    continue
    except Exception as exc:
        logger.debug("Geocoding request failed for address '%s': %s", address, exc)
        return None

    return None
