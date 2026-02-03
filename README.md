# Oil Price Tracker

A Python application that scrapes heating oil prices from myfuelaccount.com, tracks historical prices, and sends daily email reports with price charts and buy recommendations.

## Features

- **Daily price scraping** from myfuelaccount.com (configurable for any fuel company using the platform)
- **Price history tracking** in SQLite database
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

Edit `.env` with your settings:

```bash
# Fuel account credentials (from myfuelaccount.com)
FUEL_USERNAME=your_email@example.com
FUEL_PASSWORD=your_password

# Fuel company slug (the part after myfuelaccount.com/)
FUEL_COMPANY=stricklandpropane

# Email configuration (for daily reports)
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
- 30-day statistics (min, max, average)
- Trend direction (rising/falling/stable)
- Number of consecutive declining days
- Embedded price chart with:
  - Price line with data points
  - Min/max/average reference lines
  - Current price highlighted
  - Buy recommendation banner (when applicable)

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
