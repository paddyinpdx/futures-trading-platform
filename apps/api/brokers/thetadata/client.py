"""
ThetaData HTTP API Client

Fetches historical index prices from local Theta Terminal instance.
Terminal must be running on localhost:25510 (via Docker or standalone).

Used for backtesting when historical price data is not available in the database.
Currently supports SPX, SPY, and other index prices.
"""

from datetime import date, datetime
from typing import Any, Dict, List, Optional

import httpx
import pytz

from utils.logger import log_debug, log_error, log_info

# ThetaData returns timestamps in Eastern Time
EASTERN_TZ = pytz.timezone("US/Eastern")


class ThetaDataClient:
    """
    Client for ThetaData HTTP API (via Theta Terminal).

    Provides historical index prices for backtesting.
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
        except Exception as e:  # noqa: BLE001 - catch-all for external ThetaData API
            log_error(f"Theta Terminal health check failed: {e}")
            return False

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
        params: dict[str, str | int] = {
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
                # ThetaData ms_of_day is in Eastern Time
                day = datetime.strptime(str(date_int), "%Y%m%d")
                timestamp_naive = day + timedelta(milliseconds=ms_of_day)
                # Localize to Eastern Time, then convert to UTC for storage
                timestamp_et = EASTERN_TZ.localize(timestamp_naive)
                timestamp = timestamp_et.astimezone(pytz.UTC)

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
        except Exception as e:  # noqa: BLE001 - catch-all for external ThetaData API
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
