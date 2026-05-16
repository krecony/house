"""Discord bot service for housing notifications."""

import asyncio
import logging
import os
import re
import sys
import time
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import discord
from discord.ext import commands, tasks

from house_scraper.config import Settings
from house_scraper.geocoding import geocode_address
from house_scraper.models import (
    HousingListing,
    SharedLandmark,
    UserHousingFilter,
    normalize_filter_value,
    parse_coordinate_text,
    slugify_landmark_name,
)
from house_scraper.persistence import SeenListingsCache, SharedLandmarkStore, UserHousingFilterStore
from house_scraper.scrapers.base import BaseScraper

logger = logging.getLogger(__name__)

FILTER_PROPERTY_TYPES = [
    ("room", "Room"),
    ("studio", "Studio"),
    ("apartment", "Apartment"),
    ("flat", "Flat"),
    ("house", "House"),
    ("anti-squat", "Anti-squat"),
]
FURNISHING_OPTIONS = [
    ("furnished", "Furnished"),
    ("upholstered", "Upholstered"),
    ("unfurnished", "Unfurnished"),
]
NUMERIC_FILTER_FIELDS = {
    "max_price": ("Max price (€)", "Example: 1800"),
    "min_area": ("Min area (m²)", "Example: 30"),
    "min_bedrooms": ("Min bedrooms", "Example: 1"),
    "max_price_per_room": ("Max price per room (€)", "Example: 1000"),
    "max_price_per_bedroom": ("Max price per bedroom (€)", "Example: 700"),
}


def resolve_data_dir_path(data_dir: str) -> Path:
    """Resolve data directory to a writable path for daemon/service environments."""
    configured_path = Path(data_dir).expanduser()
    if configured_path.is_absolute():
        return configured_path

    xdg_state_home = os.environ.get("XDG_STATE_HOME")
    state_root = Path(xdg_state_home).expanduser() if xdg_state_home else Path.home() / ".local" / "state"
    return state_root / "house-scraper" / configured_path


@dataclass
class ScraperPipeline:
    """Configuration for running a set of scrapers into a target channel."""

    name: str
    channel_id: int
    scrapers: list[BaseScraper]
    cities: list[str]


def normalize_city_query(city: str) -> str:
    """Normalize city names to URL-friendly values expected by scrapers."""
    normalized = city.strip().lower().replace("_", "-").replace(" ", "-")
    aliases = {
        "the-hague": "den-haag",
        "den-haag": "den-haag",
        "denhaag": "den-haag",
        "s-gravenhage": "den-haag",
        "'s-gravenhage": "den-haag",
    }
    return aliases.get(normalized, normalized)


class DiscordLogHandler(logging.Handler):
    """Logging handler that forwards formatted log records to Discord."""

    def __init__(self, bot: "HousingBot"):
        super().__init__()
        self.bot = bot

    def emit(self, record: logging.LogRecord):
        try:
            message = self.format(record)
        except Exception:
            return
        self.bot.enqueue_log_message(message)


class NumericFilterModal(discord.ui.Modal):
    """Modal for editing one numeric alert filter."""

    def __init__(
        self,
        bot: "HousingBot",
        channel_id: int,
        user_id: int,
        field_name: str,
        message_id: int,
    ):
        self.bot = bot
        self.channel_id = channel_id
        self.user_id = user_id
        self.field_name = field_name
        self.message_id = message_id
        label, placeholder = NUMERIC_FILTER_FIELDS[field_name]
        current_value = getattr(bot.get_user_filter(channel_id, user_id), field_name)
        super().__init__(title=label)
        self.value_input = discord.ui.TextInput(
            label=label,
            placeholder=placeholder,
            required=False,
            default=str(current_value) if current_value is not None else "",
            max_length=10,
        )
        self.add_item(self.value_input)

    async def on_submit(self, interaction: discord.Interaction):
        raw_value = self.value_input.value.strip()
        updated_filter = self.bot.get_user_filter(self.channel_id, self.user_id)

        if not raw_value:
            setattr(updated_filter, self.field_name, None)
        else:
            match = re.fullmatch(r"\d+", raw_value)
            if not match:
                await interaction.response.send_message(
                    "Please enter a whole number or leave it blank to clear the filter.",
                    ephemeral=True,
                )
                return
            setattr(updated_filter, self.field_name, int(raw_value))

        updated_filter.enabled = self.bot._has_active_filter(updated_filter)
        self.bot.save_user_filter(updated_filter)
        await self.bot.refresh_filter_panel(self.channel_id, self.message_id, updated_filter)

        await interaction.response.send_message(
            f"Saved {self.field_name.replace('_', ' ')}.",
            ephemeral=True,
        )


class NumericFiltersModal(discord.ui.Modal):
    """Modal for editing all numeric filters in one pass."""

    def __init__(self, bot: "HousingBot", channel_id: int, user_id: int, message_id: int, filter_name: str):
        self.bot = bot
        self.channel_id = channel_id
        self.user_id = user_id
        self.message_id = message_id
        self.filter_name = filter_name
        current_filter = bot.get_user_filter(channel_id, user_id, filter_name)
        super().__init__(title="Numeric housing filters")
        self.max_price_input = discord.ui.TextInput(
            label="Max price (€)",
            required=False,
            default=str(current_filter.max_price) if current_filter.max_price is not None else "",
            placeholder="Example: 1800",
            max_length=10,
        )
        self.min_area_input = discord.ui.TextInput(
            label="Min area (m²)",
            required=False,
            default=str(current_filter.min_area) if current_filter.min_area is not None else "",
            placeholder="Example: 30",
            max_length=10,
        )
        self.min_bedrooms_input = discord.ui.TextInput(
            label="Min bedrooms",
            required=False,
            default=(
                str(current_filter.min_bedrooms)
                if current_filter.min_bedrooms is not None
                else ""
            ),
            placeholder="Example: 1",
            max_length=10,
        )
        self.max_price_per_room_input = discord.ui.TextInput(
            label="Max price per room (€)",
            required=False,
            default=(
                str(current_filter.max_price_per_room)
                if current_filter.max_price_per_room is not None
                else ""
            ),
            placeholder="Example: 1000",
            max_length=10,
        )
        self.max_price_per_bedroom_input = discord.ui.TextInput(
            label="Max price per bedroom (€)",
            required=False,
            default=(
                str(current_filter.max_price_per_bedroom)
                if current_filter.max_price_per_bedroom is not None
                else ""
            ),
            placeholder="Example: 700",
            max_length=10,
        )
        self.add_item(self.max_price_input)
        self.add_item(self.min_area_input)
        self.add_item(self.min_bedrooms_input)
        self.add_item(self.max_price_per_room_input)
        self.add_item(self.max_price_per_bedroom_input)

    def _parse_optional_int(self, raw_value: str, field_label: str) -> Optional[int]:
        value = raw_value.strip()
        if not value:
            return None
        if not re.fullmatch(r"\d+", value):
            raise ValueError(field_label)
        return int(value)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            updated_filter = self.bot.get_user_filter(self.channel_id, self.user_id, self.filter_name)
            updated_filter.max_price = self._parse_optional_int(
                self.max_price_input.value,
                "Max price",
            )
            updated_filter.min_area = self._parse_optional_int(
                self.min_area_input.value,
                "Min area",
            )
            updated_filter.min_bedrooms = self._parse_optional_int(
                self.min_bedrooms_input.value,
                "Min bedrooms",
            )
            updated_filter.max_price_per_room = self._parse_optional_int(
                self.max_price_per_room_input.value,
                "Max price per room",
            )
            updated_filter.max_price_per_bedroom = self._parse_optional_int(
                self.max_price_per_bedroom_input.value,
                "Max price per bedroom",
            )
        except ValueError as exc:
            await interaction.response.send_message(
                f"{exc.args[0]} must be a whole number or left blank.",
                ephemeral=True,
            )
            return

        updated_filter.enabled = self.bot._has_active_filter(updated_filter)
        self.bot.save_user_filter(updated_filter)
        await self.bot.refresh_filter_panel(self.channel_id, self.message_id, updated_filter)
        await interaction.response.send_message("Saved numeric filters.", ephemeral=True)


class RadiusModal(discord.ui.Modal):
    """Modal for configuring only the radius for the current reference place."""

    def __init__(self, bot: "HousingBot", channel_id: int, user_id: int, message_id: int, filter_name: str):
        self.bot = bot
        self.channel_id = channel_id
        self.user_id = user_id
        self.message_id = message_id
        self.filter_name = filter_name
        current_filter = bot.get_user_filter(channel_id, user_id, filter_name)
        super().__init__(title="Distance radius")
        self.radius_input = discord.ui.TextInput(
            label="Max radius (km)",
            placeholder="Example: 3",
            required=False,
            default=(
                f"{current_filter.max_distance_km:g}"
                if current_filter.max_distance_km is not None
                else ""
            ),
            max_length=10,
        )
        self.add_item(self.radius_input)

    async def on_submit(self, interaction: discord.Interaction):
        radius_value = self.radius_input.value.strip()
        updated_filter = self.bot.get_user_filter(self.channel_id, self.user_id, self.filter_name)

        if not updated_filter.reference_location:
            await interaction.response.send_message(
                "Pick a location first from the dropdown or add one before setting a radius.",
                ephemeral=True,
            )
            return

        if not radius_value:
            updated_filter.max_distance_km = None
        else:
            try:
                radius_km = float(radius_value)
            except ValueError:
                await interaction.response.send_message(
                    "Radius must be a number in kilometers, like `3` or `4.5`.",
                    ephemeral=True,
                )
                return
            if radius_km <= 0:
                await interaction.response.send_message(
                    "Radius must be greater than 0 km.",
                    ephemeral=True,
                )
                return
            updated_filter.max_distance_km = round(radius_km, 1)

        updated_filter.enabled = self.bot._has_active_filter(updated_filter)
        self.bot.save_user_filter(updated_filter)
        await self.bot.refresh_filter_panel(self.channel_id, self.message_id, updated_filter)

        await interaction.response.send_message("Saved distance filter.", ephemeral=True)


