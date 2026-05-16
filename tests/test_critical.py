"""
Critical unit tests for the house-scraper bot.

Run with:  PYTHONPATH=src python -m pytest tests/ -v
"""
from __future__ import annotations

import json
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from house_scraper.models import (
    HousingListing,
    UserHousingFilter,
    haversine_distance,
    normalize_filter_value,
    SharedLandmark,
)
from house_scraper.persistence import SeenListingsCache
from house_scraper.scrapers import (
    KamernetScraper,
    ParariusScraper,
    HousingAnywhereScraper,
    HuurwoningenScraper,
)
from house_scraper.bot import normalize_city_query, HousingBot


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_listing(**overrides) -> HousingListing:
    defaults = dict(
        id="abc123",
        title="Room on Teststraat",
        url="https://example.com/listing/1",
        source="kamernet",
        location="Teststraat 10, Rotterdam",
        price="€800/m (incl.)",
    )
    defaults.update(overrides)
    return HousingListing(**defaults)


# ===========================================================================
# 1. Math / distance
# ===========================================================================

class TestHaversineDistance:
    """haversine_distance must return correct results for known pairs."""

    def test_same_point_is_zero(self):
        assert haversine_distance(51.9, 4.5, 51.9, 4.5) == pytest.approx(0.0, abs=1e-6)

    def test_rotterdam_to_delft_approx_16km(self):
        # Rotterdam centre ↔ Delft centre — real distance ≈ 13 km
        dist = haversine_distance(51.9225, 4.4791, 52.0116, 4.3571)
        assert 11.0 < dist < 15.0

    def test_rsm_to_blaak_approx_3_5km(self):
        # Rotterdam School of Management ↔ Blaak
        dist = haversine_distance(
            51.919512, 4.524259,   # RSM
            51.9200,   4.4887,    # Blaak (approx)
        )
        assert 2.0 < dist < 5.0

    def test_symmetry(self):
        d1 = haversine_distance(51.9, 4.5, 52.0, 4.6)
        d2 = haversine_distance(52.0, 4.6, 51.9, 4.5)
        assert d1 == pytest.approx(d2, rel=1e-6)


# ===========================================================================
# 2. HousingListing properties
# ===========================================================================

class TestHousingListingProperties:
    def test_numeric_price_euros(self):
        listing = make_listing(price="€850/m (incl.)")
        assert listing.numeric_price == 850

    def test_numeric_price_with_dot_thousands(self):
        listing = make_listing(price="€1.200/m")
        assert listing.numeric_price == 1200

    def test_numeric_price_none_when_no_euro(self):
        listing = make_listing(price="Price on request")
        assert listing.numeric_price is None

    def test_numeric_area(self):
        listing = make_listing(area="22 m²")
        assert listing.numeric_area == 22

    def test_effective_bedrooms_explicit(self):
        listing = make_listing(bedrooms=3)
        assert listing.effective_bedrooms == 3

    def test_effective_bedrooms_room_implies_1(self):
        listing = make_listing(property_type="Room", bedrooms=None)
        assert listing.effective_bedrooms == 1

    def test_price_per_bedroom(self):
        listing = make_listing(price="€900/m", property_type="Room")
        assert listing.price_per_bedroom == pytest.approx(900.0)

    def test_price_per_bedroom_none_when_no_bedrooms(self):
        listing = make_listing(price="€2000/m", bedrooms=None, property_type="Apartment")
        assert listing.price_per_bedroom is None

    def test_normalized_property_type_from_field(self):
        listing = make_listing(property_type="Apartment")
        assert listing.normalized_property_type == "apartment"

    def test_normalized_property_type_inferred_from_title(self):
        listing = make_listing(title="Studio on Hoflaan", property_type=None)
        assert listing.normalized_property_type == "studio"

    def test_title_with_city_appends_city(self):
        listing = make_listing(title="Nice Room", location="Weena, Rotterdam")
        assert "Rotterdam" in listing.title_with_city()

    def test_title_with_city_no_duplicate(self):
        listing = make_listing(title="Room in Rotterdam", location="Rotterdam")
        result = listing.title_with_city()
        assert result.count("Rotterdam") == 1

    def test_city_extraction(self):
        listing = make_listing(location="Weena 1, Rotterdam")
        assert listing.city == "rotterdam"

    def test_source_color_pararius(self):
        listing = make_listing(source="pararius")
        assert listing._get_source_color() == 0x00A651

    def test_source_color_default(self):
        listing = make_listing(source="unknown_source")
        assert listing._get_source_color() == 0x5865F2


