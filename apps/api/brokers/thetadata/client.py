"""
ThetaData HTTP API Client

Fetches historical option quotes from local Theta Terminal instance.
Terminal must be running on localhost:25510 (via Docker or standalone).
"""

from datetime import date, datetime
from typing import Any, Dict, List, Optional

import httpx

from utils.logger import log_debug, log_error, log_info, log_warning


class ThetaDataClient:
    """
    Client for ThetaData HTTP API (via Theta Terminal).

    Provides historical option quotes for replay mode and backtesting.
    """

    def __init__(self, base_url: str = "http://theta-data-terminal:25510"):
        """
        Initialize ThetaData client.

        Args:
            base_url: Theta Terminal HTTP endpoint (default: docker service name)
        """
        self.base_url = base_url
        self.client = httpx.AsyncClient(timeout=30.0)
        log_info(f"ThetaDataClient initialized: {base_url}")

    async def close(self):
        """Close HTTP client."""
        await self.client.aclose()

    async def health_check(self) -> bool:
        """
        Check if Theta Terminal is running and accessible.

        ThetaData Terminal doesn't have a dedicated status endpoint, so we
        check connectivity by making a lightweight request. Any response
        (even 404) indicates the server is running.

        Returns:
            True if terminal is healthy
        """
        try:
            # Just check if we can connect - any HTTP response means it's alive
            response = await self.client.get(f"{self.base_url}/", timeout=5.0)
            # Even a 404 means the server is running
            return response.status_code in (200, 404)
        except Exception as e:
            log_error(f"Theta Terminal health check failed: {e}")
            return False

    async def get_option_quotes(
        self,
        root: str,
        expiration: date,
        strike: float,
        right: str,
        start_date: date,
        end_date: date,
        interval_ms: int = 0,  # 0 = tick-level data
    ) -> List[Dict[str, Any]]:
        """
        Fetch historical option quotes for a specific contract.

        Args:
            root: Underlying symbol (e.g., "SPX")
            expiration: Option expiration date
            strike: Strike price (e.g., 6000.0)
            right: 'C' for call or 'P' for put
            start_date: Start date (inclusive)
            end_date: End date (inclusive)
            interval_ms: Interval in milliseconds (0 for tick-level)

        Returns:
            List of quote dictionaries with parsed fields
        """
        # Convert parameters to ThetaData format
        exp_fmt = int(expiration.strftime("%Y%m%d"))
        strike_fmt = int(strike * 1000)  # Convert to 1/10th cent (e.g., 6000.00 -> 6000000)
        start_fmt = int(start_date.strftime("%Y%m%d"))
        end_fmt = int(end_date.strftime("%Y%m%d"))

        # Build request
        url = f"{self.base_url}/v2/hist/option/quote"
        params = {
            "root": root,
            "exp": exp_fmt,
            "strike": strike_fmt,
            "right": right.upper(),
            "start_date": start_fmt,
            "end_date": end_fmt,
            "ivl": interval_ms,
            "rth": True,  # Regular trading hours only
        }

        log_debug(f"Fetching option quotes: {root} {strike} {right} exp={expiration}")

        try:
            response = await self.client.get(url, params=params)
            response.raise_for_status()

            data = response.json()

            # Parse response
            if not isinstance(data, dict) or "response" not in data:
                log_error(f"Unexpected ThetaData response format: {data}")
                return []

            quotes = []
            for row in data["response"]:
                # Format: [ms_of_day, bid_size, bid_exchange, bid, bid_condition,
                #          ask_size, ask_exchange, ask, ask_condition, date]
                if len(row) < 10:
                    continue

                quote = {
                    "ms_of_day": row[0],
                    "bid_size": row[1],
                    "bid_exchange": row[2],
                    "bid": float(row[3]) / 100 if row[3] else None,  # Convert from cents
                    "bid_condition": row[4],
                    "ask_size": row[5],
                    "ask_exchange": row[6],
                    "ask": float(row[7]) / 100 if row[7] else None,  # Convert from cents
                    "ask_condition": row[8],
                    "date": row[9],
                    "mid": None,
                }

                # Calculate mid price
                if quote["bid"] and quote["ask"]:
                    quote["mid"] = (quote["bid"] + quote["ask"]) / 2
                elif quote["bid"]:
                    quote["mid"] = quote["bid"]
                elif quote["ask"]:
                    quote["mid"] = quote["ask"]

                quotes.append(quote)

            log_info(f"Fetched {len(quotes)} option quotes for {root} {strike} {right}")
            return quotes

        except httpx.HTTPStatusError as e:
            log_error(f"ThetaData API error: {e.response.status_code} - {e.response.text}")
            return []
        except Exception as e:
            log_error(f"Failed to fetch option quotes: {e}")
            return []

    async def get_quote_at_time(
        self, root: str, expiration: date, strike: float, right: str, target_datetime: datetime
    ) -> Optional[Dict[str, Any]]:
        """
        Get the option quote closest to a specific datetime (for replay mode).

        Args:
            root: Underlying symbol
            expiration: Option expiration
            strike: Strike price
            right: 'C' or 'P'
            target_datetime: Target time to find quote (any timezone)

        Returns:
            Quote dict or None if not found
        """
        import pytz

        target_date = target_datetime.date()

        # Fetch quotes for the target day
        quotes = await self.get_option_quotes(
            root=root,
            expiration=expiration,
            strike=strike,
            right=right,
            start_date=target_date,
            end_date=target_date,
            interval_ms=0,  # Tick-level to find closest match
        )

        if not quotes:
            return None

        # CRITICAL: ThetaData stores ms_of_day in Eastern Time
        # We must convert target_datetime to ET before calculating ms_of_day
        eastern = pytz.timezone("US/Eastern")

        if target_datetime.tzinfo is not None:
            # Convert to Eastern Time
            target_et = target_datetime.astimezone(eastern)
        else:
            # Assume naive datetime is already in the correct timezone
            # (this shouldn't happen with properly constructed timestamps)
            target_et = eastern.localize(target_datetime)

        # Calculate ms_of_day in Eastern Time
        target_ms = (
            target_et.hour * 3600000
            + target_et.minute * 60000
            + target_et.second * 1000
            + target_et.microsecond // 1000
        )

        log_debug(
            f"ThetaData quote lookup: {target_datetime.isoformat()} -> ET {target_et.strftime('%H:%M:%S')} ({target_ms}ms)"
        )

        closest_quote = min(quotes, key=lambda q: abs(q["ms_of_day"] - target_ms))

        # Log the found quote details
        quote_time_ms = closest_quote["ms_of_day"]
        quote_hours = quote_time_ms // 3600000
        quote_mins = (quote_time_ms % 3600000) // 60000
        time_diff_ms = abs(quote_time_ms - target_ms)
        time_diff_minutes = time_diff_ms / 60000

        log_debug(
            f"ThetaData found quote at ET {quote_hours:02d}:{quote_mins:02d} "
            f"(diff={time_diff_minutes:.1f}min), bid=${closest_quote.get('bid')}, ask=${closest_quote.get('ask')}, mid=${closest_quote.get('mid')}"
        )

        # SANITY CHECK: Reject quotes that are too far from target time
        # A quote from 4 hours earlier is not valid for our use case
        MAX_STALENESS_MINUTES = 5
        if time_diff_minutes > MAX_STALENESS_MINUTES:
            log_warning(
                f"ThetaData quote too stale: {time_diff_minutes:.1f} min from target "
                f"(max {MAX_STALENESS_MINUTES} min). Rejecting."
            )
            return None

        # Add timestamp for convenience
        closest_quote["timestamp"] = target_datetime

        return closest_quote

    def format_option_symbol(self, root: str, expiration: date, strike: float, right: str) -> str:
        """
        Format option symbol for display/logging.

        Example: SPX 241220 C 6000
        """
        exp_str = expiration.strftime("%y%m%d")
        return f"{root} {exp_str} {right.upper()} {strike:.0f}"

    async def get_historical_index_prices(
        self,
        ticker: str,
        target_date: date,
        interval_ms: int = 60000,  # 1 minute default
    ) -> List[Dict[str, Any]]:
        """
        Fetch historical index prices from ThetaData.

        Args:
            ticker: Index symbol (e.g., "SPX", "VIX", "NDX")
            target_date: Date to fetch prices for
            interval_ms: Interval in milliseconds (default 60000 = 1 minute)

        Returns:
            List of price dicts: [{"timestamp": datetime, "price": float}, ...]
        """
        from datetime import timedelta

        # ThetaData expects dates in YYYYMMDD format
        date_str = target_date.strftime("%Y%m%d")

        url = f"{self.base_url}/v2/hist/index/price"
        params = {
            "root": ticker,
            "start_date": date_str,
            "end_date": date_str,
            "ivl": interval_ms,
        }

        log_debug(f"Fetching historical prices for {ticker} on {target_date}")

        try:
            response = await self.client.get(url, params=params)
            response.raise_for_status()

            data = response.json()

            if not isinstance(data, dict) or "response" not in data:
                log_error(f"Unexpected ThetaData response format: {data}")
                return []

            prices = []
            for row in data["response"]:
                if not row or len(row) < 3:
                    continue

                # Index format: [ms_of_day, price, date]
                ms_of_day = row[0]
                price = row[1]
                date_int = row[2]

                # Skip invalid prices
                if price == 0.0 or price is None:
                    continue

                # Parse date and add milliseconds of day
                day = datetime.strptime(str(date_int), "%Y%m%d")
                timestamp = day + timedelta(milliseconds=ms_of_day)

                prices.append(
                    {
                        "timestamp": timestamp,
                        "price": float(price),
                    }
                )

            log_info(f"Fetched {len(prices)} price points for {ticker} on {target_date}")
            return prices

        except httpx.HTTPStatusError as e:
            log_error(f"ThetaData API error: {e.response.status_code} - {e.response.text}")
            return []
        except Exception as e:
            log_error(f"Failed to fetch historical prices for {ticker}: {e}")
            return []


# Singleton instance
_theta_client: Optional[ThetaDataClient] = None


def get_theta_client() -> ThetaDataClient:
    """Get or create global ThetaData client instance."""
    global _theta_client
    if _theta_client is None:
        _theta_client = ThetaDataClient()
    return _theta_client


async def close_theta_client():
    """Close global ThetaData client."""
    global _theta_client
    if _theta_client:
        await _theta_client.close()
        _theta_client = None
