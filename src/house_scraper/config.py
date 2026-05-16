"""Configuration settings for the housing scraper."""

import os
from typing import Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # Discord settings
    discord_token: str = Field(default="", description="Discord bot token")
    discord_channel_id: int = Field(
        default=0, description="Discord channel ID for notifications"
    )
    discord_secondary_channel_id: Optional[int] = Field(
        default=None,
        description="Discord channel ID for secondary notifications (optional)",
    )
    discord_log_channel_id: Optional[int] = Field(
        default=None,
        description="Discord channel ID for log messages (optional)",
    )
    discord_alert_user_id: Optional[int] = Field(
        default=378218220785762314,
        description="Discord user ID to mention on critical runtime errors",
    )
    discord_guild_id: Optional[int] = Field(
        default=None, description="Discord guild/server ID (optional)"
    )

    # Scraper settings
    scrape_interval_seconds: int = Field(
        default=300, description="Interval between scrapes in seconds (default: 5 min)"
    )
    request_timeout: float = Field(
        default=30.0, description="HTTP request timeout in seconds"
    )
    max_retries: int = Field(default=3, description="Maximum retry attempts for failed requests")

    # Search filters (optional defaults)
    default_city: str = Field(default="", description="Default city to search")
    secondary_cities: str = Field(
        default="den-haag,rotterdam",
        description="Comma-separated list of cities for secondary channel",
    )
    min_price: Optional[int] = Field(default=None, description="Minimum price filter")
    max_price: Optional[int] = Field(default=None, description="Maximum price filter")
    min_area: Optional[int] = Field(default=None, description="Minimum area in m²")
    min_bedrooms: Optional[int] = Field(default=None, description="Minimum number of bedrooms")

    # Logging
    log_level: str = Field(default="INFO", description="Logging level")

    # Data persistence
    data_dir: str = Field(
        default="data", description="Directory for storing seen listings"
    )
    seen_ids_limit: int = Field(
        default=10000,
        ge=100,
        description="Maximum number of seen listing IDs kept per scraper instance",
    )

    @field_validator(
        "discord_secondary_channel_id",
        "discord_log_channel_id",
        "discord_alert_user_id",
        "discord_guild_id",
        "min_price",
        "max_price",
        "min_area",
        "min_bedrooms",
        mode="before",
    )
    @classmethod
    def empty_string_to_none(cls, v):
        """Convert empty strings to None for optional int fields."""
        if v == "" or v is None:
            return None
        return v


def get_settings() -> Settings:
    """Get application settings."""
    return Settings()


# Example .env file template
ENV_TEMPLATE = """# Discord Configuration
DISCORD_TOKEN=your_discord_bot_token_here
DISCORD_CHANNEL_ID=your_channel_id_here
DISCORD_SECONDARY_CHANNEL_ID=
SECONDARY_CITIES=den-haag,rotterdam
DISCORD_LOG_CHANNEL_ID=
DISCORD_ALERT_USER_ID=378218220785762314
DISCORD_GUILD_ID=your_guild_id_here

# Scraping Configuration
SCRAPE_INTERVAL_SECONDS=300
REQUEST_TIMEOUT=30.0
MAX_RETRIES=3

# Search Filters (optional)
DEFAULT_CITY=amsterdam
SECONDARY_CITIES=den-haag,rotterdam
MIN_PRICE=
MAX_PRICE=2000
MIN_AREA=

# Logging
LOG_LEVEL=INFO

# Data Storage
DATA_DIR=data
SEEN_IDS_LIMIT=10000
"""


def create_env_template(path: str = ".env.example"):
    """Create an example .env file."""
    with open(path, "w") as f:
        f.write(ENV_TEMPLATE)
