"""Main entry point for the housing scraper."""

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from house_scraper.bot import ScraperPipeline, normalize_city_query, run_bot
from house_scraper.config import Settings, create_env_template, get_settings
from house_scraper.scrapers import (
    BaseScraper,
    KamernetScraper,
    ParariusScraper,
    HousingAnywhereScraper,
    HuurwoningenScraper,
    HuurzoneScraper,
)


def setup_logging(level: str = "INFO"):
    """Configure logging for the application."""
    logging.basicConfig(
        level=getattr(logging, level.upper()),
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
        ],
    )
    # Reduce noise from httpx and discord.py
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("discord").setLevel(logging.WARNING)
    logging.getLogger("discord.http").setLevel(logging.WARNING)


def get_scrapers(settings: Settings, instance_prefix: str) -> list[BaseScraper]:
    """Initialize all active scrapers for a pipeline.

    All four scrapers are enabled by default.  Comment out any you don't need
    or add a feature-flag via an env variable if you want fine-grained control.
    """
    common = dict(
        timeout=settings.request_timeout,
        max_retries=settings.max_retries,
    )
    return [
        KamernetScraper(
            **common,
            instance_name=f"{instance_prefix}-kamernet",
        ),
        # ParariusScraper(
        #     **common,
        #     instance_name=f"{instance_prefix}-pararius",
        # ),
        # HousingAnywhereScraper(
        #     **common,
        #     instance_name=f"{instance_prefix}-housinganywhere",
        # ),
        # HuurwoningenScraper(
        #     **common,
        #     instance_name=f"{instance_prefix}-huurwoningen",
        # ),
        HuurzoneScraper(
            **common,
            instance_name=f"{instance_prefix}-huurzone",
        ),
    ]


def parse_secondary_cities(raw_cities: str) -> list[str]:
    """Parse comma-separated city list for secondary pipeline."""
    if not raw_cities:
        return []
    normalized: list[str] = []
    for city in raw_cities.split(","):
        city_value = normalize_city_query(city)
        if city_value and city_value not in normalized:
            normalized.append(city_value)
    return normalized


def get_pipelines(settings: Settings) -> list[ScraperPipeline]:
    """Build scrape pipelines for all configured channels."""
    primary_cities = [normalize_city_query(settings.default_city)] if settings.default_city else [""]
    pipelines = [
        ScraperPipeline(
            name="primary",
            channel_id=settings.discord_channel_id,
            scrapers=get_scrapers(settings, instance_prefix="primary"),
            cities=primary_cities,
        )
    ]

    if settings.discord_secondary_channel_id:
        secondary_cities = parse_secondary_cities(settings.secondary_cities)
        if not secondary_cities:
            secondary_cities = ["den-haag", "rotterdam"]

        pipelines.append(
            ScraperPipeline(
                name="secondary",
                channel_id=settings.discord_secondary_channel_id,
                scrapers=get_scrapers(settings, instance_prefix="secondary"),
                cities=secondary_cities,
            )
        )

    return pipelines


async def run_once(settings: Settings):
    """Run scrapers once and print results (for testing)."""
    scrapers = get_scrapers(settings, instance_prefix="test")

    search_params: dict = {}
    if settings.default_city:
        search_params["city"] = settings.default_city
    if settings.min_price:
        search_params["min_price"] = settings.min_price
    if settings.max_price:
        search_params["max_price"] = settings.max_price
    if settings.min_area:
        search_params["min_area"] = settings.min_area
    if settings.min_bedrooms:
        search_params["min_bedrooms"] = settings.min_bedrooms

    for scraper in scrapers:
        print(f"\n{'='*60}")
        print(f"Scraping {scraper.name} ({scraper.instance_name})…")
        print(f"{'='*60}")
        try:
            listings = await scraper.scrape(**search_params)
            if not listings:
                print("No new listings found.")
                continue
            for listing in listings[:5]:
                print(f"\n📍 {listing.title}")
                print(f"   Location : {listing.location}")
                print(f"   Price    : {listing.price}")
                if listing.area:
                    print(f"   Area     : {listing.area}")
                if listing.bedrooms is not None:
                    print(f"   Bedrooms : {listing.bedrooms}")
                if listing.rental_period:
                    print(f"   Period   : {listing.rental_period}")
                if listing.furnished:
                    print(f"   Interior : {listing.furnished}")
                print(f"   URL      : {listing.url}")
            if len(listings) > 5:
                print(f"\n… and {len(listings) - 5} more listings")
        except Exception as exc:
            print(f"Error: {exc}")


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Dutch housing webscraper with Discord notifications",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  house-scraper               # Run the Discord bot
  house-scraper --test        # Test scraping without Discord
  house-scraper --init        # Create .env template
  house-scraper --city delft --max-price 1500
        """,
    )
    parser.add_argument("--test", action="store_true", help="Run scrapers once and print results (no Discord)")
    parser.add_argument("--init", action="store_true", help="Create .env.example template file")
    parser.add_argument("--city", type=str, help="City to search (overrides DEFAULT_CITY)")
    parser.add_argument("--min-price", type=int, help="Minimum price filter")
    parser.add_argument("--max-price", type=int, help="Maximum price filter")
    parser.add_argument("--min-area", type=int, help="Minimum area in m²")
    parser.add_argument("--min-bedrooms", type=int, help="Minimum number of bedrooms")
    parser.add_argument("--interval", type=int, help="Scrape interval in seconds")
    parser.add_argument(
        "--log-level",
        type=str,
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
        help="Logging level",
    )
    args = parser.parse_args()

    if args.init:
        env_path = Path(".env.example")
        create_env_template(str(env_path))
        print(f"Created {env_path}")
        print("Copy to .env and fill in your Discord credentials.")
        return

    settings = get_settings()

    # Override settings from CLI args
    if args.city:
        settings.default_city = args.city
    if args.min_price:
        settings.min_price = args.min_price
    if args.max_price:
        settings.max_price = args.max_price
    if args.min_area:
        settings.min_area = args.min_area
    if args.min_bedrooms:
        settings.min_bedrooms = args.min_bedrooms
    if args.interval:
        settings.scrape_interval_seconds = args.interval
    if args.log_level:
        settings.log_level = args.log_level

    setup_logging(settings.log_level)
    logger = logging.getLogger(__name__)

    if args.test:
        logger.info("Running in test mode (no Discord)")
        asyncio.run(run_once(settings))
        return

    if not settings.discord_token:
        print("Error: DISCORD_TOKEN not set!")
        print("Run 'house-scraper --init' to create .env.example template.")
        sys.exit(1)

    if not settings.discord_channel_id:
        print("Error: DISCORD_CHANNEL_ID not set!")
        print("Run 'house-scraper --init' to create .env.example template.")
        sys.exit(1)

    logger.info("Starting housing bot…")
    pipelines = get_pipelines(settings)

    try:
        asyncio.run(run_bot(settings, pipelines))
    except KeyboardInterrupt:
        logger.info("Shutting down…")
    except Exception as exc:
        logger.error(f"Fatal error: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
