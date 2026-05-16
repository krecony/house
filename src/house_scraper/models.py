"""Data models for housing listings."""

import re
from dataclasses import dataclass, field
from datetime import datetime
from math import radians, sin, cos, sqrt, atan2
from typing import Optional

from house_scraper.geocoding import geocode_address


# TU Delft campus coordinates (Aula/EWI building area)
TU_DELFT_LAT = 52.0021
TU_DELFT_LON = 4.3733


def _clean_address_text(address: str) -> str:
    """Normalize address-like text for candidate quality checks."""
    cleaned = address.strip()
    cleaned = re.sub(r"^(room|studio|apartment|flat|house)\s+on\s+", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\([^)]*\)", "", cleaned)
    cleaned = re.sub(r"\b\d{4}\s?[A-Za-z]{2}\b", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,")
    return cleaned


def _address_specificity_score(address: str) -> int:
    """Heuristic score for how specific an address query is."""
    cleaned = _clean_address_text(address)
    if not cleaned:
        return -100

    lowered = cleaned.lower()
    if lowered in {"unknown", "netherlands", "nederland", "location unknown"}:
        return -100

    score = 0

    # Strong signal: street + city formats
    if "," in cleaned:
        score += 4
        first_part = cleaned.split(",", 1)[0].strip()
        if len(first_part.split()) >= 2:
            score += 2

    # House number helps geocoding precision
    if re.search(r"\b\d+[A-Za-z]?\b", cleaned):
        score += 3

    # Single-word place names are usually too generic (e.g. "Delft")
    if len(cleaned.split()) <= 1 and "," not in cleaned:
        score -= 4

    return score


def haversine_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """
    Calculate the distance between two points on Earth using Haversine formula.
    
    Returns distance in kilometers.
    """
    R = 6371  # Earth's radius in kilometers

    lat1, lon1, lat2, lon2 = map(radians, [lat1, lon1, lat2, lon2])
    
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    
    a = sin(dlat/2)**2 + cos(lat1) * cos(lat2) * sin(dlon/2)**2
    c = 2 * atan2(sqrt(a), sqrt(1-a))
    
    return R * c


def estimate_distance_to_tu_delft(location: str, fallback_location: Optional[str] = None) -> Optional[float]:
    """
    Estimate distance from a location to TU Delft campus.

    Converts address text to coordinates via geocoding API first, then computes
    haversine distance. Returns distance in kilometers or None when geocoding
    fails.
    """
    candidates = [location]
    if fallback_location:
        candidates.append(fallback_location)

    # De-duplicate while preserving order
    unique_candidates: list[str] = []
    for candidate in candidates:
        if candidate and candidate not in unique_candidates:
            unique_candidates.append(candidate)

    ranked_candidates = sorted(
        unique_candidates,
        key=_address_specificity_score,
        reverse=True,
    )

    # If we have at least one specific address, skip very generic candidates.
    best_score = _address_specificity_score(ranked_candidates[0]) if ranked_candidates else -100

    coordinates = None
    for candidate in ranked_candidates:
        candidate_score = _address_specificity_score(candidate)
        if candidate_score <= -50:
            continue
        if best_score >= 2 and candidate_score <= 0:
            continue
        coordinates = geocode_address(candidate)
        if coordinates:
            break

    if not coordinates:
        return None

    lat, lon = coordinates
    return round(haversine_distance(lat, lon, TU_DELFT_LAT, TU_DELFT_LON), 1)


@dataclass
class HousingListing:
    """Represents a housing listing from any source."""

    id: str
    title: str
    url: str
    source: str
    location: str
    price: str
    area: Optional[str] = None
    image_url: Optional[str] = None
    description: Optional[str] = None
    bedrooms: Optional[int] = None
    property_type: Optional[str] = None
    rental_period: Optional[str] = None
    furnished: Optional[str] = None
    scraped_at: datetime = field(default_factory=datetime.now)

    @property
    def distance_to_campus(self) -> Optional[float]:
        """Estimate distance to TU Delft campus in km."""
        return estimate_distance_to_tu_delft(
            location=self.location,
            fallback_location=self.title_with_city(),
        )

    def __hash__(self) -> int:
        """Hash based on unique ID and source."""
        return hash((self.id, self.source))

    def __eq__(self, other: object) -> bool:
        """Equality based on unique ID and source."""
        if not isinstance(other, HousingListing):
            return NotImplemented
        return self.id == other.id and self.source == other.source

    def title_with_city(self) -> str:
        """Get listing title extended with city from location."""
        base_title = self.title.strip()
        location_text = self.location.strip()

        if not location_text:
            return base_title

        clean_location = re.sub(r"\([^)]*\)", "", location_text)
        clean_location = re.sub(r"\b\d{4}\s?[A-Za-z]{2}\b", "", clean_location)
        clean_location = re.sub(r"\s+", " ", clean_location).strip(" ,")
        if not clean_location:
            return base_title

        location_parts = [part.strip() for part in clean_location.split(",") if part.strip()]
        city = location_parts[-1] if location_parts else clean_location
        if city.lower() in base_title.lower():
            return base_title

        return f"{base_title}, {city}"

    def to_discord_embed_dict(self) -> dict:
        """Convert listing to Discord embed format."""
        fields = [
            {"name": "💰 Price", "value": self.price, "inline": True},
        ]

        if self.area:
            fields.append({"name": "📐 Area", "value": self.area, "inline": True})

        if self.bedrooms is not None:
            fields.append(
                {"name": "🛏️ Bedrooms", "value": str(self.bedrooms), "inline": True}
            )

        if self.rental_period:
            fields.append(
                {"name": "📆 Rental Period", "value": self.rental_period, "inline": True}
            )

        distance = self.distance_to_campus
        if distance is not None:
            fields.append(
                {"name": "🎓 Distance to TU Delft", "value": f"{distance} km", "inline": True}
            )

        embed = {
            "title": self.title_with_city()[:256],  # Discord title limit
            "url": self.url,
            "description": (
                self.description[:4096] if self.description else None
            ),  # Discord limit
            "color": self._get_source_color(),
            "fields": fields,
            "timestamp": self.scraped_at.isoformat(),
        }

        if self.image_url:
            embed["thumbnail"] = {"url": self.image_url}

        return embed

    def _get_source_color(self) -> int:
        """Get Discord embed color based on source."""
        colors = {
            "pararius": 0x00A651,  # Green
            "kamernet": 0xFF6B00,  # Orange
        }
        return colors.get(self.source.lower(), 0x5865F2)  # Default Discord blue
