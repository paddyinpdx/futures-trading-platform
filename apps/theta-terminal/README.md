# Theta Terminal - Historical Options Data

This service runs [Theta Terminal](https://www.thetadata.net/) in a Docker container to provide historical option quotes via HTTP API.

## What is Theta Terminal?

Theta Terminal is a local Java application that:
- Proxies requests to ThetaData's servers
- Caches historical data locally (speeds up repeated queries)
- Handles authentication with your ThetaData credentials
- Provides HTTP API on `localhost:25510`

## Setup

### 1. Get ThetaData Credentials

Sign up at [thetadata.net](https://www.thetadata.net/) and get a subscription (STANDARD plan or higher for historical data).

### 2. Configure Environment Variables

Create a `.env` file in the project root:

```bash
# Copy the example file
cp .env.example .env

# Edit with your credentials
THETADATA_USERNAME=your_email@example.com
THETADATA_PASSWORD=your_password_here
```

### 3. Start Theta Terminal

```bash
# Start just the theta-terminal service
docker-compose up theta-terminal

# Or start all services
docker-compose up
```

The terminal will:
- Download the latest JAR on first run
- Authenticate with ThetaData servers
- Start HTTP API on port 25510
- Run health checks every 30 seconds

### 4. Verify It's Running

Check the logs:
```bash
docker logs keryx-theta
```

Test the API:
```bash
curl http://localhost:25510/v2/system/status
```

## Usage

### From Python (tts-service)

```python
from thetadata_client import get_theta_client

# Get client (uses docker service name internally)
client = get_theta_client()

# Fetch historical quotes
quotes = await client.get_option_quotes(
    root="SPX",
    expiration=date(2024, 12, 20),
    strike=6000.0,
    right="C",
    start_date=date(2024, 12, 15),
    end_date=date(2024, 12, 15)
)
```

### From Outside Docker

The API is exposed on `localhost:25510`, so you can access it from any language:

```bash
# Example: Fetch SPX 6000 call quotes for Dec 15, 2024
curl "http://localhost:25510/v2/hist/option/quote?\
root=SPX&\
exp=20241220&\
strike=6000000&\
right=C&\
start_date=20241215&\
end_date=20241215&\
ivl=60000"
```

## Fetching Historical Data for Replay

Use the `fetch_historical_data.py` script to populate option quotes for past trading sessions:

```bash
# Inside tts-service container
python fetch_historical_data.py \
  --start "2024-12-15 09:30" \
  --end "2024-12-15 16:00"
```

This will:
1. Find all trades in that time range
2. Fetch option quotes from ThetaData for each trade
3. Store quotes in the `option_quotes` table for replay mode

## Troubleshooting

**Terminal won't start:**
- Check credentials in `.env` file
- Verify Java 21 is available in the container
- Check logs: `docker logs keryx-theta`

**Health check failing:**
- Terminal takes ~60 seconds to fully start
- Check if port 25510 is already in use
- Verify ThetaData servers are reachable

**No data returned:**
- Verify your subscription includes historical data
- Check date range (market must have been open)
- SPX options use special ticker formatting

## Resources

- [ThetaData HTTP API Docs](https://http-docs.thetadata.us/)
- [Getting Started Guide](https://http-docs.thetadata.us/Articles/Getting-Started/Getting-Started.html)
- [Running ThetaData server on GKE](https://blog.aleascope.io/posts/thetadata/)
