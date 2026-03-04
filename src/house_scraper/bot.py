"""Discord bot service for housing notifications."""

import asyncio
import logging
from typing import Optional

import discord
from discord.ext import commands, tasks

from house_scraper.config import Settings
from house_scraper.models import HousingListing
from house_scraper.scrapers.base import BaseScraper
from house_scraper.system_info import get_footer_text

logger = logging.getLogger(__name__)


class HousingBot(commands.Bot):
    """Discord bot for housing notifications."""

    def __init__(
        self,
        settings: Settings,
        scrapers: list[BaseScraper],
        **kwargs,
    ):
        """
        Initialize the housing bot.

        Args:
            settings: Application settings
            scrapers: List of scrapers to use
        """
        intents = discord.Intents.default()
        intents.message_content = True

        super().__init__(
            command_prefix="!house ",
            intents=intents,
            **kwargs,
        )

        self.settings = settings
        self.scrapers = scrapers
        self.notification_channel: Optional[discord.TextChannel] = None
        self._is_scraping = False

        # Register commands
        self._register_commands()

    def _register_commands(self):
        """Register bot commands."""

        @self.command(name="status")
        async def status_command(ctx: commands.Context):
            """Check bot status and active scrapers."""
            scraper_names = [s.name for s in self.scrapers]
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
            await ctx.send(embed=embed)

        @self.command(name="scrape")
        async def scrape_command(ctx: commands.Context):
            """Manually trigger a scrape."""
            if self._is_scraping:
                await ctx.send("⏳ Already scraping, please wait...")
                return

            await ctx.send("🔍 Starting manual scrape...")
            await self._run_scrape()
            await ctx.send("✅ Scrape complete!")

        @self.command(name="start")
        async def start_command(ctx: commands.Context):
            """Start the automatic scraping loop."""
            if self.scrape_loop.is_running():
                await ctx.send("⚠️ Scraping is already running!")
                return

            self.scrape_loop.start()
            await ctx.send("✅ Started automatic scraping!")

        @self.command(name="stop")
        async def stop_command(ctx: commands.Context):
            """Stop the automatic scraping loop."""
            if not self.scrape_loop.is_running():
                await ctx.send("⚠️ Scraping is not running!")
                return

            self.scrape_loop.cancel()
            await ctx.send("🛑 Stopped automatic scraping!")

        @self.command(name="help_house")
        async def help_house_command(ctx: commands.Context):
            """Show help for housing bot commands."""
            embed = discord.Embed(
                title="🏠 Housing Bot Commands",
                description="Available commands:",
                color=discord.Color.blue(),
            )
            embed.add_field(
                name="!house status",
                value="Check bot status and active scrapers",
                inline=False,
            )
            embed.add_field(
                name="!house scrape",
                value="Manually trigger a scrape",
                inline=False,
            )
            embed.add_field(
                name="!house start",
                value="Start automatic scraping",
                inline=False,
            )
            embed.add_field(
                name="!house stop",
                value="Stop automatic scraping",
                inline=False,
            )
            await ctx.send(embed=embed)

    async def setup_hook(self):
        """Called when the bot is ready to start."""
        logger.info("Bot setup hook called")

    async def on_ready(self):
        """Called when the bot has connected to Discord."""
        logger.info(f"Logged in as {self.user} (ID: {self.user.id})")

        # Get the notification channel
        if self.settings.discord_channel_id:
            self.notification_channel = self.get_channel(self.settings.discord_channel_id)
            if self.notification_channel:
                logger.info(f"Notification channel: #{self.notification_channel.name}")

                # Send startup message
                embed = discord.Embed(
                    title="🏠 Housing Bot Online",
                    description="I'm now monitoring housing websites for new listings!",
                    color=discord.Color.green(),
                )
                embed.add_field(
                    name="Active Scrapers",
                    value=", ".join(s.name for s in self.scrapers) or "None",
                    inline=False,
                )
                embed.add_field(
                    name="Scrape Interval",
                    value=f"Every {self.settings.scrape_interval_seconds} seconds",
                    inline=False,
                )
                await self.notification_channel.send(embed=embed)

                # Start the scraping loop
                if not self.scrape_loop.is_running():
                    self.scrape_loop.start()
            else:
                logger.error(
                    f"Could not find channel with ID {self.settings.discord_channel_id}"
                )
        else:
            logger.warning("No notification channel configured")

    @tasks.loop(seconds=300)  # Default, will be updated in on_ready
    async def scrape_loop(self):
        """Periodic scraping task."""
        await self._run_scrape()

    @scrape_loop.before_loop
    async def before_scrape_loop(self):
        """Wait until bot is ready before starting the loop."""
        await self.wait_until_ready()
        # Update the loop interval from settings
        self.scrape_loop.change_interval(seconds=self.settings.scrape_interval_seconds)

    async def _run_scrape(self):
        """Run all scrapers and send notifications for new listings."""
        if self._is_scraping:
            logger.debug("Scrape already in progress, skipping")
            return

        self._is_scraping = True
        try:
            for scraper in self.scrapers:
                try:
                    # Build search parameters from settings
                    search_params = {}
                    if self.settings.default_city:
                        search_params["city"] = self.settings.default_city
                    if self.settings.min_price:
                        search_params["min_price"] = self.settings.min_price
                    if self.settings.max_price:
                        search_params["max_price"] = self.settings.max_price
                    if self.settings.min_area:
                        search_params["min_area"] = self.settings.min_area
                    if self.settings.min_bedrooms:
                        search_params["min_bedrooms"] = self.settings.min_bedrooms

                    listings = await scraper.scrape(**search_params)

                    for listing in listings:
                        await self._send_notification(listing)
                        # Small delay to avoid rate limiting
                        await asyncio.sleep(1)

                except Exception as e:
                    logger.error(f"Error scraping {scraper.name}: {e}")

        finally:
            self._is_scraping = False

    async def _send_notification(self, listing: HousingListing):
        """Send a Discord notification for a new listing."""
        if not self.notification_channel:
            logger.warning("No notification channel set, skipping notification")
            return

        try:
            embed = self._create_embed(listing)
            await self.notification_channel.send(embed=embed)
            logger.info(f"Sent notification for listing: {listing.title[:50]}")

        except discord.HTTPException as e:
            logger.error(f"Failed to send notification: {e}")

    def _create_embed(self, listing: HousingListing) -> discord.Embed:
        """Create a Discord embed from a listing."""
        # Determine color based on source
        colors = {
            "pararius": discord.Color.from_rgb(0, 166, 81),  # Green
            "kamernet": discord.Color.from_rgb(255, 107, 0),  # Orange
        }
        color = colors.get(listing.source.lower(), discord.Color.blurple())

        embed = discord.Embed(
            title=f"🏠 {listing.title[:253]}",  # Leave room for emoji
            url=listing.url,
            color=color,
            timestamp=listing.scraped_at,
        )

        # Add main fields
        embed.add_field(name="📍 Location", value=listing.location, inline=True)
        embed.add_field(name="💰 Price", value=listing.price, inline=True)

        if listing.area:
            embed.add_field(name="📐 Area", value=listing.area, inline=True)

        if listing.bedrooms is not None:
            embed.add_field(name="🛏️ Bedrooms", value=str(listing.bedrooms), inline=True)

        if listing.property_type:
            embed.add_field(name="🏢 Type", value=listing.property_type, inline=True)

        # Rental period is crucial - show prominently
        if listing.rental_period:
            embed.add_field(name="📆 Rental Period", value=listing.rental_period, inline=True)

        if listing.available_from:
            embed.add_field(name="📅 Available", value=listing.available_from, inline=True)

        # Distance to TU Delft campus
        distance = listing.distance_to_campus
        if distance is not None:
            embed.add_field(name="🎓 Distance to TU Delft", value=f"{distance} km", inline=True)

        if listing.furnished:
            embed.add_field(name="🛋️ Interior", value=listing.furnished, inline=True)

        # Add description if available
        if listing.description:
            # Truncate description to fit Discord limits
            desc = listing.description[:1024]
            if len(listing.description) > 1024:
                desc = desc[:1021] + "..."
            embed.add_field(name="📝 Description", value=desc, inline=False)

        # Add image
        if listing.image_url:
            embed.set_thumbnail(url=listing.image_url)

        # Footer with host info and source
        embed.set_footer(text=f"{get_footer_text()} | {listing.source.capitalize()}")

        return embed


async def run_bot(settings: Settings, scrapers: list[BaseScraper]):
    """Run the Discord bot."""
    if not settings.discord_token:
        raise ValueError("Discord token not configured. Set DISCORD_TOKEN in .env file.")

    if not settings.discord_channel_id:
        raise ValueError(
            "Discord channel ID not configured. Set DISCORD_CHANNEL_ID in .env file."
        )

    bot = HousingBot(settings=settings, scrapers=scrapers)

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