# ===========================================================================
# 3. UserHousingFilter.matches()
# ===========================================================================

class TestUserHousingFilterMatches:
    BASE_FILTER = dict(user_id=1, channel_id=100)

    def _filter(self, **kwargs) -> UserHousingFilter:
        params = {**self.BASE_FILTER, **kwargs, "enabled": True}
        return UserHousingFilter(**params)

    def test_disabled_filter_never_matches(self):
        f = UserHousingFilter(user_id=1, channel_id=100, enabled=False, max_price=2000)
        assert not f.matches(make_listing(price="€500/m"))

    def test_max_price_pass(self):
        f = self._filter(max_price=1000)
        assert f.matches(make_listing(price="€999/m"))

    def test_max_price_fail(self):
        f = self._filter(max_price=1000)
        assert not f.matches(make_listing(price="€1100/m"))

    def test_max_price_unknown_price_excluded(self):
        f = self._filter(max_price=1000)
        assert not f.matches(make_listing(price="Price on request"))

    def test_min_area_pass(self):
        f = self._filter(min_area=20)
        assert f.matches(make_listing(area="25 m²"))

    def test_min_area_fail(self):
        f = self._filter(min_area=20)
        assert not f.matches(make_listing(area="10 m²"))

    def test_property_type_pass(self):
        f = self._filter(property_types=["room"])
        assert f.matches(make_listing(property_type="Room"))

    def test_property_type_fail(self):
        f = self._filter(property_types=["room"])
        assert not f.matches(make_listing(property_type="Apartment"))

    def test_city_filter_pass(self):
        f = self._filter(cities=["rotterdam"])
        assert f.matches(make_listing(location="Weena 1, Rotterdam"))

    def test_city_filter_fail(self):
        f = self._filter(cities=["rotterdam"])
        assert not f.matches(make_listing(location="Binnenhof, Den Haag"))

    def test_max_price_per_bedroom(self):
        f = self._filter(max_price_per_bedroom=1000)
        # Room at €900 → price/bed = 900 → pass
        assert f.matches(make_listing(price="€900/m", property_type="Room"))
        # Apartment at €3000, 2 beds → price/bed = 1500 → fail
        assert not f.matches(make_listing(price="€3000/m", bedrooms=2, property_type="Apartment"))

    def test_furnished_pass(self):
        f = self._filter(furnished="furnished")
        assert f.matches(make_listing(furnished="Furnished"))

    def test_furnished_fail(self):
        f = self._filter(furnished="furnished")
        assert not f.matches(make_listing(furnished="Unfurnished"))

    def test_no_active_filter_matches_everything(self):
        f = self._filter()  # enabled but no criteria
        assert f.matches(make_listing())

    def test_distance_filter_pass(self):
        # Place listing at RSM, reference also at RSM → 0 km → pass
        f = self._filter(
            reference_location="Rotterdam School of Management",
            reference_latitude=51.919512,
            reference_longitude=4.524259,
            max_distance_km=2.0,
        )
        listing = make_listing(location="Burgemeester Oudlaan 50, Rotterdam")
        # Geocoding is called here; mock it to return RSM coords
        with patch(
            "house_scraper.models.geocode_address",
            return_value=(51.919512, 4.524259),
        ):
            assert f.matches(listing)

    def test_distance_filter_fail(self):
        f = self._filter(
            reference_location="Rotterdam School of Management",
            reference_latitude=51.919512,
            reference_longitude=4.524259,
            max_distance_km=2.0,
        )
        listing = make_listing(location="Central Station, Amsterdam")
        with patch(
            "house_scraper.models.geocode_address",
            return_value=(52.3791, 4.9003),   # Amsterdam Centraal
        ):
            assert not f.matches(listing)


# ===========================================================================
# 4. normalize helpers
# ===========================================================================

class TestNormalizeHelpers:
    def test_the_hague_alias(self):
        assert normalize_filter_value("The Hague") == "den haag"

    def test_anti_squat_normalised(self):
        assert normalize_filter_value("Anti-Squat") == "anti-squat"

    def test_city_query_normalizer(self):
        assert normalize_city_query("The Hague") == "den-haag"
        assert normalize_city_query("Den Haag") == "den-haag"
        assert normalize_city_query("rotterdam") == "rotterdam"


# ===========================================================================
# 5. SeenListingsCache
# ===========================================================================

