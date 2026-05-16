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
    def numeric_price(self) -> Optional[int]:
        """Extract numeric monthly rent from formatted price text."""
        if not self.price:
            return None
        match = re.search(r"€\s*([\d][\d.,]*)", self.price.replace(" ", ""))
        if not match:
            return None
        # Handle Dutch formatting (e.g. 1.250,00 -> 1250)
        raw_euros = match.group(1).split(",")[0]
        raw = raw_euros.replace(".", "")
        try:
            return int(raw)
        except ValueError:
            return None

    @property
    def numeric_area(self) -> Optional[int]:
        """Extract numeric area in m2 from text."""
        if not self.area:
            return None
        match = re.search(r"(\d+)", self.area)
        if match:
            return int(match.group(1))
        return None

    @property
    def effective_bedrooms(self) -> Optional[int]:
        """Get number of bedrooms, defaulting to 1 for rooms if unknown."""
        if self.bedrooms is not None:
            return self.bedrooms
        if self.normalized_property_type == "room":
            return 1
        return None

    @property
    def price_per_bedroom(self) -> Optional[float]:
        """Calculate monthly rent per bedroom for filtering."""
        if self.numeric_price is None:
            return None
        eff_beds = self.effective_bedrooms
        if eff_beds and eff_beds > 0:
            return round(self.numeric_price / eff_beds, 2)
        return None

    @property
    def normalized_property_type(self) -> str:
        """Normalize property type to standard lower-case keys."""
        if self.property_type:
            val = self.property_type.lower().strip()
            if "room" in val or "kamer" in val:
                return "room"
            if "studio" in val:
                return "studio"
            if "appartement" in val or "apartment" in val or "flat" in val:
                return "apartment"
            if "house" in val or "woonhuis" in val:
                return "house"
            if "anti-squat" in val or "antikraak" in val:
                return "anti-squat"
        
        # Fallback to title inference
        title_lower = self.title.lower()
        if "kamer" in title_lower or "room" in title_lower:
            return "room"
        if "studio" in title_lower:
            return "studio"
        if "appartement" in title_lower or "apartment" in title_lower:
            return "apartment"
        
        return "other"

    @property
    def city(self) -> str:
        """Extract city name from location."""
        location_text = self.location.strip()
        if not location_text:
            return ""
        # Get last part of comma-separated location
        parts = [p.strip() for p in location_text.split(",") if p.strip()]
        if not parts:
            return ""
        return parts[-1].lower()

    @property
    def normalized_furnished(self) -> Optional[str]:
        """Normalize furnishing status."""
        if not self.furnished:
            return None
        val = self.furnished.lower()
        if "kaal" in val or "unfurnished" in val or "bare" in val:
            return "unfurnished"
        if "gemeubileerd" in val or "furnished" in val:
            return "furnished"
        if "gestoffeerd" in val or "upholstered" in val or "decorated" in val:
            return "upholstered"
        return None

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

        # English translation for furnished
        furnish_text = None
        if self.normalized_furnished == "furnished":
            furnish_text = "Furnished"
        elif self.normalized_furnished == "upholstered":
            furnish_text = "Decorated"
        elif self.normalized_furnished == "unfurnished":
            furnish_text = "Unfurnished (Bare)"

        if furnish_text:
            fields.append({"name": "🛋️ Interior", "value": furnish_text, "inline": True})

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


def normalize_filter_value(value: str) -> str:
    """Normalize free-form filter values for comparisons."""
    cleaned = value.strip().lower().replace("_", " ")
    if "anti squat" not in cleaned and "anti-squat" not in cleaned:
        cleaned = cleaned.replace("-", " ")
    cleaned = re.sub(r"\s+", " ", cleaned)
    aliases = {
        "the hague": "den haag",
        "denhaag": "den haag",
        "s gravenhage": "den haag",
    }
    return aliases.get(cleaned, cleaned)


