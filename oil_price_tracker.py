#!/usr/bin/env python3
"""
Oil Price Tracker - Scrapes fuel prices from myfuelaccount.com
"""

import os
import re
import sqlite3
import logging
import smtplib
import ssl
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.image import MIMEImage
from io import BytesIO
from pathlib import Path
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout

import matplotlib
matplotlib.use('Agg')  # Non-interactive backend
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Default platform domain used when an account doesn't specify its own base URL.
DEFAULT_PROVIDER_DOMAIN = 'https://myfuelaccount.com'

DB_PATH = os.environ.get('FUEL_DB_PATH', Path(__file__).parent / 'oil_prices.db')


@dataclass
class FuelAccount:
    key: str            # short id, e.g. "oil" or "propane"; used as the env var prefix
    label: str           # display name, e.g. "Oil" or "Propane"
    company_slug: str    # account identifier stored in the database
    base_url: str        # login URL for this account's provider
    username: str
    password: str
    account_id: str = ''  # optional: disambiguates logins tied to multiple accounts


def load_fuel_accounts() -> list[FuelAccount]:
    """Load the fuel accounts to track from environment variables.

    A single legacy account (FUEL_COMPANY / FUEL_USERNAME / FUEL_PASSWORD, on
    myfuelaccount.com) is supported for backward compatibility and is used
    whenever FUEL_ACCOUNTS is unset.

    To track multiple accounts (e.g. oil and propane, possibly from different
    providers), set FUEL_ACCOUNTS to a comma-separated list of short keys and
    configure each one with:
        <KEY>_COMPANY    - account slug (used to build the default base URL)
        <KEY>_BASE_URL   - full login URL (overrides the default; required if
                           the provider isn't on myfuelaccount.com)
        <KEY>_USERNAME
        <KEY>_PASSWORD
        <KEY>_LABEL      - optional display name (defaults to the key, titled)
        <KEY>_ACCOUNT_ID - optional account number; required only if this
                           login is tied to more than one account and the
                           site prompts you to pick one after logging in
    """
    keys_raw = os.environ.get('FUEL_ACCOUNTS', '').strip()
    keys = [k.strip() for k in keys_raw.split(',') if k.strip()] or ['oil']

    accounts = []
    for key in keys:
        prefix = key.upper()
        is_legacy_default = key == 'oil'

        company_slug = os.environ.get(f'{prefix}_COMPANY', '')
        if not company_slug and is_legacy_default:
            company_slug = os.environ.get('FUEL_COMPANY', 'packardfuels')

        base_url = os.environ.get(f'{prefix}_BASE_URL', '')
        if not base_url and company_slug:
            base_url = f'{DEFAULT_PROVIDER_DOMAIN}/{company_slug}'

        username = os.environ.get(f'{prefix}_USERNAME', '')
        if not username and is_legacy_default:
            username = os.environ.get('FUEL_USERNAME', '')

        password = os.environ.get(f'{prefix}_PASSWORD', '')
        if not password and is_legacy_default:
            password = os.environ.get('FUEL_PASSWORD', '')

        label = os.environ.get(f'{prefix}_LABEL', key.title())
        account_id = os.environ.get(f'{prefix}_ACCOUNT_ID', '')

        accounts.append(FuelAccount(
            key=key,
            label=label,
            company_slug=company_slug or key,
            base_url=base_url,
            username=username,
            password=password,
            account_id=account_id,
        ))
    return accounts


FUEL_ACCOUNTS = load_fuel_accounts()

# Email configuration
SMTP_HOST = os.environ.get('SMTP_HOST', '')
SMTP_PORT = int(os.environ.get('SMTP_PORT', '587'))
SMTP_USERNAME = os.environ.get('SMTP_USERNAME', '')
SMTP_PASSWORD = os.environ.get('SMTP_PASSWORD', '')
EMAIL_FROM = os.environ.get('EMAIL_FROM', SMTP_USERNAME)
EMAIL_TO = os.environ.get('EMAIL_TO', '')
SMTP_USE_TLS = os.environ.get('SMTP_USE_TLS', 'true').lower() == 'true'