class TestSeenListingsCache:
    def test_new_ids_are_new(self):
        scraper = KamernetScraper()
        listings = [make_listing(id="a"), make_listing(id="b"), make_listing(id="c")]
        new = scraper.filter_new_listings(listings)
        assert len(new) == 3

    def test_repeated_ids_skipped(self):
        scraper = KamernetScraper()
        listings = [make_listing(id="x")]
        scraper.filter_new_listings(listings)      # mark as seen
        new = scraper.filter_new_listings(listings) # should be empty
        assert new == []

    def test_mark_as_seen_bulk(self):
        scraper = KamernetScraper()
        scraper.mark_as_seen({"id1", "id2"})
        new = scraper.filter_new_listings([make_listing(id="id1")])
        assert new == []

    def test_reset_seen_clears(self):
        scraper = KamernetScraper()
        scraper.filter_new_listings([make_listing(id="z")])
        scraper.reset_seen()
        new = scraper.filter_new_listings([make_listing(id="z")])
        assert len(new) == 1

    def test_cache_persist_and_restore(self, tmp_path):
        cache_file = tmp_path / "seen.json"
        cache = SeenListingsCache(cache_file, max_ids_per_scraper=1000)
        cache.set_seen_ids("kamernet:primary", {"aa", "bb"})
        cache.save()

        cache2 = SeenListingsCache(cache_file, max_ids_per_scraper=1000)
        cache2.load()
        assert cache2.get_seen_ids("kamernet:primary") == {"aa", "bb"}

    def test_cache_max_ids_bounded(self, tmp_path):
        cache_file = tmp_path / "seen.json"
        cache = SeenListingsCache(cache_file, max_ids_per_scraper=5)
        ids = {str(i) for i in range(20)}
        cache.set_seen_ids("s", ids)
        assert len(cache.get_seen_ids("s")) == 5


# ===========================================================================
# 6. Scraper URL generation
# ===========================================================================

class TestScraperUrls:
    def test_kamernet_rotterdam(self):
        url = KamernetScraper().get_search_url(city="rotterdam")
        assert "rotterdam" in url
        assert "kamernet.nl" in url

    def test_kamernet_with_max_price(self):
        url = KamernetScraper().get_search_url(city="delft", max_price=1500)
        assert "1500" in url

    def test_pararius_rotterdam(self):
        url = ParariusScraper().get_search_url(city="rotterdam")
        assert "rotterdam" in url
        assert "pararius.com" in url

    def test_pararius_price_range(self):
        url = ParariusScraper().get_search_url(city="amsterdam", min_price=500, max_price=1200)
        assert "500" in url and "1200" in url

    def test_housinganywhere_delft(self):
        url = HousingAnywhereScraper().get_search_url(city="delft")
        assert "Delft--Netherlands" in url
        assert "housinganywhere.com" in url

    def test_housinganywhere_den_haag_alias(self):
        url = HousingAnywhereScraper().get_search_url(city="den-haag")
        assert "The-Hague" in url

    def test_huurwoningen_rotterdam(self):
        url = HuurwoningenScraper().get_search_url(city="rotterdam")
        assert "rotterdam" in url
        assert "huurwoningen.nl" in url

    def test_huurwoningen_with_price(self):
        url = HuurwoningenScraper().get_search_url(city="delft", max_price=1200)
        assert "price_max=1200" in url


# ===========================================================================
# 7. SharedLandmark defaults
# ===========================================================================

class TestDefaultLandmarks:
    def test_rotterdam_business_school_has_coordinates(self):
        landmarks = SharedLandmark.default_landmarks()
        rsm = next((l for l in landmarks if l.key == "rotterdam-business-school"), None)
        assert rsm is not None
        assert rsm.latitude == pytest.approx(51.919512, abs=0.001)
        assert rsm.longitude == pytest.approx(4.524259, abs=0.001)

    def test_tu_delft_has_coordinates(self):
        landmarks = SharedLandmark.default_landmarks()
        tu = next((l for l in landmarks if l.key == "tu-delft"), None)
        assert tu is not None
        assert tu.coordinates is not None

    def test_all_landmarks_have_keys(self):
        landmarks = SharedLandmark.default_landmarks()
        assert all(l.key for l in landmarks)


# ===========================================================================
# 8. HousingBot._format_interval helper
# ===========================================================================

class TestFormatInterval:
    def test_seconds_below_60(self):
        assert HousingBot._format_interval(45) == "45s"

    def test_exact_minutes(self):
        assert HousingBot._format_interval(300) == "5m"

    def test_minutes_with_remainder(self):
        assert HousingBot._format_interval(90) == "1m 30s"

    def test_exact_hours(self):
        assert HousingBot._format_interval(3600) == "1h"

    def test_hours_with_minutes(self):
        assert HousingBot._format_interval(5400) == "1h 30m"
