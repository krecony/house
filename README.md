# Dutch Housing Webscraper

A Python webscraper that monitors Dutch housing websites and sends Discord notifications when new listings appear.

## Supported Websites

- **Pararius** (pararius.com) - Rental apartments and houses
- **Kamernet** (kamernet.nl) - Rooms, studios, and apartments

## Features

- 🏠 Monitors multiple housing websites for new listings
- 🤖 Discord bot integration for real-time notifications
- 🏷️ Per-member alert filters with personal Discord mentions
- 📍 Rich embeds with location, price, area, and images
- ⚙️ Configurable search filters (city, price range, area)
- 🔄 Automatic scraping at configurable intervals
- 💾 Persistent seen-listings cache to prevent duplicate alerts after restart/crash
- 🧩 Modular design - easily add new website scrapers

## Setup

### 1. Create Discord Bot

1. Go to [Discord Developer Portal](https://discord.com/developers/applications)
2. Click "New Application" and give it a name
3. Go to "Bot" section and click "Add Bot"
4. Copy the bot token
5. Enable "Message Content Intent" under Privileged Gateway Intents
6. Go to "OAuth2" → "URL Generator"
   - Select scopes: `bot`
   - Select permissions: `Send Messages`, `Embed Links`, `Read Message History`
7. Copy the generated URL and open it to invite the bot to your server
8. Get your channel ID (Enable Developer Mode in Discord settings, right-click channel → Copy ID)

### 2. Configure Environment

```bash
# Copy the example environment file
cp .env.example .env

# Edit .env with your credentials
nano .env
```

Required settings:
- `DISCORD_TOKEN`: Your bot token from step 1
- `DISCORD_CHANNEL_ID`: The channel ID where notifications will be sent

Optional multi-channel settings:
- `DISCORD_SECONDARY_CHANNEL_ID`: Second channel for a separate scraper pipeline
- `SECONDARY_CITIES`: Comma-separated cities for the secondary channel (default: `den-haag,rotterdam`)
- `DISCORD_LOG_CHANNEL_ID`: Channel ID where runtime logs are forwarded

### 3. Install Dependencies

Using nix (recommended):
```bash
nix develop
```

Or using pip:
```bash
pip install -e .
```

### 4. Run

```bash
# Run the Discord bot
house-scraper

# Or test scraping without Discord
house-scraper --test

# With custom filters
house-scraper --city amsterdam --max-price 1500
```

## Usage

### Command Line Options

```
house-scraper [OPTIONS]

Options:
  --test              Run scrapers once and print results (no Discord)
  --init              Create .env.example template file
  --city TEXT         City to search (e.g., amsterdam, rotterdam)
  --min-price INT     Minimum price filter
  --max-price INT     Maximum price filter
  --min-area INT      Minimum area in m²
  --interval INT      Scrape interval in seconds
  --log-level LEVEL   Logging level (DEBUG, INFO, WARNING, ERROR)
```

### Discord Commands

Once the bot is running, use these commands in Discord:

| Command | Description |
|---------|-------------|
| `!house status` | Check bot status and active scrapers |
| `!house scrape` | Manually trigger a scrape |
| `!house start` | Start automatic scraping |
| `!house stop` | Stop automatic scraping |
| `!house filters` | Open your personal filter panel for the current channel |
| `!house help_house` | Show available commands |

### Personal Alert Filters

Each person in a Discord channel can keep their own alert preferences.

- Run `!house filters` in the channel you want to customize.
- Use the dropdowns to choose housing type, city, and furnishing preference.
- Use the shared location dropdown for built-in landmarks like `Rotterdam Blaak`, `TU Delft`, and `Rotterdam Business School`.
- Use `Search locations` to find one of the shared landmarks from a text field.
- Use `Add location` to create a new global landmark from either an address or pasted coordinates like `51.9176, 4.4867`.
- Use `Edit numeric filters` to set `max price`, `min area`, `min bedrooms`, `max price/room`, and `max price/bedroom`.
- Use `Set distance radius` to define how far a listing may be from the selected landmark.
- Radius matching is straight-line distance in kilometers, which is fast and free to run.
- For map picking, the lightweight workflow is to drop a pin in OpenStreetMap or Google Maps and paste the coordinates into `Add location`.
- When a new listing matches your saved filters, the bot tags only you and the other matching people.
- If you clear all filters, you stop getting tagged while the channel still receives the listing feed.

## Adding New Scrapers

The project uses a modular design that makes adding new websites easy:

1. Create a new file in `src/house_scraper/scrapers/` (e.g., `funda.py`)
2. Inherit from `BaseScraper`
3. Implement required methods

Example:

```python
from house_scraper.scrapers.base import BaseScraper
from house_scraper.models import HousingListing

class FundaScraper(BaseScraper):
    name = "funda"
    base_url = "https://www.funda.nl"

    def get_search_url(self, city: str = "", **kwargs) -> str:
        # Build your search URL
        return f"{self.base_url}/en/huur/{city or 'nederland'}/"

    def parse_listings(self, soup) -> list[HousingListing]:
        listings = []
        # Parse the HTML and extract listings
        for element in soup.select(".search-result"):
            listing = HousingListing(
                id=self.generate_id(element.get("data-id")),
                title=element.select_one("h2").text,
                url=element.select_one("a")["href"],
                source=self.name,
                location=element.select_one(".location").text,
                price=element.select_one(".price").text,
            )
            listings.append(listing)
        return listings
```

4. Register the scraper in `src/house_scraper/scrapers/__init__.py`
5. Add it to `get_scrapers()` in `main.py`

## Project Structure

```
src/house_scraper/
├── __init__.py           # Package init
├── main.py               # Entry point
├── config.py             # Configuration settings
├── models.py             # Data models
├── bot.py                # Discord bot
└── scrapers/
    ├── __init__.py       # Scraper exports
    ├── base.py           # Base scraper class
    ├── pararius.py       # Pararius scraper
    └── kamernet.py       # Kamernet scraper
```

## Configuration Options

| Environment Variable | Description | Default |
|---------------------|-------------|---------|
| `DISCORD_TOKEN` | Discord bot token | (required) |
| `DISCORD_CHANNEL_ID` | Channel for notifications | (required) |
| `DISCORD_SECONDARY_CHANNEL_ID` | Channel for secondary pipeline notifications | - |
| `SECONDARY_CITIES` | Cities for secondary pipeline (comma-separated) | den-haag,rotterdam |
| `DISCORD_LOG_CHANNEL_ID` | Channel for forwarded bot logs | - |
| `DISCORD_ALERT_USER_ID` | User ID to ping/DM on runtime errors | 378218220785762314 |
| `DISCORD_GUILD_ID` | Server ID (optional) | - |
| `SCRAPE_INTERVAL_SECONDS` | Time between scrapes | 300 |
| `REQUEST_TIMEOUT` | HTTP request timeout | 30.0 |
| `MAX_RETRIES` | Retry attempts | 3 |
| `DEFAULT_CITY` | Default city filter | - |
| `MIN_PRICE` | Minimum price | - |
| `MAX_PRICE` | Maximum price | - |
| `MIN_AREA` | Minimum area (m²) | - |
| `LOG_LEVEL` | Logging verbosity | INFO |
| `DATA_DIR` | Directory for persistent seen-listings cache | data |
| `SEEN_IDS_LIMIT` | Max seen IDs retained per scraper instance | 10000 |

Note: if `DATA_DIR` is relative (for example `data`), it is resolved under `XDG_STATE_HOME/house-scraper/` (or `~/.local/state/house-scraper/` when `XDG_STATE_HOME` is unset). Use an absolute path if you want exact placement.

## License

MIT
