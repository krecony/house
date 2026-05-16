"""Discord bot service for housing notifications."""

import asyncio
import logging
import os
import sys
import time
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import discord
from discord.ext import commands, tasks

from house_scraper.config import Settings
from house_scraper.models import HousingListing
from house_scraper.persistence import SeenListingsCache
from house_scraper.scrapers.base import BaseScraper

logger = logging.getLogger(__name__)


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
        cache_data_dir = resolve_data_dir_path(self.settings.data_dir)
        self.seen_cache = SeenListingsCache(
            cache_data_dir / "seen_listings.json",
            max_ids_per_scraper=self.settings.seen_ids_limit,
        )
        self._seen_cache_loaded = False

        # Register commands
        self._register_commands()

    def _register_commands(self):
        """Register bot commands."""

        @self.command(name="status")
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
        logger.info(f"Logged in as {self.user} (ID: {self.user.id})")

        if not self._seen_cache_loaded:
            self._load_seen_cache()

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

    async def _run_scrape(self):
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

                run_cities = pipeline.cities or [""]
                for city in run_cities:
                    normalized_city = normalize_city_query(city) if city else ""
                    search_params = self._build_search_params(city_override=normalized_city)

                    for scraper in pipeline.scrapers:
                        try:
                            logger.info(
                                "Running scraper instance=%s pipeline=%s city=%s",
                                scraper.instance_name,
                                pipeline.name,
                                normalized_city or "(default)",
                            )
                            listings = await scraper.scrape(**search_params)

                            if listings:
                                self._persist_scraper_seen_ids(scraper)

                            for listing in listings:
                                await self._send_notification(
                                    listing,
                                    channel=channel,
                                    pipeline_name=pipeline.name,
                                    city=normalized_city,
                                )
                                await asyncio.sleep(1)

                        except Exception as e:
                            logger.error(
                                "Error scraping instance=%s pipeline=%s city=%s: %s",
                                scraper.instance_name,
                                pipeline.name,
                                normalized_city or "(default)",
                                e,
                            )
                            await self._notify_operator_error(
                                title="Scraper instance error",
                                details=(
                                    f"instance={scraper.instance_name} "
                                    f"pipeline={pipeline.name} "
                                    f"city={normalized_city or '(default)'}"
                                ),
                                exception=e,
                                alert_key=(
                                    f"scraper-error:{scraper.instance_name}:"
                                    f"{pipeline.name}:{normalized_city or '(default)'}"
                                ),
                                cooldown_seconds=600,
                            )

        finally:
            self._is_scraping = False

    def _scraper_cache_key(self, scraper: BaseScraper) -> str:
        """Build cache key for scraper runtime state."""
        return f"{scraper.name}:{scraper.instance_name}"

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

    def _persist_scraper_seen_ids(self, scraper: BaseScraper):
        """Persist seen IDs for one scraper instance."""
        cache_key = self._scraper_cache_key(scraper)
        self.seen_cache.set_seen_ids(cache_key, scraper.get_seen_ids())
        try:
            self.seen_cache.save()
        except OSError as e:
            logger.warning("Failed to persist seen listings cache: %s", e)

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
            embed = self._create_embed(listing)
            await channel.send(embed=embed)
            logger.info(
                "Sent notification pipeline=%s city=%s channel=%s listing=%s",
                pipeline_name,
                city or "(default)",
                channel.id,
                listing.title[:50],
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

    def _create_embed(self, listing: HousingListing) -> discord.Embed:
        """Create a Discord embed from a listing."""
        # Determine color based on source
        colors = {
            "pararius": discord.Color.from_rgb(0, 166, 81),  # Green
            "kamernet": discord.Color.from_rgb(255, 107, 0),  # Orange
        }
        color = colors.get(listing.source.lower(), discord.Color.blurple())
        title_with_city = listing.title_with_city()

        embed = discord.Embed(
            title=f"🏠 {title_with_city[:253]}",  # Leave room for emoji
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

        # Rental period is crucial - show prominently
        if listing.rental_period:
            embed.add_field(name="📆 Rental Period", value=listing.rental_period, inline=True)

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
