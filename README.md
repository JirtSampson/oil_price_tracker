# Fuel Price Tracker

A Python application that scrapes fuel prices (heating oil, propane, etc.), tracks historical prices, and sends daily email reports with price charts and buy recommendations. It supports tracking multiple accounts at once — for example an oil account and a propane account with different providers.

## Features

- **Multi-account tracking** — track oil, propane, or any number of accounts, each with its own provider/base URL, login, and account slug
- **Daily price scraping** from myfuelaccount.com or any similarly-structured provider site
- **Price history tracking** in SQLite database, per account
- **30-day price charts** embedded in email reports
- **Buy recommendations** when price reversal is detected after a decline
- **Trend analysis** with min/max/avg statistics

## Installation

```bash
# Clone and enter directory
cd oil_price

# Create virtual environment
python3 -m venv venv
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Install browser for Playwright
playwright install chromium

# Copy example config and edit with your credentials
cp .env.example .env
```

## Configuration

Edit `.env` with your settings.

### Single account (backward compatible)

If you only track one account, nothing changes — set these as before and it's treated as the "oil" account:

```bash
# Fuel account credentials (from myfuelaccount.com)
FUEL_USERNAME=your_email@example.com
FUEL_PASSWORD=your_password

# Fuel company slug (the part after myfuelaccount.com/)
FUEL_COMPANY=stricklandpropane
```

### Multiple accounts (e.g. oil + propane)

To track more than one account — even from different providers — list their keys in `FUEL_ACCOUNTS` and configure each with a `<KEY>_*` prefix:

```bash
FUEL_ACCOUNTS=oil,propane

# oil falls back to the legacy FUEL_* variables above if OIL_* isn't set

# propane sourced from a different provider (different domain entirely)
PROPANE_BASE_URL=https://mypropaneprovider.com/some-account-slug
PROPANE_USERNAME=your_propane_email@example.com
PROPANE_PASSWORD=your_propane_password
PROPANE_LABEL=Propane
```

Each account key supports:

| Variable          | Purpose                                                                                   |
|-------------------|--------------------------------------------------------------------------------------------|
| `<KEY>_COMPANY`   | Account slug on myfuelaccount.com — builds the URL `https://myfuelaccount.com/<slug>`      |
| `<KEY>_BASE_URL`  | Full login URL — set this when the provider isn't on myfuelaccount.com                     |
| `<KEY>_USERNAME`  | Login username/email for this account                                                      |
| `<KEY>_PASSWORD`  | Login password for this account                                                            |
| `<KEY>_LABEL`     | Display name used in emails/reports (defaults to the key, title-cased)                     |
| `<KEY>_ACCOUNT_ID`| Optional; set if this login is tied to multiple accounts and the site prompts you to pick one after logging in |

Each account's prices are stored and reported separately (by account slug), and each gets its own email report.

### Email configuration (for daily reports)

```bash
SMTP_HOST=smtp.yourserver.com
SMTP_PORT=587
SMTP_USERNAME=your_smtp_user
SMTP_PASSWORD=your_smtp_password
EMAIL_FROM=oil-tracker@example.com
EMAIL_TO=you@example.com
SMTP_USE_TLS=true

# Buy recommendation settings
MIN_DECLINING_DAYS=3
```

## Usage

```bash
# Scrape current price
./run.sh

# Scrape and send email report
./run.sh --email

# Send email report without scraping (uses latest price)
./run.sh --email-only

# View price history
./run.sh --history
./run.sh --history --limit 60

# Show trend analysis
./run.sh --analyze

# Run with visible browser (for debugging)
./run.sh --visible
```

## Automated Daily Runs

### Using systemd (Linux)

The unit files are installed as user-level services (avoids SELinux issues with home directory scripts):

```bash
# Create user systemd directory if needed
mkdir -p ~/.config/systemd/user

# Copy service files
cp oil-price-tracker.service oil-price-tracker.timer ~/.config/systemd/user/

# Reload systemd and enable timer
systemctl --user daemon-reload
systemctl --user enable --now oil-price-tracker.timer

# Check status
systemctl --user status oil-price-tracker.timer
systemctl --user list-timers | grep oil
```

The timer runs daily at 8:00 AM with a random delay of up to 30 minutes.

To view logs:

```bash
journalctl --user -u oil-price-tracker.service
```

### Using cron

```bash
# Edit crontab
crontab -e

# Add line to run daily at 8am
0 8 * * * /path/to/oil_price/run.sh --email >> /path/to/oil_price/cron.log 2>&1
```

## Buy Recommendation Logic

The tracker monitors price trends and recommends buying when:

1. Price has been **declining for 3+ consecutive days** (configurable via `MIN_DECLINING_DAYS`)
2. Today's price **increased** compared to yesterday

This pattern suggests a potential price bottom has been reached. When triggered:
- Email subject includes "BUY RECOMMENDED"
- Chart displays a buy recommendation banner
- Analysis explains the reasoning

## Email Report Contents

- Current price with daily change indicator
- 30-day statistics (min, max, average) and buy-signal analysis
- Trend direction (rising/falling/stable)
- Number of consecutive declining days
- Embedded price chart with:
  - Price line with data points
  - Min/max/average reference lines (over whatever window is charted)
  - Current price highlighted
  - Buy recommendation banner (when applicable)

### Chart history

The chart shows as much history as is available, up to `CHART_MAX_HISTORY_DAYS`
(default 1095 days / ~3 years). Its x-axis grows gradually — in roughly
1-month steps — as more data accumulates, rather than jumping straight to a
multi-year window that's mostly empty for a new account. Every price scraped
is stored indefinitely regardless of this setting; it only limits how much
of that history the chart displays.

## Project Structure

```
oil_price/
├── oil_price_tracker.py    # Main application
├── run.sh                  # Runner script (loads .env)
├── requirements.txt        # Python dependencies
├── .env                    # Your configuration (not in git)
├── .env.example            # Configuration template
├── oil-price-tracker.service  # systemd service
├── oil-price-tracker.timer    # systemd timer
└── oil_prices.db           # SQLite database (created on first run)
```

## Monitoring Other Fuel Companies

To track a different company using myfuelaccount.com, just change `FUEL_COMPANY` in `.env`:

```bash
FUEL_COMPANY=differentcompany
```

The URL will become `https://myfuelaccount.com/differentcompany`.
