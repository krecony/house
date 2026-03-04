"""Data models for housing listings."""

import re
from dataclasses import dataclass, field
from datetime import datetime
from math import radians, sin, cos, sqrt, atan2
from typing import Optional

from house_scraper.system_info import get_footer_text


# TU Delft campus coordinates (Aula/EWI building area)
TU_DELFT_LAT = 52.0021
TU_DELFT_LON = 4.3733

# Detailed postal code to coordinates mapping (4-digit Dutch postal codes)
# Format: postal_code -> (latitude, longitude)
POSTAL_CODE_COORDINATES = {
    # Delft (26xx)
    2611: (52.0116, 4.3571),  # Centrum-Oost
    2612: (52.0070, 4.3700),  # TU Wijk/Heilige Land - very close to campus
    2613: (52.0050, 4.3850),  # Technopolis/Delfgauw
    2614: (52.0200, 4.3600),  # Delft Noord
    2615: (52.0180, 4.3450),  # Delft Centrum-West
    2616: (51.9950, 4.3550),  # Delft Zuid/Tanthof
    2618: (52.0020, 4.3280),  # Delft Westerkwartier
    2622: (52.0050, 4.3600),  # Voorhof-Laag
    2623: (52.0100, 4.3550),  # Buitenhof
    2624: (52.0130, 4.3680),  # Poptahof/Voorhof-Hoogbouw
    2625: (52.0080, 4.3480),  # Delft West
    2626: (51.9980, 4.3400),  # Tanthof-West
    2627: (51.9920, 4.3500),  # Tanthof-Oost
    2628: (52.0000, 4.3750),  # TU Delft Campus (Mekelpark)
    2629: (52.0060, 4.3850),  # TU Science Park
    
    # Den Haag (25xx)
    2500: (52.0705, 4.3007),  # Den Haag Centrum
    2501: (52.0750, 4.3100),  # Centrum
    2502: (52.0800, 4.3000),  # Duinoord
    2503: (52.0650, 4.2900),  # Scheveningen
    2504: (52.0600, 4.2850),  # Belgisch Park
    2505: (52.0550, 4.3000),  # Archipelbuurt
    2506: (52.0700, 4.3200),  # Stationsbuurt
    2507: (52.0650, 4.3250),  # Rivierenbuurt
    2508: (52.0600, 4.3150),  # Zeeheldenkwartier
    2509: (52.0750, 4.3350),  # Bezuidenhout
    2511: (52.0780, 4.3100),  # Centrum
    2512: (52.0800, 4.3200),  # Willemspark
    2513: (52.0720, 4.3000),  # Statenkwartier
    2514: (52.0680, 4.3050),  # Duinoord
    2515: (52.0630, 4.3100),  # Zeeheldenkwartier
    2516: (52.0580, 4.3200),  # Schilderswijk
    2517: (52.0700, 4.2900),  # Archipelbuurt
    2518: (52.0650, 4.2950),  # Van Stolkpark
    2521: (52.0450, 4.3100),  # Laakkwartier
    2522: (52.0400, 4.3200),  # Binckhorst
    2523: (52.0550, 4.3300),  # Transvaal
    2524: (52.0500, 4.3350),  # Schilderswijk
    2525: (52.0600, 4.3400),  # Laak
    2526: (52.0550, 4.3450),  # Spoorwijk
    2531: (52.0350, 4.3400),  # Wateringse Veld
    2532: (52.0300, 4.3500),  # Ypenburg
    2533: (52.0380, 4.3550),  # Leidschenveen
    2541: (52.0700, 4.3500),  # Haagse Hout
    2542: (52.0750, 4.3400),  # Bezuidenhout
    2543: (52.0800, 4.3500),  # Marlot
    2544: (52.0850, 4.3450),  # Benoordenhout
    2545: (52.0900, 4.3400),  # Benoordenhout
    2551: (52.0750, 4.2800),  # Kijkduin
    2552: (52.0700, 4.2750),  # Loosduinen
    2553: (52.0650, 4.2700),  # Bohemen
    2554: (52.0600, 4.2750),  # Waldeck
    2555: (52.0550, 4.2800),  # Kraayenstein
    2561: (52.0500, 4.3000),  # Moerwijk
    2562: (52.0450, 4.2950),  # Morgenstond
    2563: (52.0400, 4.3000),  # Bouwlust
    2564: (52.0350, 4.3100),  # Vrederust
    2565: (52.0300, 4.3150),  # Escamp
    2571: (52.0250, 4.3250),  # Wateringseveld
    2572: (52.0200, 4.3300),  # Ypenburg
    2573: (52.0230, 4.3400),  # Leidschenveen
    2574: (52.0280, 4.3450),  # Leidschenveen-Noord
    2581: (52.1000, 4.2700),  # Scheveningen Haven
    2582: (52.1050, 4.2750),  # Scheveningen Bad
    2583: (52.0950, 4.2800),  # Scheveningen Dorp
    2584: (52.0900, 4.2850),  # Belgisch Park
    2585: (52.0850, 4.2900),  # Oostduinen
    2586: (52.1100, 4.2800),  # Scheveningen
    2587: (52.0950, 4.2950),  # Duindorp
    2591: (52.0850, 4.3050),  # Statenkwartier
    2592: (52.0800, 4.3100),  # Nassaubuurt
    2593: (52.0750, 4.3150),  # Archipelbuurt
    2594: (52.0700, 4.3200),  # Stationsbuurt
    2595: (52.0650, 4.3300),  # Haagse Hout
    2596: (52.0820, 4.3250),  # Bezuidenhout
    2597: (52.0780, 4.3300),  # Haagse Hout
    
    # Rotterdam (30xx - 31xx)
    3000: (51.9244, 4.4777),  # Rotterdam Centrum
    3011: (51.9200, 4.4700),  # Centrum
    3012: (51.9180, 4.4750),  # Cool
    3013: (51.9220, 4.4850),  # Stadsdriehoek
    3014: (51.9150, 4.4800),  # Oude Westen
    3015: (51.9100, 4.4750),  # Middelland
    3016: (51.9050, 4.4700),  # Nieuwe Westen
    3021: (51.9280, 4.4600),  # Delfshaven
    3022: (51.9250, 4.4550),  # Bospolder
    3023: (51.9200, 4.4500),  # Tussendijken
    3024: (51.9150, 4.4450),  # Spangen
    3025: (51.9100, 4.4400),  # Oud-Mathenesse
    3026: (51.9180, 4.4350),  # Schiemond
    3027: (51.9230, 4.4400),  # Witte Dorp
    3028: (51.9280, 4.4450),  # Nieuw-Mathenesse
    3029: (51.9320, 4.4500),  # Schiedam-Noord
    3031: (51.9350, 4.4600),  # Overschie
    3032: (51.9400, 4.4650),  # Noord
    3033: (51.9450, 4.4700),  # Blijdorp
    3034: (51.9500, 4.4750),  # Bergpolder
    3035: (51.9300, 4.4750),  # Agniesebuurt
    3036: (51.9350, 4.4800),  # Provenierswijk
    3037: (51.9400, 4.4850),  # Liskwartier
    3038: (51.9320, 4.4850),  # Oude Noorden
    3039: (51.9380, 4.4900),  # Blijdorp-Noord
    3041: (51.9500, 4.4850),  # Schiebroek
    3042: (51.9550, 4.4900),  # Hillegersberg
    3043: (51.9480, 4.5000),  # Kleiwegkwartier
    3044: (51.9530, 4.5050),  # Molenlaankwartier
    3045: (51.9580, 4.5100),  # Hillegersberg-Noord
    3046: (51.9450, 4.5150),  # Terbregge
    3047: (51.9520, 4.5200),  # Ommoord
    3051: (51.9150, 4.5000),  # Kralingen
    3052: (51.9200, 4.5050),  # Kralingen-Oost
    3053: (51.9100, 4.5100),  # Struisenburg
    3054: (51.9050, 4.5150),  # De Esch
    3055: (51.9000, 4.5200),  # Kralingse Veer
    3056: (51.9080, 4.5250),  # Prinsenland
    3059: (51.9130, 4.5300),  # Nesselande
    3061: (51.8950, 4.4800),  # Feijenoord
    3062: (51.8900, 4.4850),  # Noordereiland
    3063: (51.8850, 4.4900),  # Kop van Zuid
    3064: (51.8800, 4.4950),  # Katendrecht
    3065: (51.8750, 4.5000),  # Bloemhof
    3071: (51.8700, 4.5050),  # IJsselmonde
    3072: (51.8650, 4.5100),  # Oud-IJsselmonde
    3073: (51.8600, 4.5150),  # Lombardijen
    3074: (51.8550, 4.5200),  # Groot-IJsselmonde
    3075: (51.8500, 4.5250),  # Beverwaard
    3076: (51.8450, 4.5300),  # Barendrecht-Noord
    3077: (51.8850, 4.5100),  # Charlois
    3078: (51.8800, 4.5150),  # Carnisse
    3079: (51.8750, 4.5200),  # Zuidwijk
    3081: (51.8700, 4.4700),  # Pernis
    3082: (51.8650, 4.4650),  # Hoogvliet-West
    3083: (51.8600, 4.4600),  # Hoogvliet-Noord
    3084: (51.8550, 4.4550),  # Hoogvliet-Zuid
    3085: (51.8750, 4.4550),  # Heijplaat
    3086: (51.8700, 4.4500),  # Europoort
    
    # Leiden area (23xx)
    2300: (52.1601, 4.4970),  # Leiden Centrum
    2311: (52.1580, 4.4900),  # Binnenstad
    2312: (52.1620, 4.4920),  # Pieterswijk
    2313: (52.1650, 4.4880),  # Transvaal
    2314: (52.1600, 4.4800),  # Professorenwijk
    2315: (52.1550, 4.4750),  # Bos- en Gasthuiskwartier
    2316: (52.1500, 4.4850),  # Tuinstadwijk
    2317: (52.1450, 4.4900),  # Stationsdistrict
    2318: (52.1700, 4.5000),  # Rijnsburgerweg
    2321: (52.1400, 4.4950),  # De Kooi
    2322: (52.1350, 4.4850),  # Meerburg
    2323: (52.1750, 4.4800),  # Leiderdorp
    2324: (52.1800, 4.4750),  # Leiderdorp
    2331: (52.1480, 4.4600),  # Cronestein
    2332: (52.1430, 4.4550),  # Stevenshof
    2333: (52.1380, 4.4600),  # De Mors
    2334: (52.1520, 4.4650),  # Roodenburgerdistrict
    2341: (52.1600, 4.5100),  # Oegstgeest
    2342: (52.1650, 4.5150),  # Oegstgeest
    2343: (52.1700, 4.5200),  # Oegstgeest
    
    # Rijswijk (22xx)
    2280: (52.0367, 4.3267),  # Rijswijk
    2281: (52.0350, 4.3200),  # Rijswijk Centrum
    2282: (52.0400, 4.3300),  # Te Werve
    2283: (52.0300, 4.3350),  # Oud Rijswijk
    2284: (52.0250, 4.3400),  # Steenvoorde
    2285: (52.0420, 4.3400),  # Hoornwijck
    2286: (52.0350, 4.3450),  # 't Haantje
    2287: (52.0380, 4.3150),  # Leeuwendaal
    2288: (52.0320, 4.3100),  # Cromvliet
    2289: (52.0280, 4.3250),  # Bomenbuurt
    
    # Schiedam (31xx)
    3100: (51.9194, 4.3894),  # Schiedam Centrum
    3111: (51.9200, 4.3850),  # Centrum
    3112: (51.9250, 4.3900),  # Gorzen
    3113: (51.9150, 4.3950),  # Oost
    3114: (51.9100, 4.4000),  # Groenoord
    3115: (51.9050, 4.4050),  # Woudhoek
    3116: (51.9000, 4.3900),  # Spaland
    3117: (51.9130, 4.3800),  # Nieuwland
    3118: (51.9180, 4.3750),  # West-Frankeland
    3119: (51.9230, 4.3700),  # 's-Graveland
    3121: (51.9280, 4.3800),  # Kethel
    3122: (51.9330, 4.3850),  # Kethel-Zuid
    3123: (51.9380, 4.3900),  # Groenoord-Noord
    3124: (51.9300, 4.3950),  # Woudhoek-Noord
    3125: (51.9350, 4.4000),  # Nieuwland-Noord
    
    # Voorburg/Leidschendam (22xx)
    2270: (52.0700, 4.3600),  # Voorburg
    2271: (52.0650, 4.3650),  # Voorburg Midden
    2272: (52.0600, 4.3700),  # Voorburg-Noord
    2273: (52.0750, 4.3700),  # Voorburg-West
    2274: (52.0680, 4.3550),  # Essesteijn
    2275: (52.0720, 4.3500),  # Park Leeuwenbergh
    
    # Zoetermeer (27xx)
    2700: (52.0575, 4.4931),  # Zoetermeer Centrum
    2701: (52.0600, 4.5000),  # Stadscentrum
    2702: (52.0550, 4.5050),  # Dorp
    2711: (52.0500, 4.4850),  # Palenstein
    2712: (52.0450, 4.4900),  # Buytenwegh
    2713: (52.0520, 4.4950),  # Noordhove
    2715: (52.0650, 4.5100),  # Seghwaert
    2716: (52.0700, 4.5050),  # Seghwaert-Noord
    2717: (52.0750, 4.5000),  # Meerzicht
    2718: (52.0630, 4.4800),  # Driemanspolder
    2719: (52.0580, 4.4750),  # De Leyens
    2721: (52.0400, 4.5000),  # Oosterheem
    2722: (52.0350, 4.5050),  # Rokkeveen
    2723: (52.0480, 4.5100),  # Rokkeveen-West
    2724: (52.0530, 4.5150),  # Rokkeveen-Oost
    2725: (52.0580, 4.5200),  # Den Hoorn
    2726: (52.0630, 4.5250),  # Den Hoorn-Noord
    2727: (52.0680, 4.5300),  # Nootdorp-Noord
}