def slugify_landmark_name(name: str) -> str:
    """Convert human name to a URL/ID friendly slug."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def parse_coordinate_text(text: str) -> Optional[tuple[float, float]]:
    """Parse comma-separated lat/lon string."""
    try:
        parts = text.split(",")
        if len(parts) != 2:
            return None
        return (float(parts[0].strip()), float(parts[1].strip()))
    except (ValueError, TypeError):
        return None


@dataclass
class SharedLandmark:
    """A named geographic location for distance-based filtering."""
    name: str
    query: str
    latitude: float
    longitude: float
    key: str = field(default="")

    def __post_init__(self):
        if not self.key:
            self.key = slugify_landmark_name(self.name)

    @property
    def coordinates(self) -> tuple[float, float]:
        return (self.latitude, self.longitude)

    @classmethod
    def from_dict(cls, data: dict) -> "SharedLandmark":
        return cls(
            name=data["name"],
            query=data["query"],
            latitude=float(data["latitude"]),
            longitude=float(data["longitude"]),
            key=data.get("key", ""),
        )

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "query": self.query,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "key": self.key,
        }

    @staticmethod
    def default_landmarks() -> list["SharedLandmark"]:
        """Return built-in landmarks."""
        return [
            SharedLandmark(
                name="TU Delft",
                query="TU Delft, Mekelweg 5, Delft",
                latitude=52.0021,
                longitude=4.3733,
                key="tu-delft",
            ),
            SharedLandmark(
                name="Rotterdam Business School",
                query="Burgemeester Oudlaan 50, Rotterdam",
                latitude=51.919512,
                longitude=4.524259,
                key="rotterdam-business-school",
            ),
        ]


def estimate_distance_to_reference(
    location: str,
    fallback_location: Optional[str] = None,
    reference_location: Optional[str] = None,
    reference_coordinates: Optional[tuple[float, float]] = None,
) -> Optional[float]:
    """Calculate distance to a specific reference point."""
    if not reference_coordinates:
        if not reference_location:
            return None
        reference_coordinates = geocode_address(reference_location)
    
    if not reference_coordinates:
        return None

    # Geocode listing
    listing_coords = geocode_address(location)
    if not listing_coords and fallback_location:
        listing_coords = geocode_address(fallback_location)
    
    if not listing_coords:
        return None

    return round(haversine_distance(
        listing_coords[0], listing_coords[1],
        reference_coordinates[0], reference_coordinates[1]
    ), 2)


@dataclass
class UserHousingFilter:
    """Per-user housing alert preferences for one Discord channel."""
    user_id: int
    channel_id: int
    name: str = "Default"
    property_types: list[str] = field(default_factory=list)
    cities: list[str] = field(default_factory=list)
    furnished: Optional[str] = None
    max_price: Optional[int] = None
    min_area: Optional[int] = None
    min_bedrooms: Optional[int] = None
    max_price_per_room: Optional[int] = None
    max_price_per_bedroom: Optional[int] = None
    reference_landmark_key: Optional[str] = None
    reference_location: Optional[str] = None
    reference_latitude: Optional[float] = None
    reference_longitude: Optional[float] = None
    max_distance_km: Optional[float] = None
    enabled: bool = False

    def normalize(self) -> "UserHousingFilter":
        """Normalize filter values."""
        self.property_types = sorted({normalize_filter_value(p) for p in self.property_types if p})
        self.cities = sorted({normalize_filter_value(c) for c in self.cities if c})
        if self.furnished:
            self.furnished = normalize_filter_value(self.furnished)
        return self

    def matches(self, listing: HousingListing) -> bool:
        """Check if a listing matches this filter."""
        if not self.enabled:
            return False

        if self.property_types and listing.normalized_property_type not in self.property_types:
            return False

        if self.cities and listing.city not in self.cities:
            return False

        if self.furnished and listing.normalized_furnished != self.furnished:
            return False

        if self.max_price is not None:
            price = listing.numeric_price
            if price is None or price > self.max_price:
                return False

        if self.min_area is not None:
            area = listing.numeric_area
            if area is None or area < self.min_area:
                return False

        if self.min_bedrooms is not None:
            beds = listing.effective_bedrooms
            if beds is None or beds < self.min_bedrooms:
                return False

        if self.max_price_per_bedroom is not None:
            ppb = listing.price_per_bedroom
            if ppb is None or ppb > self.max_price_per_bedroom:
                return False

        if self.reference_location and self.max_distance_km is not None:
            dist = estimate_distance_to_reference(
                location=listing.location,
                fallback_location=listing.title_with_city(),
                reference_location=self.reference_location,
                reference_coordinates=self.reference_coordinates,
            )
            if dist is None or dist > self.max_distance_km:
                return False

        return True

    @property
    def reference_coordinates(self) -> Optional[tuple[float, float]]:
        if self.reference_latitude is not None and self.reference_longitude is not None:
            return (self.reference_latitude, self.reference_longitude)
        return None

    def to_dict(self) -> dict:
        from dataclasses import asdict
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "UserHousingFilter":
        # Handle field names carefully
        return cls(**data)

    def summary_lines(self) -> list[str]:
        """Human-readable summary lines for Discord embeds."""
        lines = []
        lines.append(f"Filter Name: **{self.name}**")
        lines.append(
            f"Property types: {', '.join(value.title() for value in self.property_types) if self.property_types else 'Any'}"
        )
        lines.append(
            f"Cities: {', '.join(value.title() for value in self.cities) if self.cities else 'Any'}"
        )
        
        furnish_text = "Any"
        if self.furnished == "furnished": furnish_text = "Furnished"
        elif self.furnished == "upholstered": furnish_text = "Decorated"
        elif self.furnished == "unfurnished": furnish_text = "Unfurnished (Bare)"
        lines.append(f"Interior: {furnish_text}")

        lines.append(f"Max price: €{self.max_price}" if self.max_price is not None else "Max price: Any")
        lines.append(f"Min area: {self.min_area} m²" if self.min_area is not None else "Min area: Any")
        lines.append(f"Min bedrooms: {self.min_bedrooms}" if self.min_bedrooms is not None else "Min bedrooms: Any")
        lines.append(f"Max price/bedroom: €{self.max_price_per_bedroom}" if self.max_price_per_bedroom is not None else "Max €/bed: Any")
        
        if self.reference_location and self.max_distance_km is not None:
            lines.append(f"Distance: within {self.max_distance_km:g} km of {self.reference_location}")
        else:
            lines.append("Distance: Any")
        return lines
