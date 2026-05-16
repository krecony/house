"""
Test script: scrape Rotterdam listings and filter by
  - within 2 km of Erasmus University Rotterdam
  - max price per bedroom ≤ €1000
"""

from __future__ import annotations

import asyncio
import sys
from typing import Optional

from house_scraper.scrapers import (
    KamernetScraper,
    ParariusScraper,
    HousingAnywhereScraper,
    HuurwoningenScraper,
    HuurzoneScraper,
)
from house_scraper.geocoding import geocode_address
from house_scraper.models import haversine_distance, HousingListing

# ── Filter parameters ──────────────────────────────────────────────────────────
CITY              = "rotterdam"
REFERENCE_NAME    = "Erasmus University Rotterdam"
REFERENCE_QUERY   = "Erasmus University Rotterdam, Burgemeester Oudlaan 50, Rotterdam"
MAX_DISTANCE_KM   = 2.0
MAX_PRICE_PER_BED = 1000          # €/bedroom
MAX_PRICE_GLOBAL  = 3000          # generous upper bound for the scraper URL
# ──────────────────────────────────────────────────────────────────────────────


def fmt_result(listing: HousingListing, distance_km: Optional[float]) -> str:
    parts = [
        f"  🏠  {listing.title}",
        f"  📍  {listing.location}",
        f"  💰  {listing.price}",
    ]
    if listing.area:
        parts.append(f"  📐  {listing.area}")
    if listing.effective_bedrooms is not None:
        parts.append(f"  🛏️   {listing.effective_bedrooms} bedroom(s)")
    if listing.price_per_bedroom is not None:
        parts.append(f"  💶  €{listing.price_per_bedroom:.0f}/bedroom")
    if distance_km is not None:
        parts.append(f"  🎓  {distance_km:.2f} km from {REFERENCE_NAME}")
    if listing.furnished:
        parts.append(f"  🛋️   {listing.furnished}")
    if listing.rental_period:
        parts.append(f"  📆  {listing.rental_period}")
    parts.append(f"  🔗  {listing.url}")
    return "\n".join(parts)


async def test_scraper(
    scraper,
    search_params: dict,
    ref_coords: tuple,
) -> list:
    """Run one scraper and return filtered listings with their distances."""
    print(f"\n{'─'*60}")
    print(f"  Scraper : {scraper.name} ({scraper.instance_name})")
    print(f"  URL     : {scraper.get_search_url(**search_params)}")
    print(f"{'─'*60}")

    try:
        listings = await scraper.fetch_listings(**search_params)
    except Exception as exc:
        print(f"  ❌ fetch failed: {exc}")
        return []

    print(f"  Raw results fetched : {len(listings)}")

    passed: list = []
    skipped_price = 0
    skipped_dist  = 0
    skipped_nogeo = 0

    for listing in listings:
        # ── Price-per-bedroom filter ──────────────────────────────────────────
        ppb = listing.price_per_bedroom
        if ppb is not None and ppb > MAX_PRICE_PER_BED:
            skipped_price += 1
            continue

        # ── Distance filter ──────────────────────────────────────────────────
        coords = geocode_address(listing.location) or geocode_address(listing.title_with_city())
        if coords is None:
            # Can't verify distance → include with a note
            skipped_nogeo += 1
            passed.append((listing, None))
            continue

        dist = haversine_distance(coords[0], coords[1], ref_coords[0], ref_coords[1])
        if dist > MAX_DISTANCE_KM:
            skipped_dist += 1
            continue

        passed.append((listing, round(dist, 2)))

    print(f"  Passed filter       : {len(passed)}")
    print(f"  Skipped (price/bed) : {skipped_price}")
    print(f"  Skipped (distance)  : {skipped_dist}")
    print(f"  Kept (no geocode)   : {skipped_nogeo}")

    return passed


async def main():
    print("=" * 60)
    print("  House Scraper — Rotterdam Filter Test")
    print(f"  Reference : {REFERENCE_NAME}")
    print(f"  Radius    : {MAX_DISTANCE_KM} km")
    print(f"  Max €/bed : €{MAX_PRICE_PER_BED}")
    print("=" * 60)

    # ── Geocode the reference location ───────────────────────────────────────
    print(f"\nGeocoding '{REFERENCE_QUERY}'…")
    ref_coords = geocode_address(REFERENCE_QUERY)
    if not ref_coords:
        print("  ❌ Could not geocode reference location — aborting.")
        sys.exit(1)
    print(f"  ✅ Coordinates: {ref_coords[0]:.5f}, {ref_coords[1]:.5f}")

    search_params = dict(city=CITY, max_price=MAX_PRICE_GLOBAL)

    scrapers = [
        KamernetScraper(timeout=30, max_retries=2, instance_name="test-kamernet"),
        ParariusScraper(timeout=30, max_retries=2, instance_name="test-pararius"),
        HousingAnywhereScraper(timeout=30, max_retries=2, instance_name="test-housinganywhere"),
        HuurwoningenScraper(timeout=30, max_retries=2, instance_name="test-huurwoningen"),
        HuurzoneScraper(timeout=30, max_retries=2, instance_name="test-huurzone"),
    ]

    all_passed: list = []

    for scraper in scrapers:
        results = await test_scraper(scraper, search_params, ref_coords)
        for listing, dist in results:
            all_passed.append((scraper.name, listing, dist))

    # ── Summary ───────────────────────────────────────────────────────────────
    print(f"\n{'='*60}")
    print(f"  MATCHING LISTINGS  ({len(all_passed)} total across all scrapers)")
    print(f"{'='*60}")

    if not all_passed:
        print("\n  No listings matched the combined filters.")
    else:
        # Sort by distance (None last), then price/bed
        all_passed.sort(key=lambda t: (t[2] is None, t[2] or 999, t[1].price_per_bedroom or 999))
        for source, listing, dist in all_passed:
            print(f"\n  [{source.upper()}]")
            print(fmt_result(listing, dist))

    print(f"\n{'='*60}")
    print("  Done.")


if __name__ == "__main__":
    asyncio.run(main())