# Buy recommendation settings
MIN_DECLINING_DAYS = int(os.environ.get('MIN_DECLINING_DAYS', '3'))

# Chart settings
# How far back the chart is allowed to grow, in days, when enough history
# exists (default: ~3 years). The chart's actual x-axis span grows toward
# this cap gradually (in ~1-month steps) as history accumulates, rather than
# always showing the full window.
CHART_MAX_HISTORY_DAYS = int(os.environ.get('CHART_MAX_HISTORY_DAYS', str(365 * 3)))


def init_database(db_path: str | Path) -> None:
    """Initialize SQLite database with prices table."""
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS prices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            fuel_company TEXT NOT NULL,
            price_per_gallon REAL NOT NULL,
            raw_price_text TEXT
        )
    ''')
    conn.commit()
    conn.close()
    logger.info(f"Database initialized at {db_path}")


def save_price(db_path: str | Path, fuel_company: str, price: float, raw_text: str) -> None:
    """Save a price record to the database."""
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute(
        'INSERT INTO prices (timestamp, fuel_company, price_per_gallon, raw_price_text) VALUES (?, ?, ?, ?)',
        (datetime.now().isoformat(), fuel_company, price, raw_text)
    )
    conn.commit()
    conn.close()
    logger.info(f"Saved price: ${price:.4f}/gallon for {fuel_company}")


def get_price_history(db_path: str | Path, fuel_company: str = None, limit: int = 30) -> list:
    """Retrieve price history from the database."""
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()

    if fuel_company:
        cursor.execute(
            'SELECT timestamp, fuel_company, price_per_gallon FROM prices WHERE fuel_company = ? ORDER BY timestamp DESC LIMIT ?',
            (fuel_company, limit)
        )
    else:
        cursor.execute(
            'SELECT timestamp, fuel_company, price_per_gallon FROM prices ORDER BY timestamp DESC LIMIT ?',
            (limit,)
        )

    results = cursor.fetchall()
    conn.close()
    return results


def get_daily_prices(db_path: str | Path, fuel_company: str, days: int = 30) -> list:
    """Get one price per day (latest reading each day) for the specified period."""
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()

    # Get the latest price for each day
    cursor.execute('''
        SELECT date(timestamp) as day, MAX(timestamp), price_per_gallon
        FROM prices
        WHERE fuel_company = ?
        AND timestamp >= datetime('now', ?)
        GROUP BY day
        ORDER BY day ASC
    ''', (fuel_company, f'-{days} days'))

    results = cursor.fetchall()
    conn.close()
    return [(row[0], row[2]) for row in results]  # (date_str, price)


def analyze_trend(daily_prices: list) -> dict:
    """
    Analyze price trend to determine if a buy is recommended.

    Buy recommended when:
    - Price has been declining for MIN_DECLINING_DAYS or more
    - Today's price went UP (indicating the bottom may have been reached)

    Returns dict with trend analysis.
    """
    if len(daily_prices) < 2:
        today_price = daily_prices[0][1] if daily_prices else 0
        return {
            'buy_recommended': False,
            'reason': 'Insufficient data for trend analysis',
            'declining_days': 0,
            'trend': 'unknown',
            'today_price': today_price,
            'yesterday_price': today_price,
            'price_change': 0,
            'min_price': today_price,
            'max_price': today_price,
            'avg_price': today_price,
            'at_period_low': True
        }

    prices = [p[1] for p in daily_prices]

    # Count consecutive declining days before the most recent price
    declining_days = 0
    for i in range(len(prices) - 2, 0, -1):
        if prices[i] < prices[i - 1]:
            declining_days += 1
        else:
            break

    # Check if today's price went up after the decline
    today_price = prices[-1]
    yesterday_price = prices[-2] if len(prices) >= 2 else today_price
    price_increased_today = today_price > yesterday_price

    # Determine overall trend (last 7 days or available data)
    recent_prices = prices[-7:] if len(prices) >= 7 else prices
    if len(recent_prices) >= 2:
        if recent_prices[-1] > recent_prices[0]:
            trend = 'rising'
        elif recent_prices[-1] < recent_prices[0]:
            trend = 'falling'
        else:
            trend = 'stable'
    else:
        trend = 'unknown'

    # Buy recommended if we had a decline and now price is going up
    buy_recommended = declining_days >= MIN_DECLINING_DAYS and price_increased_today

    if buy_recommended:
        reason = f"Price increased today after {declining_days} days of decline - possible bottom reached"
    elif declining_days >= MIN_DECLINING_DAYS:
        reason = f"Price declining for {declining_days} days - wait for uptick"
    elif price_increased_today and declining_days > 0:
        reason = f"Price increased but only {declining_days} declining day(s) prior"
    else:
        reason = "No clear buy signal"

    # Calculate stats
    min_price = min(prices)
    max_price = max(prices)
    avg_price = sum(prices) / len(prices)

    return {
        'buy_recommended': buy_recommended,
        'reason': reason,
        'declining_days': declining_days,
        'trend': trend,
        'today_price': today_price,
        'yesterday_price': yesterday_price,
        'price_change': today_price - yesterday_price,
        'min_price': min_price,
        'max_price': max_price,
        'avg_price': avg_price,
        'at_period_low': today_price == min_price or yesterday_price == min_price
    }


def _chart_axis_span_days(data_span_days: int) -> int:
    """Round a data span up to the nearest 30 days, capped at CHART_MAX_HISTORY_DAYS,
    so a chart's x-axis grows roughly a month at a time instead of always showing a
    fixed multi-year window with mostly empty space."""
    return min(CHART_MAX_HISTORY_DAYS, 30 * max(1, -(-data_span_days // 30)))


def _format_date_axis(ax, axis_span_days: int) -> None:
    """Pick date-tick formatting/spacing based on how wide a window is shown."""
    if axis_span_days > 400:
        ax.xaxis.set_major_formatter(mdates.DateFormatter('%b %Y'))
        ax.xaxis.set_major_locator(mdates.MonthLocator(interval=max(1, axis_span_days // 365 * 3)))
    elif axis_span_days > 90:
        ax.xaxis.set_major_formatter(mdates.DateFormatter('%b %d'))
        ax.xaxis.set_major_locator(mdates.WeekdayLocator(interval=max(1, axis_span_days // 70)))
    else:
        ax.xaxis.set_major_formatter(mdates.DateFormatter('%m/%d'))
        ax.xaxis.set_major_locator(mdates.DayLocator(interval=max(1, axis_span_days // 10)))


def generate_chart(daily_prices: list, label: str, analysis: dict) -> bytes:
    """Generate a price history chart and return as PNG bytes.

    `daily_prices` may span up to CHART_MAX_HISTORY_DAYS (default ~3 years).
    The displayed x-axis window scales to however much history actually
    exists, growing in ~1-month steps rather than jumping straight to the
    full multi-year span when only a little data is available. Reference
    lines/stats reflect whatever window ends up displayed, not `analysis`
    (which covers its own, shorter trend-detection window) - only the buy
    recommendation flag is taken from `analysis`.
    """
    if not daily_prices:
        return None

    dates = [datetime.strptime(d[0], '%Y-%m-%d') for d in daily_prices]
    prices = [d[1] for d in daily_prices]

    # Scale the x-axis to the data we actually have.
    data_span_days = (dates[-1] - dates[0]).days
    axis_span_days = _chart_axis_span_days(data_span_days)
    axis_start = dates[-1] - timedelta(days=axis_span_days)

    # Stats for the displayed window
    window_prices = [p for d, p in zip(dates, prices) if d >= axis_start]
    win_min = min(window_prices)
    win_max = max(window_prices)
    win_avg = sum(window_prices) / len(window_prices)

    fig, ax = plt.subplots(figsize=(10, 5))

    # Plot the price line
    ax.plot(dates, prices, 'b-', linewidth=2, marker='o', markersize=4)

    # Add horizontal lines for min/max/avg (over the displayed window)
    ax.axhline(y=win_min, color='g', linestyle='--', alpha=0.7, label=f"Min: ${win_min:.3f}")
    ax.axhline(y=win_max, color='r', linestyle='--', alpha=0.7, label=f"Max: ${win_max:.3f}")
    ax.axhline(y=win_avg, color='orange', linestyle=':', alpha=0.7, label=f"Avg: ${win_avg:.3f}")

    # Highlight today's price
    ax.scatter([dates[-1]], [prices[-1]], color='red', s=100, zorder=5)
    ax.annotate(f"${prices[-1]:.3f}", (dates[-1], prices[-1]),
                textcoords="offset points", xytext=(10, 10), fontsize=10, fontweight='bold')

    ax.set_xlim(axis_start, dates[-1])

    # Formatting
    ax.set_xlabel('Date')
    ax.set_ylabel('Price per Gallon ($)')
    ax.set_title(f'{label} Price - Last {axis_span_days} Days')
    _format_date_axis(ax, axis_span_days)
    plt.xticks(rotation=45)
    ax.legend(loc='upper right')
    ax.grid(True, alpha=0.3)

    # Add buy recommendation banner if applicable
    if analysis['buy_recommended']:
        ax.text(0.5, 0.98, '★ BUY RECOMMENDED ★', transform=ax.transAxes,
                fontsize=14, fontweight='bold', color='green',
                ha='center', va='top', bbox=dict(boxstyle='round', facecolor='lightyellow', alpha=0.8))

    plt.tight_layout()

    # Save to bytes
    buf = BytesIO()
    plt.savefig(buf, format='png', dpi=100)
    buf.seek(0)
    plt.close(fig)

    return buf.getvalue()


def generate_combined_chart(reports: list[dict]) -> bytes:
    """Generate one chart plotting every account's price history together.

    `reports` is a list of dicts with 'label', 'chart_prices' (daily prices,
    possibly spanning up to CHART_MAX_HISTORY_DAYS), and 'analysis' (used
    only for the buy-recommendation flag). Each account gets its own
    colored line and current-price label; min/max/avg reference lines are
    dropped here (unlike the single-account chart) to keep it readable with
    several accounts on it. The x-axis scales to whichever account has the
    most history, using the same "grow ~30 days at a time" rule.
    """
    series = [r for r in reports if r['chart_prices']]
    if not series:
        return None

    fig, ax = plt.subplots(figsize=(10, 5))

    earliest_dates = []
    latest_dates = []
    for r in series:
        dates = [datetime.strptime(d[0], '%Y-%m-%d') for d in r['chart_prices']]
        prices = [d[1] for d in r['chart_prices']]

        line, = ax.plot(dates, prices, linewidth=2, marker='o', markersize=3, label=r['label'])
        color = line.get_color()
        ax.scatter([dates[-1]], [prices[-1]], color=color, s=80, zorder=5, edgecolor='black', linewidth=0.5)
        ax.annotate(f"${prices[-1]:.3f}", (dates[-1], prices[-1]),
                    textcoords="offset points", xytext=(8, 6), fontsize=9, fontweight='bold', color=color)

        earliest_dates.append(dates[0])
        latest_dates.append(dates[-1])

    latest_date = max(latest_dates)
    data_span_days = (latest_date - min(earliest_dates)).days
    axis_span_days = _chart_axis_span_days(data_span_days)
    ax.set_xlim(latest_date - timedelta(days=axis_span_days), latest_date)

    ax.set_xlabel('Date')
    ax.set_ylabel('Price per Gallon ($)')
    ax.set_title(f'Fuel Prices - Last {axis_span_days} Days')
    _format_date_axis(ax, axis_span_days)
    plt.xticks(rotation=45)
    ax.legend(loc='upper right')
    ax.grid(True, alpha=0.3)

    # Add a buy recommendation banner naming whichever account(s) triggered it
    buy_labels = [r['label'] for r in series if r['analysis']['buy_recommended']]
    if buy_labels:
        ax.text(0.5, 0.98, f"★ BUY RECOMMENDED: {', '.join(buy_labels)} ★", transform=ax.transAxes,
                fontsize=13, fontweight='bold', color='green',
                ha='center', va='top', bbox=dict(boxstyle='round', facecolor='lightyellow', alpha=0.8))

    plt.tight_layout()

    buf = BytesIO()
    plt.savefig(buf, format='png', dpi=100)
    buf.seek(0)
    plt.close(fig)

    return buf.getvalue()


def send_email(subject: str, html_body: str, chart_png: bytes = None) -> bool:
    """Send an email with optional embedded chart."""
    if not all([SMTP_HOST, SMTP_USERNAME, SMTP_PASSWORD, EMAIL_TO]):
        logger.warning("Email not configured - skipping email send")
        return False

    try:
        msg = MIMEMultipart('related')
        msg['Subject'] = subject
        msg['From'] = EMAIL_FROM
        msg['To'] = EMAIL_TO

        # Create HTML part
        html_part = MIMEMultipart('alternative')
        html_content = MIMEText(html_body, 'html')
        html_part.attach(html_content)
        msg.attach(html_part)

        # Attach chart image if provided
        if chart_png:
            img = MIMEImage(chart_png)
            img.add_header('Content-ID', '<price_chart>')
            img.add_header('Content-Disposition', 'inline', filename='price_chart.png')
            msg.attach(img)

        # Send email
        if SMTP_USE_TLS:
            context = ssl.create_default_context()
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
                server.starttls(context=context)
                server.login(SMTP_USERNAME, SMTP_PASSWORD)
                server.sendmail(EMAIL_FROM, EMAIL_TO.split(','), msg.as_string())
        else:
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
                server.login(SMTP_USERNAME, SMTP_PASSWORD)
                server.sendmail(EMAIL_FROM, EMAIL_TO.split(','), msg.as_string())

        logger.info(f"Email sent successfully to {EMAIL_TO}")
        return True

    except Exception as e:
        logger.error(f"Failed to send email: {e}")
        return False


def _format_price_change(change: float) -> str:
    if change > 0:
        return f" (↑${change:.3f})"
    elif change < 0:
        return f" (↓${abs(change):.3f})"
    return ""


def send_daily_report(accounts_and_prices: list[tuple[FuelAccount, float]]) -> bool:
    """Generate and send one email covering one or more accounts.

    Each account gets its own section (current price, trend, 30-day stats),
    and all accounts share a single embedded chart: with one account it's
    the usual chart with min/max/avg reference lines; with more than one,
    it's the combined multi-line chart instead so oil/propane/etc. show up
    together rather than as separate emails.
    """
    reports = []
    for account, current_price in accounts_and_prices:
        # Trend/buy-signal analysis and the "30-Day Statistics" block use a
        # fixed recent window...
        daily_prices = get_daily_prices(DB_PATH, account.company_slug, days=30)
        analysis = analyze_trend(daily_prices)

        # ...while the chart is given as much history as is available (up
        # to CHART_MAX_HISTORY_DAYS) and scales its own x-axis accordingly.
        chart_prices = get_daily_prices(DB_PATH, account.company_slug, days=CHART_MAX_HISTORY_DAYS)

        reports.append({
            'account': account,
            'label': account.label,
            'current_price': current_price,
            'analysis': analysis,
            'chart_prices': chart_prices,
        })

    if not reports:
        return False

    if len(reports) == 1:
        chart_png = generate_chart(reports[0]['chart_prices'], reports[0]['label'], reports[0]['analysis'])
    else:
        chart_png = generate_combined_chart(reports)

    # Build email subject
    if len(reports) == 1:
        r = reports[0]
        change_str = _format_price_change(r['analysis'].get('price_change') or 0)
        subject = f"{r['label']} Price: ${r['current_price']:.3f}/gal{change_str}"
    else:
        bits = [
            f"{r['label']} ${r['current_price']:.3f}{_format_price_change(r['analysis'].get('price_change') or 0)}"
            for r in reports
        ]
        subject = "Fuel Prices: " + " | ".join(bits)

    if any(r['analysis']['buy_recommended'] for r in reports):
        subject = f"🔔 BUY RECOMMENDED - {subject}"

    # Build one report section per account
    account_sections = []
    for r in reports:
        analysis = r['analysis']
        account_sections.append(f"""
        <div style="background: #f5f5f5; padding: 15px; border-radius: 8px; margin-bottom: 20px;">
            <h3 style="margin: 0 0 10px 0;">{r['label']}: <span style="color: #0066cc;">${r['current_price']:.4f}/gallon</span></h3>
            {"<p style='color: green; font-weight: bold; font-size: 18px;'>★ BUY RECOMMENDED ★</p>" if analysis['buy_recommended'] else ""}
            <p><strong>Trend:</strong> {analysis['trend'].title()}</p>
            <p><strong>Analysis:</strong> {analysis['reason']}</p>
            <table style="width: 100%; border-collapse: collapse; margin-top: 10px;">
                <tr style="background: #eee;">
                    <td style="padding: 8px; border: 1px solid #ddd;">30-Day Min</td>
                    <td style="padding: 8px; border: 1px solid #ddd;"><strong>${analysis['min_price']:.4f}</strong></td>
                </tr>
                <tr>
                    <td style="padding: 8px; border: 1px solid #ddd;">30-Day Max</td>
                    <td style="padding: 8px; border: 1px solid #ddd;"><strong>${analysis['max_price']:.4f}</strong></td>
                </tr>
                <tr style="background: #eee;">
                    <td style="padding: 8px; border: 1px solid #ddd;">30-Day Avg</td>
                    <td style="padding: 8px; border: 1px solid #ddd;"><strong>${analysis['avg_price']:.4f}</strong></td>
                </tr>
                <tr>
                    <td style="padding: 8px; border: 1px solid #ddd;">Days of Decline</td>
                    <td style="padding: 8px; border: 1px solid #ddd;"><strong>{analysis['declining_days']}</strong></td>
                </tr>
            </table>
        </div>
        """)

    title = "Daily Fuel Price Report" if len(reports) > 1 else f"Daily {reports[0]['label']} Price Report"

    html_body = f"""
    <html>
    <body style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto;">
        <h2 style="color: #333;">{title}</h2>

        {''.join(account_sections)}

        {"<img src='cid:price_chart' style='width: 100%; max-width: 600px;' alt='price chart'>" if chart_png else "<p><em>Chart not available</em></p>"}

        <p style="color: #666; font-size: 12px; margin-top: 20px;">
            Generated by Fuel Price Tracker on {datetime.now().strftime('%Y-%m-%d %H:%M')}
        </p>
    </body>
    </html>
    """

    return send_email(subject, html_body, chart_png)


def scrape_price(account: FuelAccount, headless: bool = True) -> float | None:
    """
    Log into an account's fuel provider and scrape the current price per gallon.

    Returns the price per gallon as a float, or None if scraping fails.
    """
    if not account.base_url:
        logger.error(f"[{account.key}] No base URL configured (set {account.key.upper()}_BASE_URL or {account.key.upper()}_COMPANY)")
        return None
    if not account.username or not account.password:
        logger.error(f"[{account.key}] {account.key.upper()}_USERNAME and {account.key.upper()}_PASSWORD (or the legacy FUEL_USERNAME/FUEL_PASSWORD for the oil account) must be set")
        return None

    logger.info(f"Starting price scrape for {account.label} ({account.company_slug})")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        context = browser.new_context()
        page = context.new_page()

        try:
            # Navigate to login page
            logger.info(f"Navigating to {account.base_url}")
            page.goto(account.base_url, wait_until='networkidle')

            # Fill in login credentials
            logger.info("Entering credentials")
            page.fill('input[name="Email"], input[type="email"], #Email', account.username)
            page.fill('input[name="Password"], input[type="password"], #Password', account.password)

            # Submit login form - look specifically for the login button
            logger.info("Submitting login form")
            login_button = page.locator('button:has-text("Log in"), button:has-text("Login"), button:has-text("Sign in"), input[value="Log in"], form button[type="submit"]').first
            login_button.click()

            # Wait for navigation after login
            page.wait_for_load_state('networkidle')
            logger.info(f"Logged in, current URL: {page.url}")

            # Some providers link one login to multiple accounts and prompt
            # for a selection before showing anything else.
            if 'selectaccount' in page.url.lower() or page.get_by_text(
                    re.compile('associated with more than one account', re.IGNORECASE)).count() > 0:
                if not account.account_id:
                    logger.error(
                        f"[{account.key}] This login is tied to multiple accounts - "
                        f"set {account.key.upper()}_ACCOUNT_ID to the one to track"
                    )
                    screenshot_path = Path(__file__).parent / f'error_screenshot_{account.key}.png'
                    page.screenshot(path=str(screenshot_path))
                    logger.info(f"Saved screenshot of account selection page to {screenshot_path}")
                    return None

                logger.info(f"Multiple accounts found, selecting account {account.account_id}")
                page.click(f'tr:has-text("{account.account_id}"), a:has-text("{account.account_id}")')
                page.wait_for_load_state('networkidle')
                logger.info(f"Selected account, current URL: {page.url}")

            # Click on "Order Fuel" link/button
            logger.info("Looking for Order Fuel button")
            order_fuel_selector = 'a:has-text("Order Fuel"), button:has-text("Order Fuel"), [href*="Order"], .order-fuel'
            page.wait_for_selector(order_fuel_selector, timeout=10000)
            page.click(order_fuel_selector)

            # Wait for the order page to load
            page.wait_for_load_state('networkidle')
            logger.info(f"On order page, current URL: {page.url}")

            # Find the price per gallon in the table
            # Look for text containing "Price per Gallon" or similar
            logger.info("Searching for price per gallon")

            # Try multiple strategies to find the price
            price_text = None

            # Strategy 1: Look for a table cell after "Price per Gallon" label
            price_row = page.locator('tr:has-text("Price per Gallon"), tr:has-text("Price Per Gallon")')
            if price_row.count() > 0:
                # Get the price from the row (usually in a td element)
                cells = price_row.first.locator('td')
                for i in range(cells.count()):
                    cell_text = cells.nth(i).inner_text()
                    if '$' in cell_text:
                        price_text = cell_text
                        break

            # Strategy 2: Look for any element with price pattern near "Price per Gallon"
            if not price_text:
                page_content = page.content()
                import re
                # Find price patterns like $3.45 or $3.459
                price_pattern = r'\$(\d+\.\d{2,4})'
                matches = re.findall(price_pattern, page_content)
                if matches:
                    # Take the first price found (usually the per-gallon price)
                    price_text = f"${matches[0]}"

            if price_text:
                # Extract numeric value from price text
                import re
                match = re.search(r'(\d+\.\d+)', price_text)
                if match:
                    price = float(match.group(1))
                    logger.info(f"Found price: ${price:.4f}/gallon")

                    # Save to database
                    save_price(DB_PATH, account.company_slug, price, price_text)

                    return price

            logger.warning("Could not find price on page")
            # Save screenshot for debugging
            screenshot_path = Path(__file__).parent / f'debug_screenshot_{account.key}.png'
            page.screenshot(path=str(screenshot_path))
            logger.info(f"Saved debug screenshot to {screenshot_path}")

            return None

        except PlaywrightTimeout as e:
            logger.error(f"Timeout during scraping: {e}")
            screenshot_path = Path(__file__).parent / f'error_screenshot_{account.key}.png'
            page.screenshot(path=str(screenshot_path))
            return None
        except Exception as e:
            logger.error(f"Error during scraping: {e}")
            return None
        finally:
            browser.close()


def main():
    """Main entry point."""
    import argparse

    account_keys = [a.key for a in FUEL_ACCOUNTS]

    parser = argparse.ArgumentParser(description='Fuel Price Tracker')
    parser.add_argument('--account', choices=account_keys,
                         help=f'Only operate on this account (default: all configured accounts: {", ".join(account_keys)})')
    parser.add_argument('--visible', action='store_true', help='Run browser in visible mode (for debugging)')
    parser.add_argument('--history', action='store_true', help='Show price history')
    parser.add_argument('--limit', type=int, default=30, help='Number of history records to show')
    parser.add_argument('--email', action='store_true', help='Send daily email report after scraping')
    parser.add_argument('--email-only', action='store_true', help='Send email report without scraping (uses latest price)')
    parser.add_argument('--analyze', action='store_true', help='Show trend analysis')
    args = parser.parse_args()

    accounts = [a for a in FUEL_ACCOUNTS if not args.account or a.key == args.account]
    multiple = len(accounts) > 1

    # Initialize database
    init_database(DB_PATH)

    if args.history:
        for account in accounts:
            history = get_price_history(DB_PATH, account.company_slug, args.limit)
            if multiple:
                print(f"\n=== {account.label} ===")
            if history:
                print(f"\nPrice History for {account.label} ({account.company_slug}):")
                print("-" * 50)
                for timestamp, company, price in history:
                    dt = datetime.fromisoformat(timestamp)
                    print(f"{dt.strftime('%Y-%m-%d %H:%M')} | ${price:.4f}/gal")
            else:
                print("No price history found.")
        return

    if args.analyze:
        for account in accounts:
            daily_prices = get_daily_prices(DB_PATH, account.company_slug, days=30)
            if multiple:
                print(f"\n=== {account.label} ===")
            if daily_prices:
                analysis = analyze_trend(daily_prices)
                print(f"\nTrend Analysis for {account.label} ({account.company_slug}):")
                print("-" * 50)
                print(f"Current Price:    ${analysis['today_price']:.4f}/gal")
                print(f"Yesterday:        ${analysis['yesterday_price']:.4f}/gal")
                print(f"Change:           ${analysis['price_change']:+.4f}")
                print(f"Trend:            {analysis['trend'].title()}")
                print(f"Declining Days:   {analysis['declining_days']}")
                print(f"30-Day Min:       ${analysis['min_price']:.4f}")
                print(f"30-Day Max:       ${analysis['max_price']:.4f}")
                print(f"30-Day Avg:       ${analysis['avg_price']:.4f}")
                print("-" * 50)
                if analysis['buy_recommended']:
                    print("★ BUY RECOMMENDED ★")
                print(f"Analysis: {analysis['reason']}")
            else:
                print("No price history found for analysis.")
        return

    if args.email_only:
        any_failed = False
        entries = []
        for account in accounts:
            history = get_price_history(DB_PATH, account.company_slug, limit=1)
            if history:
                entries.append((account, history[0][2]))
            else:
                print(f"[{account.label}] No price data available to send.")
                any_failed = True

        if entries:
            if send_daily_report(entries):
                print("Email report sent successfully.")
            else:
                print("Failed to send email report.")
                any_failed = True

        if any_failed:
            exit(1)
        return

    # Scrape current price for each selected account
    any_failed = False
    scraped = []
    for account in accounts:
        price = scrape_price(account, headless=not args.visible)
        if price:
            print(f"[{account.label}] Current price: ${price:.4f}/gallon")
            scraped.append((account, price))
        else:
            print(f"[{account.label}] Failed to retrieve price. Check logs for details.")
            any_failed = True

    # Send one combined email covering everything that was scraped successfully
    if args.email and scraped:
        if send_daily_report(scraped):
            print("Email report sent successfully.")
        else:
            print("Warning: Failed to send email report.")

    if any_failed:
        exit(1)


if __name__ == '__main__':
    main()