class LandmarkSearchModal(discord.ui.Modal):
    """Modal for searching among shared landmarks."""

    def __init__(self, bot: "HousingBot", channel_id: int, user_id: int, message_id: int):
        self.bot = bot
        self.channel_id = channel_id
        self.user_id = user_id
        self.message_id = message_id
        super().__init__(title="Search shared locations")
        self.search_input = discord.ui.TextInput(
            label="Search text",
            placeholder="Example: blaak or rotterdam university",
            required=True,
            max_length=80,
        )
        self.add_item(self.search_input)

    async def on_submit(self, interaction: discord.Interaction):
        query = self.search_input.value.strip()
        matches = self.bot.search_landmarks(query)
        if not matches:
            await interaction.response.send_message(
                "No shared locations matched that search.",
                ephemeral=True,
            )
            return

        chosen = matches[0]
        updated_filter = self.bot.get_user_filter(self.channel_id, self.user_id)
        self.bot.apply_landmark_to_filter(updated_filter, chosen)
        updated_filter.enabled = self.bot._has_active_filter(updated_filter)
        self.bot.save_user_filter(updated_filter)
        await self.bot.refresh_filter_panel(self.channel_id, self.message_id, updated_filter)
        summary = ", ".join(landmark.name for landmark in matches[:5])
        await interaction.response.send_message(
            f"Selected `{chosen.name}`. Matches: {summary}",
            ephemeral=True,
        )


class AddLandmarkModal(discord.ui.Modal):
    """Modal for creating a new shared landmark from an address or coordinates."""

    def __init__(self, bot: "HousingBot", channel_id: int, user_id: int, message_id: int):
        self.bot = bot
        self.channel_id = channel_id
        self.user_id = user_id
        self.message_id = message_id
        super().__init__(title="Add shared location")
        self.name_input = discord.ui.TextInput(
            label="Location name",
            placeholder="Example: Erasmus University Rotterdam",
            required=True,
            max_length=80,
        )
        self.query_input = discord.ui.TextInput(
            label="Address or place name",
            placeholder="Example: Rotterdam Blaak, Rotterdam",
            required=False,
            max_length=120,
        )
        self.coordinates_input = discord.ui.TextInput(
            label="Coordinates",
            placeholder="Example: 51.9176, 4.4867",
            required=False,
            max_length=80,
        )
        self.add_item(self.name_input)
        self.add_item(self.query_input)
        self.add_item(self.coordinates_input)

    async def on_submit(self, interaction: discord.Interaction):
        name = self.name_input.value.strip()
        query = self.query_input.value.strip()
        coordinate_text = self.coordinates_input.value.strip()

        if not query and not coordinate_text:
            await interaction.response.send_message(
                "Enter either an address/place name or coordinates.",
                ephemeral=True,
            )
            return

        coordinates = parse_coordinate_text(coordinate_text) if coordinate_text else None
        if coordinate_text and not coordinates:
            await interaction.response.send_message(
                "Coordinates should look like `51.9176, 4.4867`.",
                ephemeral=True,
            )
            return

        if not query:
            query = name

        if not coordinates:
            coordinates = geocode_address(query)
            if not coordinates:
                await interaction.response.send_message(
                    "I couldn't geocode that place. Try a more specific address or paste coordinates.",
                    ephemeral=True,
                )
                return

        landmark = self.bot.create_shared_landmark(
            name=name,
            query=query,
            coordinates=coordinates,
            created_by_user_id=self.user_id,
        )
        self.bot.save_landmark(landmark)

        updated_filter = self.bot.get_user_filter(self.channel_id, self.user_id)
        self.bot.apply_landmark_to_filter(updated_filter, landmark)
        updated_filter.enabled = self.bot._has_active_filter(updated_filter)
        self.bot.save_user_filter(updated_filter)
        await self.bot.refresh_filter_panel(self.channel_id, self.message_id, updated_filter)
        await interaction.response.send_message(
            f"Added shared location `{landmark.name}`.",
            ephemeral=True,
        )


class PropertyTypeSelect(discord.ui.Select):
    """Multi-select for choosing property types."""

    def __init__(self, bot: "HousingBot", filter_model: UserHousingFilter):
        options = [
            discord.SelectOption(
                label=label,
                value=value,
                default=value in filter_model.property_types,
            )
            for value, label in FILTER_PROPERTY_TYPES
        ]
        super().__init__(
            placeholder="Choose housing types",
            min_values=0,
            max_values=len(options),
            options=options,
            row=0,
        )
        self.bot = bot

    async def callback(self, interaction: discord.Interaction):
        # We need to know which named filter this view is for.
        # The view itself should hold the filter object.
        filter_model = getattr(self.view, "filter_model", None)
        if not filter_model:
            filter_model = self.bot.get_user_filter(interaction.channel_id, interaction.user.id)

        filter_model.property_types = list(self.values)
        filter_model.enabled = self.bot._has_active_filter(filter_model)
        self.bot.save_user_filter(filter_model)
        await interaction.response.edit_message(
            embed=self.bot.build_filter_embed(filter_model),
            view=HousingFilterView(self.bot, filter_model),
        )


class CitySelect(discord.ui.Select):
    """Multi-select for choosing cities within the current pipeline."""

    def __init__(self, bot: "HousingBot", filter_model: UserHousingFilter, channel_id: int):
        city_values = bot.get_channel_filter_cities(channel_id)
        options = [
            discord.SelectOption(
                label=city.replace("-", " ").title(),
                value=normalize_filter_value(city),
                default=normalize_filter_value(city) in filter_model.cities,
            )
            for city in city_values
        ]

        super().__init__(
            placeholder="Choose cities in this channel",
            min_values=0,
            max_values=max(len(options), 1),
            options=options or [discord.SelectOption(label="Any city", value="__any__")],
            row=1,
        )
        self.bot = bot
        self.has_real_options = bool(options)

    async def callback(self, interaction: discord.Interaction):
        filter_model = getattr(self.view, "filter_model", None)
        if not filter_model:
            filter_model = self.bot.get_user_filter(interaction.channel_id, interaction.user.id)

        filter_model.cities = [] if not self.has_real_options else list(self.values)
        filter_model.enabled = self.bot._has_active_filter(filter_model)
        self.bot.save_user_filter(filter_model)
        await interaction.response.edit_message(
            embed=self.bot.build_filter_embed(filter_model),
            view=HousingFilterView(self.bot, filter_model),
        )


class FurnishingSelect(discord.ui.Select):
    """Single select for furnishing preferences."""

    def __init__(self, bot: "HousingBot", filter_model: UserHousingFilter):
        options = [discord.SelectOption(label="Any interior", value="__any__", default=filter_model.furnished is None)]
        options.extend(
            discord.SelectOption(
                label=label,
                value=value,
                default=filter_model.furnished == value,
            )
            for value, label in FURNISHING_OPTIONS
        )
        super().__init__(
            placeholder="Choose interior preference",
            min_values=1,
            max_values=1,
            options=options,
            row=2,
        )
        self.bot = bot

    async def callback(self, interaction: discord.Interaction):
        filter_model = getattr(self.view, "filter_model", None)
        if not filter_model:
            filter_model = self.bot.get_user_filter(interaction.channel_id, interaction.user.id)

        filter_model.furnished = None if self.values[0] == "__any__" else self.values[0]
        filter_model.enabled = self.bot._has_active_filter(filter_model)
        self.bot.save_user_filter(filter_model)
        await interaction.response.edit_message(
            embed=self.bot.build_filter_embed(filter_model),
            view=HousingFilterView(self.bot, filter_model),
        )


class LandmarkSelect(discord.ui.Select):
    """Select one of the shared global landmarks."""

    def __init__(self, bot: "HousingBot", filter_model: UserHousingFilter):
        landmarks = bot.list_landmarks()
        options = [
            discord.SelectOption(
                label=landmark.name[:100],
                value=landmark.key,
                default=filter_model.reference_landmark_key == landmark.key,
                description=landmark.query[:100] if landmark.query else None,
            )
            for landmark in landmarks[:25]
        ]
        super().__init__(
            placeholder="Choose a shared location",
            min_values=0,
            max_values=1,
            options=options or [discord.SelectOption(label="No shared locations", value="__none__")],
            row=3,
        )
        self.bot = bot
        self.has_real_options = bool(options)

    async def callback(self, interaction: discord.Interaction):
        filter_model = getattr(self.view, "filter_model", None)
        if not filter_model:
            filter_model = self.bot.get_user_filter(interaction.channel_id, interaction.user.id)

        if not self.has_real_options or not self.values:
            filter_model.reference_landmark_key = None
            filter_model.reference_location = None
            filter_model.reference_latitude = None
            filter_model.reference_longitude = None
        else:
            landmark = self.bot.get_landmark(self.values[0])
            if landmark:
                self.bot.apply_landmark_to_filter(filter_model, landmark)
        filter_model.enabled = self.bot._has_active_filter(filter_model)
        self.bot.save_user_filter(filter_model)
        await interaction.response.edit_message(
            embed=self.bot.build_filter_embed(filter_model),
            view=HousingFilterView(self.bot, filter_model),
        )