# City center coordinates as fallback
CITY_COORDINATES = {
    "delft": (52.0116, 4.3571),
    "den haag": (52.0705, 4.3007),
    "the hague": (52.0705, 4.3007),
    "rotterdam": (51.9244, 4.4777),
    "leiden": (52.1601, 4.4970),
    "amsterdam": (52.3676, 4.9041),
    "utrecht": (52.0907, 5.1214),
    "zoetermeer": (52.0575, 4.4931),
    "rijswijk": (52.0367, 4.3267),
    "voorburg": (52.0700, 4.3600),
    "schiedam": (51.9194, 4.3894),
    "vlaardingen": (51.9125, 4.3419),
    "dordrecht": (51.8133, 4.6901),
    "gouda": (52.0115, 4.7104),
    "alphen aan den rijn": (52.1293, 4.6577),
    "wassenaar": (52.1456, 4.4011),
    "leidschendam": (52.0833, 4.3833),
    "nootdorp": (52.0450, 4.3950),
    "pijnacker": (52.0200, 4.4300),
}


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


def estimate_distance_to_tu_delft(location: str) -> Optional[float]:
    """
    Estimate distance from a location to TU Delft campus.
    
    Uses postal code lookup for accurate distances, falls back to city center.
    Returns distance in kilometers or None if location unknown.
    """
    # Try to extract 4-digit postal code first (most accurate)
    postal_match = re.search(r'\b(\d{4})\s*[A-Za-z]{0,2}\b', location)
    if postal_match:
        postal_code = int(postal_match.group(1))
        
        # Direct lookup in our postal code database
        if postal_code in POSTAL_CODE_COORDINATES:
            lat, lon = POSTAL_CODE_COORDINATES[postal_code]
            return round(haversine_distance(lat, lon, TU_DELFT_LAT, TU_DELFT_LON), 1)
        
        # Try to find nearest known postal code (within same area)
        base_code = (postal_code // 10) * 10  # Round to nearest 10
        for offset in range(10):
            if base_code + offset in POSTAL_CODE_COORDINATES:
                lat, lon = POSTAL_CODE_COORDINATES[base_code + offset]
                return round(haversine_distance(lat, lon, TU_DELFT_LAT, TU_DELFT_LON), 1)
            if base_code - offset in POSTAL_CODE_COORDINATES:
                lat, lon = POSTAL_CODE_COORDINATES[base_code - offset]
                return round(haversine_distance(lat, lon, TU_DELFT_LAT, TU_DELFT_LON), 1)
    
    # Fall back to city name matching
    location_lower = location.lower()
    for city, (lat, lon) in CITY_COORDINATES.items():
        if city in location_lower:
            return round(haversine_distance(lat, lon, TU_DELFT_LAT, TU_DELFT_LON), 1)
    
    return None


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
    available_from: Optional[str] = None
    rental_period: Optional[str] = None
    furnished: Optional[str] = None
    scraped_at: datetime = field(default_factory=datetime.now)

    @property
    def distance_to_campus(self) -> Optional[float]:
        """Estimate distance to TU Delft campus in km."""
        return estimate_distance_to_tu_delft(self.location)

    def __hash__(self) -> int:
        """Hash based on unique ID and source."""
        return hash((self.id, self.source))

    def __eq__(self, other: object) -> bool:
        """Equality based on unique ID and source."""
        if not isinstance(other, HousingListing):
            return NotImplemented
        return self.id == other.id and self.source == other.source

    def to_discord_embed_dict(self) -> dict:
        """Convert listing to Discord embed format."""
        fields = [
            {"name": "📍 Location", "value": self.location, "inline": True},
            {"name": "💰 Price", "value": self.price, "inline": True},
        ]

        if self.area:
            fields.append({"name": "📐 Area", "value": self.area, "inline": True})

        if self.bedrooms is not None:
            fields.append(
                {"name": "🛏️ Bedrooms", "value": str(self.bedrooms), "inline": True}
            )

        if self.property_type:
            fields.append(
                {"name": "🏠 Type", "value": self.property_type, "inline": True}
            )

        # Combine available_from and rental_period into availability range
        if self.available_from or self.rental_period:
            start = self.available_from or "Unknown"
            end = self.rental_period or "Unknown"
            availability_range = f"{start} - {end}"
            fields.append(
                {"name": "📅 Availability", "value": availability_range, "inline": True}
            )

        distance = self.distance_to_campus
        if distance is not None:
            fields.append(
                {"name": "🎓 Distance to TU Delft", "value": f"{distance} km", "inline": True}
            )

        embed = {
            "title": self.title[:256],  # Discord title limit
            "url": self.url,
            "description": (
                self.description[:4096] if self.description else None
            ),  # Discord limit
            "color": self._get_source_color(),
            "fields": fields,
            "footer": {"text": f"{get_footer_text()} | {self.source}"},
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