class HousingFilterView(discord.ui.View):
    """Interactive view for setting per-user housing alert filters."""

    def __init__(self, bot: "HousingBot", filter_model: UserHousingFilter):
        super().__init__(timeout=600)
        self.bot = bot
        self.filter_model = filter_model
        self.owner_user_id = filter_model.user_id
        self.channel_id = filter_model.channel_id
        self.add_item(PropertyTypeSelect(bot, filter_model))
        self.add_item(CitySelect(bot, filter_model, filter_model.channel_id))
        self.add_item(FurnishingSelect(bot, filter_model))
        self.add_item(LandmarkSelect(bot, filter_model))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_user_id:
            return True
        await interaction.response.send_message(
            "This filter panel belongs to someone else. Use `!house filter` to open your own.",
            ephemeral=True,
        )
        return False

    @discord.ui.button(label="Edit numeric filters", style=discord.ButtonStyle.primary, row=4)
    async def edit_numeric_filters(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(
            NumericFiltersModal(
                self.bot,
                self.channel_id,
                self.owner_user_id,
                interaction.message.id,
                self.filter_model.name
            )
        )

    @discord.ui.button(label="Set distance radius", style=discord.ButtonStyle.primary, row=4)
    async def set_distance_radius(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(
            RadiusModal(
                self.bot,
                self.channel_id,
                self.owner_user_id,
                interaction.message.id,
                self.filter_model.name
            )
        )

    @discord.ui.button(label="Search locations", style=discord.ButtonStyle.secondary, row=4)
    async def search_locations(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(
            LandmarkSearchModal(
                self.bot,
                self.channel_id,
                self.owner_user_id,
                interaction.message.id,
            )
        )

    @discord.ui.button(label="Add location", style=discord.ButtonStyle.secondary, row=4)
    async def add_location(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(
            AddLandmarkModal(
                self.bot,
                self.channel_id,
                self.owner_user_id,
                interaction.message.id,
            )
        )

    @discord.ui.button(label="Clear all filters", style=discord.ButtonStyle.danger, row=4)
    async def clear_filters(self, interaction: discord.Interaction, button: discord.ui.Button):
        updated_filter = UserHousingFilter(
            user_id=self.owner_user_id,
            channel_id=self.channel_id,
            enabled=False,
        )
        self.bot.save_user_filter(updated_filter)
        await interaction.response.edit_message(
            embed=self.bot.build_filter_embed(updated_filter),
            view=HousingFilterView(self.bot, updated_filter),
        )


class HousingBot(commands.Bot):
    """Discord bot for housing notifications."""

    def __init__(
        self,
        settings: Settings,
        pipelines: list[ScraperPipeline],
        **kwargs,
    ):
        """
        Initialize the housing bot.

        Args:
            settings: Application settings
            pipelines: Pipeline definitions with channels, cities, and scraper instances
        """
        intents = discord.Intents.default()
        intents.message_content = True

        super().__init__(
            command_prefix="!house ",
            intents=intents,
            help_command=None,   # We provide our own !house help
            **kwargs,
        )

        self.settings = settings
        self.pipelines = pipelines
        self.channels_by_pipeline: dict[str, discord.TextChannel] = {}
        self.log_channel: Optional[discord.TextChannel] = None
        self.log_queue: asyncio.Queue[str] = asyncio.Queue()
        self.log_dispatch_task: Optional[asyncio.Task] = None
        self.discord_log_handler: Optional[DiscordLogHandler] = None
        self._event_loop: Optional[asyncio.AbstractEventLoop] = None
        self._last_alert_at: dict[str, float] = {}
        self._is_scraping = False
        self.last_scrape_results: dict[int, list[HousingListing]] = {}
        cache_data_dir = resolve_data_dir_path(self.settings.data_dir)
        self.seen_cache = SeenListingsCache(
            cache_data_dir / "seen_listings.json",
            max_ids_per_scraper=self.settings.seen_ids_limit,
        )
        self.user_filter_store = UserHousingFilterStore(cache_data_dir / "user_filters.json")
        self.landmark_store = SharedLandmarkStore(cache_data_dir / "shared_landmarks.json")
        self._seen_cache_loaded = False
        self._user_filters_loaded = False
        self._landmarks_loaded = False

        # Register commands
        self._register_commands()

    # ------------------------------------------------------------------
    # Small helpers used by commands
    # ------------------------------------------------------------------

    @staticmethod
    def _format_interval(seconds: int) -> str:
        """Return a human-friendly representation of a seconds value."""
        if seconds < 60:
            return f"{seconds}s"
        minutes = seconds // 60
        remaining = seconds % 60
        if remaining:
            return f"{minutes}m {remaining}s"
        if minutes < 60:
            return f"{minutes}m"
        hours = minutes // 60
        mins = minutes % 60
        return f"{hours}h {mins}m" if mins else f"{hours}h"

    def _total_seen_count(self) -> int:
        """Return the total number of unique IDs in the seen cache."""
        total = 0
        for pipeline in self.pipelines:
            for scraper in pipeline.scrapers:
                total += len(scraper.get_seen_ids())
        return total

    def _seen_stats(self) -> list[tuple[str, int]]:
        """Return (scraper_instance_name, seen_count) pairs, deduped."""
        seen: dict[str, int] = {}
        for pipeline in self.pipelines:
            for scraper in pipeline.scrapers:
                key = scraper.instance_name
                seen[key] = len(scraper.get_seen_ids())
        return sorted(seen.items())

    # ------------------------------------------------------------------
    # Command registration
    # ------------------------------------------------------------------

    def _register_commands(self):
        """Register bot commands."""

        # ------------------------------------------------------------------ #
        # !house help                                                          #
        # ------------------------------------------------------------------ #
        @self.hybrid_command(name="help")
        async def help_command(ctx: commands.Context):
            """Show all available housing-bot commands."""
            embed = discord.Embed(
                title="🏠 Housing Bot — Commands",
                description="Use `/` for slash commands or prefix with `!house `.",
                color=discord.Color.blurple(),
            )
            embed.add_field(
                name="📋 Filter Management",
                value=(
                    "`filter [name]` — Open/create a named interactive filter\n"
                    "`my-filters` — List all your saved filters\n"
                    "`myfilter [name]` — Show a text summary of a specific filter\n"
                    "`delete-filter <name>` — Delete a named filter\n"
                    "`matches` — Preview listings from the last scrape\n"
                    "`matches fresh` — Run a fresh scrape then show matches"
                ),
                inline=False,
            )
            embed.add_field(
                name="🔍 Scraping",
                value=(
                    "`scrape [name|city]` — Trigger a scrape for a filter or city\n"
                    "`start` — Start automatic scraping\n"
                    "`stop` — Stop automatic scraping"
                ),
                inline=False,
            )
            embed.add_field(
                name="⚙️ Bot Control",
                value=(
                    "`status` — Show bot status and active scrapers\n"
                    "`interval <seconds>` — Change the auto-scrape interval\n"
                    "`seen` — Show seen-listing stats\n"
                    "`seen clear` — Reset the seen-listings cache"
                ),
                inline=False,
            )
            embed.set_footer(text="Example: /filter rotterdam | /scrape rotterdam")
            await ctx.send(embed=embed)

        # ------------------------------------------------------------------ #
        # !house status                                                        #
        # ------------------------------------------------------------------ #
        @self.hybrid_command(name="status")
        async def status_command(ctx: commands.Context):
            """Check bot status and active scrapers."""
            scraper_names = sorted(
                {
                    f"{scraper.name}:{scraper.instance_name}"
                    for pipeline in self.pipelines
                    for scraper in pipeline.scrapers
                }
            )
            embed = discord.Embed(
                title="🏠 Housing Bot Status",
                color=discord.Color.green() if self.scrape_loop.is_running() else discord.Color.red(),
            )
            embed.add_field(
                name="Scraping Active",
                value="✅ Yes" if self.scrape_loop.is_running() else "❌ No",
                inline=True,
            )
            embed.add_field(
                name="Interval",
                value=f"{self.settings.scrape_interval_seconds}s",
                inline=True,
            )
            embed.add_field(
                name="Active Scrapers",
                value=", ".join(scraper_names) or "None",
                inline=False,
            )
            pipeline_status = []
            for pipeline in self.pipelines:
                channel = self.channels_by_pipeline.get(pipeline.name)
                channel_name = f"#{channel.name}" if channel else f"missing({pipeline.channel_id})"
                cities = ", ".join([city for city in pipeline.cities if city]) or "(all/default)"
                pipeline_status.append(
                    f"{pipeline.name}: {channel_name} | cities: {cities}"
                )
            embed.add_field(
                name="Pipelines",
                value="\n".join(pipeline_status) if pipeline_status else "None",
                inline=False,
            )
            await ctx.send(embed=embed)

        # ------------------------------------------------------------------ #
        # !house scrape                                                        #
        # ------------------------------------------------------------------ #
        @self.hybrid_command(name="scrape")
        async def scrape_command(ctx: commands.Context, *, filter_or_city: str = "", full: bool = False):
            """Manually trigger a scrape. Usage: !house scrape [filter_name|city]"""
            if self._is_scraping:
                await ctx.send("⏳ A scrape is already in progress — please wait.")
                return

            filter_name = filter_or_city
            user_filter = None
            if filter_name:
                # Try to find a filter with this name first
                user_filter = self.get_user_filter(ctx.channel.id, ctx.author.id, filter_name)
                # If it has no active criteria, maybe it was meant as a city
                if not self._has_any_filter_value(user_filter):
                    user_filter = None

            status_msg = await ctx.send(f"🔍 Starting manual scrape{' for ' + filter_name if filter_name else ''}…")
            
            if user_filter and user_filter.cities:
                # Scrape cities from the filter
                listings = []
                for city in user_filter.cities:
                    results = await self._collect_channel_listings(
                        channel_id=ctx.channel.id,
                        only_new=False,
                        update_seen=False,
                        city_filter=city,
                    )
                    listings.extend(results)
                
                # Show matches immediately like 'matches' command
                await self._send_filter_matches(
                    ctx, 
                    listings=listings, 
                    mode_label="manual scrape", 
                    filter_name=filter_name,
                    full=full
                )
                await status_msg.delete()
                return

            # Fallback to city or global scrape
            await self._run_scrape(city_filter=filter_or_city if not user_filter else None)

        @scrape_command.autocomplete("filter_or_city")
        async def scrape_autocomplete(interaction: discord.Interaction, current: str):
            all_filters = self.user_filter_store.get_filters_for_channel(interaction.channel_id)
            user_filters = [f.name for f in all_filters if f.user_id == interaction.user.id]
            # Add some common cities as suggestions too
            cities = ["Amsterdam", "Rotterdam", "Den Haag", "Utrecht", "Leiden", "Delft"]
            choices = user_filters + cities
            return [
                discord.app_commands.Choice(name=choice, value=choice)
                for choice in choices if current.lower() in choice.lower()
            ][:25]

            embed = discord.Embed(
                title="✅ Manual scrape complete",
                color=discord.Color.green(),
            )
            total_seen = self._total_seen_count()
            embed.add_field(name="Tracked listings", value=str(total_seen), inline=True)
            embed.add_field(
                name="Next auto-scrape in",
                value=self._format_interval(self.settings.scrape_interval_seconds)
                if self.scrape_loop.is_running()
                else "(auto-scrape stopped)",
                inline=True,
            )
            await status_msg.edit(content=None, embed=embed)

        @self.hybrid_command(name="matches")
        async def matches_command(ctx: commands.Context, filter_name: str = "Default", mode: str = "last", full: bool = False):
            """Show matches for a specific filter. Use full=True for detailed embeds."""
            if not isinstance(ctx.channel, discord.TextChannel):
                await ctx.send("This command only works inside a server text channel.")
                return

            normalized_mode = mode.strip().lower()
            if normalized_mode not in {"last", "fresh", "new"}:
                # If they swapped arguments (common in slash commands)
                if filter_name.lower() in {"last", "fresh", "new"}:
                    normalized_mode, filter_name = filter_name.lower(), mode
                else:
                    await ctx.send("Use `!house matches [filter] [last|fresh|new]`.")
                    return

            if normalized_mode == "last":
                listings = self.last_scrape_results.get(ctx.channel.id, [])
                await self._send_filter_matches(
                    ctx,
                    listings=listings,
                    mode_label="last scrape",
                    filter_name=filter_name,
                    full=full,
                )
                return

            if self._is_scraping:
                await ctx.send("⏳ A scrape is already running, please wait...")
                return

            await ctx.send(f"🔎 Running a {normalized_mode} check for '{filter_name}'...")
            listings = await self._collect_channel_listings(
                channel_id=ctx.channel.id,
                only_new=(normalized_mode == "new"),
                update_seen=(normalized_mode == "new"),
            )
            await self._send_filter_matches(
                ctx,
                listings=listings,
                mode_label=f"{normalized_mode} scrape",
                filter_name=filter_name,
                full=full,
            )

        # ------------------------------------------------------------------ #
        # !house interval <seconds>                                            #
        # ------------------------------------------------------------------ #
        @self.hybrid_command(name="interval")
        async def interval_command(ctx: commands.Context, seconds: str = ""):
            """Change the auto-scrape interval.  Usage: !house interval 300"""
            if not seconds.strip().isdigit():
                await ctx.send(
                    f"Current scrape interval: **{self._format_interval(self.settings.scrape_interval_seconds)}**\n"
                    "To change it: `!house interval <seconds>` (min 60, e.g. `!house interval 300`)"
                )
                return

            new_interval = int(seconds)
            if new_interval < 60:
                await ctx.send("⚠️ Interval must be at least 60 seconds.")
                return

            self.settings.scrape_interval_seconds = new_interval
            if self.scrape_loop.is_running():
                self.scrape_loop.change_interval(seconds=new_interval)

            await ctx.send(
                f"✅ Scrape interval updated to **{self._format_interval(new_interval)}**.\n"
                f"{'Auto-scraping is active.' if self.scrape_loop.is_running() else '⚠️ Auto-scraping is currently stopped — use `!house start`.'}"
            )

        # ------------------------------------------------------------------ #
        # !house myfilter                                                      #
        # ------------------------------------------------------------------ #
        @self.hybrid_command(name="myfilter")
        async def myfilter_command(ctx: commands.Context, *, name: str = "Default"):
            """Show your current filter settings as a text summary (read-only)."""
            if not isinstance(ctx.channel, discord.TextChannel):
                await ctx.send("This command only works inside a server text channel.")
                return

            filter_model = self.get_user_filter(ctx.channel.id, ctx.author.id, name)
            embed = discord.Embed(
                title="🏷️ Your Current Filters",
                description=(
                    "Alerts **enabled** ✅" if filter_model.enabled else "Alerts **disabled** ⏸️"
                ),
                color=discord.Color.green() if filter_model.enabled else discord.Color.orange(),
            )
            for line in filter_model.summary_lines():
                key, _, value = line.partition(":")
                embed.add_field(name=key.strip(), value=value.strip() or "—", inline=True)
            embed.set_footer(text="Use !house filter to open the interactive panel and make changes.")
            await ctx.send(embed=embed)

        # ------------------------------------------------------------------ #
        # !house seen [clear]                                                  #
        # ------------------------------------------------------------------ #
        @self.hybrid_command(name="seen")
        async def seen_command(ctx: commands.Context, subcommand: str = ""):
            """Show or clear seen-listing stats.  Usage: !house seen [clear]"""
            if subcommand.strip().lower() == "clear":
                for pipeline in self.pipelines:
                    for scraper in pipeline.scrapers:
                        scraper.reset_seen()
                        self._persist_scraper_seen_ids(scraper)
                await ctx.send(
                    "🗑️ Seen-listings cache cleared.\n"
                    "The next scrape will treat **all** current listings as new."
                )
                return

            stats = self._seen_stats()
            if not stats:
                await ctx.send("No scraper instances configured.")
                return

            embed = discord.Embed(
                title="📋 Seen Listings Cache",
                description="Listings already posted — they won't be reposted.",
                color=discord.Color.blurple(),
            )
            total = 0
            for instance_name, count in stats:
                embed.add_field(name=instance_name, value=str(count), inline=True)
                total += count
            embed.set_footer(text=f"Total tracked: {total}  |  Use '!house seen clear' to reset.")
            await ctx.send(embed=embed)

        # ------------------------------------------------------------------ #
        # !house start / !house stop                                           #
        # ------------------------------------------------------------------ #
        @self.hybrid_command(name="start")
        async def start_command(ctx: commands.Context):
            """Start the automatic scraping loop."""
            if self.scrape_loop.is_running():
                await ctx.send(
                    f"⚠️ Auto-scraping is already running "
                    f"(every **{self._format_interval(self.settings.scrape_interval_seconds)}**)."
                )
                return
            self.scrape_loop.start()
            await ctx.send(
                f"✅ Auto-scraping started — interval: **{self._format_interval(self.settings.scrape_interval_seconds)}**."
            )

        @self.hybrid_command(name="stop")
        async def stop_command(ctx: commands.Context):
            """Stop the automatic scraping loop."""
            if not self.scrape_loop.is_running():
                await ctx.send("⚠️ Auto-scraping is not running. Use `!house start` to enable it.")
                return
            self.scrape_loop.cancel()
            await ctx.send("🛑 Auto-scraping stopped. Use `!house start` to resume.")

        # ------------------------------------------------------------------ #
        # !house filter  (alias kept: !house filters)                          #
        # ------------------------------------------------------------------ #
        @self.hybrid_command(name="my-filters")
        async def my_filters_command(ctx: commands.Context):
            """List all your named filters in this channel."""
            if not isinstance(ctx.channel, discord.TextChannel):
                await ctx.send("This command only works inside a server text channel.")
                return

            all_filters = self.user_filter_store.get_filters_for_channel(ctx.channel.id)
            user_filters = [f for f in all_filters if f.user_id == ctx.author.id]
            
            if not user_filters:
                await ctx.send("You don't have any filters saved in this channel.")
                return

            embed = discord.Embed(
                title="📋 Your Saved Filters",
                description=f"You have {len(user_filters)} filters in this channel.",
                color=discord.Color.blue(),
            )
            for f in user_filters:
                status = "✅ Enabled" if f.enabled else "⏸️ Disabled"
                cities = ", ".join(f.cities) if f.cities else "Any city"
                embed.add_field(
                    name=f"Filter: {f.name}",
                    value=f"Status: {status}\nCities: {cities}",
                    inline=False,
                )
            await ctx.send(embed=embed)

        @self.hybrid_command(name="delete-filter")
        async def delete_filter_command(ctx: commands.Context, *, name: str):
            """Delete a named filter. Usage: !house delete-filter <name>"""
            if not isinstance(ctx.channel, discord.TextChannel):
                await ctx.send("This command only works inside a server text channel.")
                return

            # Check if it exists
            existing = self.user_filter_store.get_filter(ctx.channel.id, ctx.author.id, name)
            if not self._has_any_filter_value(existing) and not existing.enabled:
                await ctx.send(f"Could not find a filter named '{name}'.")
                return

            self.user_filter_store.clear_filter(ctx.channel.id, ctx.author.id, name)
            self.user_filter_store.save()
            await ctx.send(f"🗑️ Deleted filter: **{name}**")

        @self.hybrid_command(name="filter", aliases=["filters"])
        async def filters_command(ctx: commands.Context, *, name: str = "Default"):
            """Open interactive per-user filters. Use !house filter [name] for multiple."""
            if not isinstance(ctx.channel, discord.TextChannel):
                await ctx.send("This command only works inside a server text channel.")
                return

            filter_model = self.get_user_filter(ctx.channel.id, ctx.author.id, name)
            await ctx.send(
                embed=self.build_filter_embed(filter_model),
                view=HousingFilterView(self, filter_model),
            )

        @filters_command.autocomplete("name")
        async def filter_name_autocomplete(interaction: discord.Interaction, current: str):
            all_filters = self.user_filter_store.get_filters_for_channel(interaction.channel_id)
            user_filters = [f.name for f in all_filters if f.user_id == interaction.user.id]
            return [
                discord.app_commands.Choice(name=name, value=name)
                for name in user_filters if current.lower() in name.lower()
            ][:25]

        @delete_filter_command.autocomplete("name")
        async def delete_filter_autocomplete(interaction: discord.Interaction, current: str):
            all_filters = self.user_filter_store.get_filters_for_channel(interaction.channel_id)
            user_filters = [f.name for f in all_filters if f.user_id == interaction.user.id]
            return [
                discord.app_commands.Choice(name=name, value=name)
                for name in user_filters if current.lower() in name.lower()
            ][:25]
        @matches_command.autocomplete("filter_name")
        async def matches_filter_autocomplete(interaction: discord.Interaction, current: str):
            all_filters = self.user_filter_store.get_filters_for_channel(interaction.channel_id)
            user_filters = [f.name for f in all_filters if f.user_id == interaction.user.id]
            choices = ["Default", "all"] + user_filters
            return [
                discord.app_commands.Choice(name=choice, value=choice)
                for choice in choices if current.lower() in choice.lower()
            ][:25]
    async def setup_hook(self):
        """Called when the bot is ready to start."""
        self._event_loop = asyncio.get_running_loop()
        logger.info("Bot setup hook called")

    async def _resolve_text_channel(self, channel_id: int) -> Optional[discord.TextChannel]:
        """Resolve a text channel from cache first, then API fallback."""
        channel = self.get_channel(channel_id)
        if channel and isinstance(channel, discord.TextChannel):
            return channel

        try:
            fetched = await self.fetch_channel(channel_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return None

        if isinstance(fetched, discord.TextChannel):
            return fetched
        return None

    async def on_ready(self):
        """Called when the bot has connected to Discord."""
        # Setup file logging once we have the data dir
        data_dir = resolve_data_dir_path(self.settings.data_dir)
        self._setup_logging(data_dir)

        logger.info(f"Logged in as {self.user} (ID: {self.user.id})")

        # Sync slash commands
        try:
            if self.settings.discord_guild_id:
                # Sync to specific guild for instant updates
                guild = discord.Object(id=self.settings.discord_guild_id)
                self.tree.copy_global_to(guild=guild)
                
                # Clear global commands to resolve existing duplicates
                self.tree.clear_commands(guild=None)
                await self.tree.sync(guild=None)
                
                synced = await self.tree.sync(guild=guild)
                logger.info("Synced %d commands to GUILD and cleared GLOBAL", len(synced))
                
                # We do NOT sync globally here to avoid duplicates
            else:
                # Sync globally (propagation takes time)
                synced = await self.tree.sync()
                logger.info("Synced %d commands GLOBALLY (slow propagation)", len(synced))
        except Exception as e:
            logger.error("Failed to sync slash commands: %s", e)

        if not self._seen_cache_loaded:
            self._load_seen_cache()
        if not self._user_filters_loaded:
            self._load_user_filters()
        if not self._landmarks_loaded:
            self._load_landmarks()

        self.channels_by_pipeline.clear()
        for pipeline in self.pipelines:
            channel = await self._resolve_text_channel(pipeline.channel_id)
            if channel:
                self.channels_by_pipeline[pipeline.name] = channel
                logger.info(
                    f"Pipeline '{pipeline.name}' -> #{channel.name} ({pipeline.channel_id})"
                )
            else:
                logger.error(
                    f"Could not find channel with ID {pipeline.channel_id} for pipeline '{pipeline.name}'"
                )

        if self.settings.discord_log_channel_id:
            maybe_log_channel = await self._resolve_text_channel(
                self.settings.discord_log_channel_id
            )
            if maybe_log_channel:
                self.log_channel = maybe_log_channel

                permissions = maybe_log_channel.permissions_for(maybe_log_channel.guild.me)
                if not permissions.send_messages:
                    logger.error(
                        "Bot lacks send_messages permission in log channel #%s (%s)",
                        maybe_log_channel.name,
                        self.settings.discord_log_channel_id,
                    )
                if not permissions.view_channel:
                    logger.error(
                        "Bot lacks view_channel permission in log channel #%s (%s)",
                        maybe_log_channel.name,
                        self.settings.discord_log_channel_id,
                    )

                self._setup_discord_log_handler()
                logger.info(
                    f"Discord log channel configured: #{maybe_log_channel.name} ({self.settings.discord_log_channel_id})"
                )
                try:
                    await maybe_log_channel.send("```log\nlog-forwarder: online\n```")
                except discord.HTTPException as e:
                    logger.error(
                        "Could not send startup probe to log channel ID %s (status=%s code=%s): %s",
                        self.settings.discord_log_channel_id,
                        getattr(e, "status", "?"),
                        getattr(e, "code", "?"),
                        e,
                    )
            else:
                logger.error(
                    f"Could not find log channel with ID {self.settings.discord_log_channel_id}"
                )

        for pipeline in self.pipelines:
            channel = self.channels_by_pipeline.get(pipeline.name)
            if not channel:
                continue

            embed = discord.Embed(
                title="🏠 Housing Bot Online",
                description=f"Pipeline '{pipeline.name}' is now monitoring listings.",
                color=discord.Color.green(),
            )
            embed.add_field(
                name="Active Scrapers",
                value=", ".join(f"{s.name}:{s.instance_name}" for s in pipeline.scrapers) or "None",
                inline=False,
            )
            cities = ", ".join([city for city in pipeline.cities if city]) or "(all/default)"
            embed.add_field(name="Cities", value=cities, inline=False)
            embed.add_field(
                name="Scrape Interval",
                value=f"Every {self.settings.scrape_interval_seconds} seconds",
                inline=False,
            )
            await channel.send(embed=embed)

        if not self.channels_by_pipeline:
            logger.warning("No valid notification channels configured")
        elif not self.scrape_loop.is_running():
            self.scrape_loop.start()

        if not self.watchdog_loop.is_running():
            self.watchdog_loop.start()

    @tasks.loop(seconds=300)  # Default, will be updated in on_ready
    async def scrape_loop(self):
        """Periodic scraping task."""
        await self._run_scrape()

    @scrape_loop.error
    async def scrape_loop_error(self, exception: Exception):
        """Handle uncaught exceptions in scrape loop."""
        logger.error(
            "Unhandled exception in scrape loop",
            exc_info=(type(exception), exception, exception.__traceback__),
        )
        await self._notify_operator_error(
            title="Scrape loop failed",
            details=str(exception),
            exception=exception,
            alert_key="scrape-loop-error",
            cooldown_seconds=300,
        )

    @tasks.loop(seconds=60)
    async def watchdog_loop(self):
        """Watchdog to ensure background scraping keeps running."""
        if self.is_closed():
            return

        if not self.scrape_loop.is_running() and not self._is_scraping:
            logger.error("Scrape loop stopped unexpectedly; restarting")
            await self._notify_operator_error(
                title="Scrape loop stopped",
                details="Detected stopped scrape task, attempting automatic restart.",
                alert_key="scrape-loop-stopped",
                cooldown_seconds=900,
            )
            try:
                self.scrape_loop.start()
            except RuntimeError as e:
                logger.error("Failed to restart scrape loop: %s", e)

    @watchdog_loop.before_loop
    async def before_watchdog_loop(self):
        """Wait until bot is ready before watchdog starts."""
        await self.wait_until_ready()

    @watchdog_loop.error
    async def watchdog_loop_error(self, exception: Exception):
        """Report watchdog errors."""
        logger.error(
            "Unhandled exception in watchdog loop",
            exc_info=(type(exception), exception, exception.__traceback__),
        )
        await self._notify_operator_error(
            title="Watchdog loop failed",
            details=str(exception),
            exception=exception,
            alert_key="watchdog-loop-error",
            cooldown_seconds=300,
        )

    @scrape_loop.before_loop
    async def before_scrape_loop(self):
        """Wait until bot is ready before starting the loop."""
        await self.wait_until_ready()
        # Update the loop interval from settings
        self.scrape_loop.change_interval(seconds=self.settings.scrape_interval_seconds)

    async def _run_scrape(self, city_filter: Optional[str] = None):
        """Run all scrapers and send notifications for new listings."""
        if self._is_scraping:
            logger.debug("Scrape already in progress, skipping")
            return

        self._is_scraping = True
        try:
            for pipeline in self.pipelines:
                channel = self.channels_by_pipeline.get(pipeline.name)
                if not channel:
                    logger.warning(
                        f"Skipping pipeline '{pipeline.name}' because channel is not available"
                    )
                    continue

                current_listings = await self._collect_channel_listings(
                    channel_id=channel.id,
                    only_new=True,
                    update_seen=True,
                    pipeline=pipeline,
                    city_filter=city_filter,
                )
                for listing in current_listings:
                    await self._send_notification(
                        listing,
                        channel=channel,
                        pipeline_name=pipeline.name,
                        city=listing.city or "",
                    )
                    await asyncio.sleep(1)

        finally:
            self._is_scraping = False

    async def _collect_channel_listings(
        self,
        channel_id: int,
        only_new: bool,
        update_seen: bool,
        pipeline: Optional[ScraperPipeline] = None,
        city_filter: Optional[str] = None,
    ) -> list[HousingListing]:
        """Collect listings for a specific channel across its configured scrapers."""
        target_pipeline = pipeline or next(
            (p for p in self.pipelines if p.channel_id == channel_id), None
        )
        if not target_pipeline:
            return []

        cities_to_scrape = target_pipeline.cities or [""]
        if city_filter:
            if not target_pipeline.cities or any(city_filter.lower() in c.lower() for c in target_pipeline.cities):
                cities_to_scrape = [city_filter]
            else:
                logger.info("City '%s' not in pipeline '%s' cities, skipping", city_filter, target_pipeline.name)
                return []

        collected_new_listings: list[HousingListing] = []
        collected_current_listings: list[HousingListing] = []
        
        for scraper in target_pipeline.scrapers:
            for city in cities_to_scrape:
                try:
                    listings = await scraper.fetch_listings(city=city or None)
                    collected_current_listings.extend(listings)
                    
                    new_listings = scraper.filter_new_listings(listings)
                    if new_listings:
                        collected_new_listings.extend(new_listings)
                        if update_seen:
                            scraper.mark_as_seen({l.id for l in new_listings})
                except Exception as e:
                    logger.error("Error scraping %s in %s: %s", scraper.name, city, e)
        
        # Persist seen IDs if updated
        if update_seen:
            self.save_seen_cache()

        self.last_scrape_results[channel_id] = collected_current_listings
        return collected_new_listings if only_new else collected_current_listings

    async def _send_filter_matches(
        self,
        ctx: commands.Context,
        listings: list[HousingListing],
        mode_label: str,
        filter_name: str = "Default",
        full: bool = False,
    ):
        """Send a compact or full preview of listings matching the caller's filter(s)."""
        if not isinstance(ctx.channel, discord.TextChannel):
            return

        filters_to_check = []
        if filter_name.lower() == "all":
            all_filters = self.user_filter_store.get_filters_for_channel(ctx.channel.id)
            filters_to_check = [f for f in all_filters if f.user_id == ctx.author.id and f.enabled]
            if not filters_to_check:
                await ctx.send("You don't have any **enabled** filters in this channel.")
                return
        else:
            filter_model = self.get_user_filter(ctx.channel.id, ctx.author.id, filter_name)
            if not filter_model.enabled:
                await ctx.send(f"The filter '{filter_name}' is currently disabled. Use `/filter {filter_name}` to enable it.")
                return
            filters_to_check = [filter_model]

        # Sort listings by scraped_at descending (most recent first)
        sorted_listings = sorted(listings, key=lambda l: l.scraped_at, reverse=True)

        # Process each filter
        total_matches = 0
        for f in filters_to_check:
            matches_with_dist = []
            for listing in sorted_listings:
                dist = None
                if f.reference_location:
                    from house_scraper.models import estimate_distance_to_reference
                    dist = estimate_distance_to_reference(
                        listing.location, 
                        listing.title_with_city(), 
                        f.reference_location, 
                        f.reference_coordinates
                    )
                
                if f.matches(listing):
                    matches_with_dist.append((listing, dist))
            
            total_matches += len(matches_with_dist)
            
            if not matches_with_dist:
                await ctx.send(f"No matches for filter '**{f.name}**' in the {mode_label}.")
                continue

            if full:
                # Send full embeds for each (capped at 5 to avoid spam)
                await ctx.send(f"🏠 **{len(matches_with_dist)} matches for {f.name}** (showing first 5):")
                for listing, dist in matches_with_dist[:5]:
                    embed = self._create_embed(listing, [f])
                    footer_parts = [f"Filter: {f.name}", f"Scraped: {listing.scraped_at.strftime('%Y-%m-%d %H:%M')}"]
                    if dist is not None:
                        footer_parts.append(f"Dist: {dist}km")
                    embed.set_footer(text=" | ".join(footer_parts))
                    await ctx.send(embed=embed)
                if len(matches_with_dist) > 5:
                    await ctx.send(f"… and {len(matches_with_dist) - 5} more. Use `/matches {f.name}` for the summary.")
            else:
                embed = discord.Embed(
                    title=f"🏠 Matches: {f.name}",
                    description=f"Found {len(matches_with_dist)} matches from the {mode_label}.",
                    color=discord.Color.green(),
                )
                preview_lines = []
                current_len = 0
                shown_count = 0
                for listing, dist in matches_with_dist[:10]:
                    details = [listing.price]
                    if listing.effective_bedrooms is not None:
                        details.append(f"{listing.effective_bedrooms} bed")
                    if dist is not None:
                        details.append(f"{dist}km")
                    date_str = listing.scraped_at.strftime("%d/%m")
                    line = f"[{listing.title_with_city()}]({listing.url}) | {' | '.join(details)} | {date_str}"
                    
                    # Discord limit is 1024 for field values.
                    if current_len + len(line) + 1 > 1000:
                        break
                    
                    preview_lines.append(line)
                    current_len += len(line) + 1
                    shown_count += 1
                
                embed.add_field(name="Top results", value="\n".join(preview_lines), inline=False)
                if len(matches_with_dist) > shown_count:
                    embed.set_footer(text=f"Showing {shown_count} of {len(matches_with_dist)} results.")
                await ctx.send(embed=embed)

        if total_matches == 0 and len(filters_to_check) == 1:
            # Provide debug hint only for single-filter checks
            f = filters_to_check[0]
            debug_msg = f"No matches for filter '**{f.name}**' in the {mode_label}."
            
            candidates = listings if listings else self.last_scrape_results.get(ctx.channel.id, [])
            if candidates:
                sample = candidates[0]
                reasons = []
                if f.property_types and sample.normalized_property_type not in f.property_types:
                    reasons.append(f"type mismatch ({sample.normalized_property_type} not in {f.property_types})")
                if f.cities and sample.city not in f.cities:
                    reasons.append(f"city mismatch ({sample.city} not in {f.cities})")
                if f.max_price and (sample.numeric_price or 0) > f.max_price:
                    reasons.append(f"price too high (€{sample.numeric_price} > €{f.max_price})")
                if f.reference_location and f.max_distance_km:
                    from house_scraper.models import estimate_distance_to_reference
                    dist = estimate_distance_to_reference(sample.location, sample.title_with_city(), f.reference_location, f.reference_coordinates)
                    if dist and dist > f.max_distance_km:
                        reasons.append(f"too far ({dist}km > {f.max_distance_km}km)")
                
                if reasons:
                    debug_msg += f"\n\n*Debug: A sample listing ('{sample.title[:30]}...') failed because: {', '.join(reasons)}*"
                else:
                    debug_msg += "\n\n*Debug: The listings passed basic checks but failed for an unknown reason (maybe exact city spelling or property type).* "
            else:
                debug_msg += " (No listings were found to check against)."
            
            await ctx.send(debug_msg)

    def _scraper_cache_key(self, scraper: BaseScraper) -> str:
        """Build cache key for scraper runtime state."""
        return f"{scraper.name}:{scraper.instance_name}"

    def _setup_logging(self, data_dir: Path):
        """Configure file and console logging."""
        log_file = data_dir / "house_bot.log"
        data_dir.mkdir(parents=True, exist_ok=True)

        formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

        # Console handler
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)

        # File handler
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)

        root_logger = logging.getLogger()
        root_logger.setLevel(logging.INFO)
        root_logger.addHandler(console_handler)
        root_logger.addHandler(file_handler)
        root_logger.addHandler(DiscordLogHandler(self))
        
        logger.info("Logging initialized to %s", log_file)

    def _load_seen_cache(self):
        """Load seen listing IDs from persistent cache into scraper instances."""
        self.seen_cache.load()

        scraper_count = 0
        restored_total = 0
        for pipeline in self.pipelines:
            for scraper in pipeline.scrapers:
                scraper_count += 1
                cache_key = self._scraper_cache_key(scraper)
                seen_ids = self.seen_cache.get_seen_ids(cache_key)
                if seen_ids:
                    scraper.mark_as_seen(seen_ids)
                    restored_total += len(seen_ids)

        self._seen_cache_loaded = True
        logger.info(
            "Restored seen listings cache for %s scraper instances (%s IDs)",
            scraper_count,
            restored_total,
        )

    def _load_user_filters(self):
        """Load saved member alert filters from persistent storage."""
        self.user_filter_store.load()
        self._user_filters_loaded = True
        logger.info("Loaded %s saved user housing filters", len(self.user_filter_store._store))

    def _load_landmarks(self):
        """Load shared landmark presets and custom additions."""
        self.landmark_store.load()
        self._landmarks_loaded = True
        logger.info("Loaded %s shared landmarks", len(self.landmark_store._store))

    def _persist_scraper_seen_ids(self, scraper: BaseScraper):
        """Persist seen IDs for one scraper instance."""
        cache_key = self._scraper_cache_key(scraper)
        self.seen_cache.set_seen_ids(cache_key, scraper.get_seen_ids())
        try:
            self.seen_cache.save()
        except OSError as e:
            logger.warning("Failed to persist seen listings cache: %s", e)

    def save_seen_cache(self):
        """Persist the seen listing IDs to disk."""
        try:
            self.seen_cache.save()
        except OSError as e:
            logger.warning("Failed to persist seen listings cache: %s", e)

    def get_user_filter(self, channel_id: int, user_id: int, name: str = "Default") -> UserHousingFilter:
        """Return the current filter state for a member in a channel."""
        return self.user_filter_store.get_filter(channel_id, user_id, name)

    def save_user_filter(self, filter_model: UserHousingFilter):
        """Persist a member's filter settings."""
        # Don't auto-delete filters that have a custom name (even if empty/disabled)
        is_default = filter_model.name.lower().strip() == "default"
        
        if is_default and not self._has_any_filter_value(filter_model) and not filter_model.enabled:
            self.user_filter_store.clear_filter(filter_model.channel_id, filter_model.user_id, filter_model.name)
        else:
            self.user_filter_store.set_filter(filter_model)

        try:
            self.user_filter_store.save()
        except OSError as e:
            logger.warning("Failed to persist user housing filters: %s", e)

    def _has_any_filter_value(self, filter_model: UserHousingFilter) -> bool:
        """Return whether any actual filter is configured."""
        return any(
            [
                bool(filter_model.property_types),
                bool(filter_model.cities),
                bool(filter_model.furnished),
                filter_model.max_price is not None,
                filter_model.min_area is not None,
                filter_model.min_bedrooms is not None,
                filter_model.max_price_per_room is not None,
                filter_model.max_price_per_bedroom is not None,
                bool(filter_model.reference_location and filter_model.max_distance_km is not None),
            ]
        )

    def _has_active_filter(self, filter_model: UserHousingFilter) -> bool:
        """Enable alerts when at least one filter value is configured."""
        return self._has_any_filter_value(filter_model)

    def get_channel_filter_cities(self, channel_id: int) -> list[str]:
        """List the cities associated with the pipeline behind a channel."""
        for pipeline in self.pipelines:
            if pipeline.channel_id == channel_id:
                return [city for city in pipeline.cities if city]
        return []

    def list_landmarks(self) -> list[SharedLandmark]:
        """Return all shared landmarks."""
        return self.landmark_store.list_landmarks()

    def get_landmark(self, key: str) -> Optional[SharedLandmark]:
        """Resolve one shared landmark."""
        return self.landmark_store.get_landmark(key)

    def search_landmarks(self, query: str) -> list[SharedLandmark]:
        """Search landmarks by name or query text."""
        normalized_query = normalize_filter_value(query)
        exact = []
        partial = []
        for landmark in self.list_landmarks():
            haystacks = [
                normalize_filter_value(landmark.name),
                normalize_filter_value(landmark.query),
            ]
            if any(normalized_query == haystack for haystack in haystacks):
                exact.append(landmark)
            elif any(normalized_query in haystack for haystack in haystacks):
                partial.append(landmark)
        return exact + partial

    def create_shared_landmark(
        self,
        name: str,
        query: str,
        coordinates: tuple[float, float],
        created_by_user_id: int,
    ) -> SharedLandmark:
        """Create a new landmark with a unique key."""
        base_key = slugify_landmark_name(name)
        candidate_key = base_key
        suffix = 2
        while self.get_landmark(candidate_key):
            candidate_key = f"{base_key}-{suffix}"
            suffix += 1
        return SharedLandmark(
            key=candidate_key,
            name=name.strip(),
            query=query.strip(),
            latitude=coordinates[0],
            longitude=coordinates[1],
            created_by_user_id=created_by_user_id,
        )

    def save_landmark(self, landmark: SharedLandmark):
        """Persist a shared landmark."""
        self.landmark_store.upsert_landmark(landmark)
        try:
            self.landmark_store.save()
        except OSError as e:
            logger.warning("Failed to persist shared landmarks: %s", e)

    def apply_landmark_to_filter(self, filter_model: UserHousingFilter, landmark: SharedLandmark):
        """Copy a shared landmark into a user's filter."""
        filter_model.reference_landmark_key = landmark.key
        filter_model.reference_location = landmark.query
        if landmark.coordinates:
            filter_model.reference_latitude = landmark.coordinates[0]
            filter_model.reference_longitude = landmark.coordinates[1]
        else:
            filter_model.reference_latitude = None
            filter_model.reference_longitude = None

    async def refresh_filter_panel(
        self,
        channel_id: int,
        message_id: int,
        filter_model: UserHousingFilter,
    ):
        """Refresh the interactive filter message after a modal saves data."""
        channel = self.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        try:
            message = await channel.fetch_message(message_id)
            await message.edit(
                embed=self.build_filter_embed(filter_model),
                view=HousingFilterView(self, filter_model),
            )
        except discord.HTTPException:
            logger.warning("Could not refresh housing filter panel message %s", message_id)

    def build_filter_embed(self, filter_model: UserHousingFilter) -> discord.Embed:
        """Build an embed showing a user's current per-channel preferences."""
        title = f"🏷️ Housing Filter: {filter_model.name}"
        description = (
            "Pick the housing you want in this channel. "
            "You’ll only get tagged when a new listing matches your saved filters."
        )
        embed = discord.Embed(
            title=title,
            description=description,
            color=discord.Color.green() if filter_model.enabled else discord.Color.orange(),
        )
        embed.add_field(
            name="Status",
            value="✅ Alerts enabled" if filter_model.enabled else "⏸️ Alerts disabled",
            inline=False,
        )
        embed.add_field(
            name="Your filters",
            value="\n".join(filter_model.summary_lines()),
            inline=False,
        )
        embed.set_footer(
            text=(
                "Use the shared-location dropdown, Search locations, or Add location. "
                "Paste coordinates like 51.9176, 4.4867 for fast custom spots."
            )
        )
        return embed

    def _build_search_params(self, city_override: str = "") -> dict:
        """Build search parameters from settings with optional city override."""
        search_params = {}
        if city_override:
            search_params["city"] = city_override
        elif self.settings.default_city:
            search_params["city"] = normalize_city_query(self.settings.default_city)

        if self.settings.min_price:
            search_params["min_price"] = self.settings.min_price
        if self.settings.max_price:
            search_params["max_price"] = self.settings.max_price
        if self.settings.min_area:
            search_params["min_area"] = self.settings.min_area
        if self.settings.min_bedrooms:
            search_params["min_bedrooms"] = self.settings.min_bedrooms
        return search_params

    async def _send_notification(
        self,
        listing: HousingListing,
        channel: discord.TextChannel,
        pipeline_name: str,
        city: str,
    ):
        """Send a Discord notification for a new listing."""
        try:
            # Find which users/filters matched
            matching_filters = [
                f for f in self.user_filter_store.get_filters_for_channel(channel.id)
                if f.matches(listing)
            ]
            
            embed = self._create_embed(listing, matching_filters)
            
            user_ids = sorted({f.user_id for f in matching_filters})
            content = self._build_match_mention_text(user_ids)
            allowed_mentions = discord.AllowedMentions(users=True, roles=False, everyone=False)
            await channel.send(content=content or None, embed=embed, allowed_mentions=allowed_mentions)
            logger.info(
                "Sent notification pipeline=%s city=%s channel=%s listing=%s matched_users=%s",
                pipeline_name,
                city or "(default)",
                channel.id,
                listing.title[:50],
                len(matching_user_ids),
            )

        except discord.HTTPException as e:
            logger.error(f"Failed to send notification: {e}")
            await self._notify_operator_error(
                title="Notification send failed",
                details=f"channel={channel.id} pipeline={pipeline_name} city={city or '(default)'}",
                exception=e,
                alert_key=f"notify-send-failed:{channel.id}:{pipeline_name}:{city or '(default)'}",
                cooldown_seconds=600,
            )

    def _get_matching_user_ids(self, channel_id: int, listing: HousingListing) -> list[int]:
        """Return all users in the channel whose saved filters match the listing."""
        matched_user_ids = []
        for filter_model in self.user_filter_store.get_filters_for_channel(channel_id):
            if filter_model.matches(listing):
                matched_user_ids.append(filter_model.user_id)
        return sorted(set(matched_user_ids))

    def _build_match_mention_text(self, user_ids: list[int]) -> str:
        """Format member mentions for a matching listing alert."""
        if not user_ids:
            return ""
        mentions = " ".join(f"<@{user_id}>" for user_id in user_ids)
        return f"Match for {mentions}"

    def _should_send_alert(self, alert_key: str, cooldown_seconds: int) -> bool:
        """Rate-limit alerts by key to avoid noisy spam."""
        now = time.monotonic()
        last_sent = self._last_alert_at.get(alert_key, 0.0)
        if now - last_sent < cooldown_seconds:
            return False
        self._last_alert_at[alert_key] = now
        return True

    async def _notify_operator_error(
        self,
        title: str,
        details: str,
        exception: Optional[Exception] = None,
        alert_key: str = "runtime-error",
        cooldown_seconds: int = 300,
    ):
        """Send error alert to log/notification channels and DM configured operator."""
        alert_user_id = self.settings.discord_alert_user_id
        if not alert_user_id:
            return
        if not self._should_send_alert(alert_key, cooldown_seconds):
            return

        mention = f"<@{alert_user_id}>"
        exc_line = ""
        trace_line = ""
        if exception:
            exc_line = f"{type(exception).__name__}: {exception}"
            trace_line = "\n".join(traceback.format_exception_only(type(exception), exception)).strip()

        payload_parts = [
            f"🚨 {mention} **{title}**",
            details,
        ]
        if exc_line:
            payload_parts.append(exc_line)
        if trace_line and trace_line != exc_line:
            payload_parts.append(trace_line)

        payload = "\n".join(payload_parts)
        if len(payload) > 1800:
            payload = payload[:1797] + "..."

        # Preferred target: dedicated log channel, fallback to primary pipeline channel.
        target_channels: list[discord.TextChannel] = []
        if self.log_channel:
            target_channels.append(self.log_channel)
        primary_channel = self.channels_by_pipeline.get("primary")
        if primary_channel and primary_channel not in target_channels:
            target_channels.append(primary_channel)

        for channel in target_channels:
            try:
                await channel.send(payload)
                break
            except discord.HTTPException as e:
                logger.error("Failed to send operator alert to channel %s: %s", channel.id, e)

        # DM fallback for direct visibility.
        try:
            user = self.get_user(alert_user_id) or await self.fetch_user(alert_user_id)
            if user:
                await user.send(payload)
        except discord.HTTPException as e:
            logger.error("Failed to DM operator alert to user %s: %s", alert_user_id, e)

    async def on_error(self, event_method: str, *args, **kwargs):
        """Catch global event handler errors and alert operator."""
        logger.exception("Unhandled error in event %s", event_method)
        await self._notify_operator_error(
            title="Unhandled Discord event error",
            details=f"event={event_method}",
            alert_key=f"event-error:{event_method}",
            cooldown_seconds=300,
        )

    async def on_command_error(self, context: commands.Context, exception: commands.CommandError):
        """Handle command-level errors and alert operator for unexpected failures."""
        if isinstance(exception, commands.CommandNotFound):
            return

        logger.error(
            "Command error for %s",
            context.command,
            exc_info=(type(exception), exception, exception.__traceback__),
        )
        await self._notify_operator_error(
            title="Command execution error",
            details=f"command={context.command} author={context.author.id}",
            exception=exception,
            alert_key=f"command-error:{getattr(context.command, 'qualified_name', 'unknown')}",
            cooldown_seconds=300,
        )

    def enqueue_log_message(self, message: str):
        """Queue a log message to be sent to the Discord log channel."""
        if not self.log_channel:
            return
        if not self._event_loop or not self._event_loop.is_running():
            return

        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        try:
            if running_loop and running_loop is self._event_loop:
                self.log_queue.put_nowait(message)
            else:
                self._event_loop.call_soon_threadsafe(self.log_queue.put_nowait, message)
        except RuntimeError:
            return

    def _setup_discord_log_handler(self):
        """Attach a logging handler that forwards logs to Discord."""
        if self.discord_log_handler:
            return

        handler = DiscordLogHandler(self)
        handler.setLevel(logging.NOTSET)
        handler.setFormatter(
            logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
        )
        logging.getLogger().addHandler(handler)
        self.discord_log_handler = handler

        if not self.log_dispatch_task:
            self.log_dispatch_task = asyncio.create_task(self._dispatch_log_messages())

    async def _dispatch_log_messages(self):
        """Background task that forwards queued logs to Discord."""
        while True:
            message = await self.log_queue.get()
            if not self.log_channel:
                continue

            chunks = [message[i : i + 1800] for i in range(0, len(message), 1800)] or [""]
            for chunk in chunks:
                try:
                    await self.log_channel.send(f"```log\n{chunk}\n```")
                except discord.HTTPException as e:
                    sys.stderr.write(
                        "[log-forwarder] send failed "
                        f"status={getattr(e, 'status', '?')} "
                        f"code={getattr(e, 'code', '?')} "
                        f"error={e}\n"
                    )
                    break
                await asyncio.sleep(0.2)

    async def close(self):
        """Close bot and detach runtime logging resources."""
        if self.discord_log_handler:
            logging.getLogger().removeHandler(self.discord_log_handler)
            self.discord_log_handler = None

        if self.log_dispatch_task:
            self.log_dispatch_task.cancel()
            self.log_dispatch_task = None

        if self.watchdog_loop.is_running():
            self.watchdog_loop.cancel()

        await super().close()

    def _create_embed(self, listing: HousingListing, matching_filters: list[UserHousingFilter] = None) -> discord.Embed:
        """Create a Discord embed from a listing."""
        from house_scraper.models import estimate_distance_to_reference

        # Determine color based on source
        colors = {
            "pararius": discord.Color.from_rgb(0, 166, 81),  # Green
            "kamernet": discord.Color.from_rgb(255, 107, 0),  # Orange
            "huurzone": discord.Color.from_rgb(0, 150, 255), # Blue
        }
        color = colors.get(listing.source.lower(), discord.Color.blurple())
        title_with_city = listing.title_with_city()

        embed = discord.Embed(
            title=f"🏠 {title_with_city[:253]}",
            url=listing.url,
            color=color,
            timestamp=listing.scraped_at,
        )

        # Add main fields
        embed.add_field(name="💰 Price", value=listing.price, inline=True)

        if listing.area:
            embed.add_field(name="📐 Area", value=listing.area, inline=True)

        if listing.bedrooms is not None:
            embed.add_field(name="🛏️ Bedrooms", value=str(listing.bedrooms), inline=True)

        # Rental period
        if listing.rental_period:
            embed.add_field(name="📆 Rental Period", value=listing.rental_period, inline=True)

        # Furnishing translation
        furnish_val = listing.normalized_furnished
        furnish_text = None
        if furnish_val == "furnished":
            furnish_text = "Furnished"
        elif furnish_val == "upholstered":
            furnish_text = "Decorated"
        elif furnish_val == "unfurnished":
            furnish_text = "Unfurnished (Bare)"
        
        if furnish_text:
            embed.add_field(name="🛋️ Interior", value=furnish_text, inline=True)

        # Add distance and filter info if available
        if matching_filters:
            filter_details = []
            for f in matching_filters:
                dist_str = ""
                if f.reference_location:
                    dist = estimate_distance_to_reference(
                        location=listing.location,
                        fallback_location=listing.title_with_city(),
                        reference_location=f.reference_location,
                        reference_coordinates=f.reference_coordinates,
                    )
                    if dist is not None:
                        dist_str = f" ({dist} km from {f.reference_location})"
                
                filter_details.append(f"**{f.name}**{dist_str}")
            
            if filter_details:
                embed.add_field(name="🎯 Matched Filters", value="\n".join(filter_details), inline=False)

        # Add description
        if listing.description:
            desc = listing.description[:1024]
            if len(listing.description) > 1024:
                desc = desc[:1021] + "..."
            embed.add_field(name="📝 Description", value=desc, inline=False)

        # Add image
        if listing.image_url:
            embed.set_thumbnail(url=listing.image_url)

        embed.set_footer(text=f"Source: {listing.source.title()}")
        return embed


async def run_bot(settings: Settings, pipelines: list[ScraperPipeline]):
    """Run the Discord bot."""
    if not settings.discord_token:
        raise ValueError("Discord token not configured. Set DISCORD_TOKEN in .env file.")

    if not settings.discord_channel_id:
        raise ValueError(
            "Discord channel ID not configured. Set DISCORD_CHANNEL_ID in .env file."
        )

    bot = HousingBot(settings=settings, pipelines=pipelines)

    try:
        await bot.start(settings.discord_token)
    except discord.LoginFailure:
        logger.error("Invalid Discord token. Please check your DISCORD_TOKEN.")
        raise
    except Exception as e:
        logger.error(f"Bot error: {e}")
        raise
    finally:
        if not bot.is_closed():
            await bot.close()
