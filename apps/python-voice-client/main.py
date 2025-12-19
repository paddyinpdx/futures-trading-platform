import asyncio
import websockets
import json
import io
import struct
import ssl
import subprocess
from pathlib import Path
from datetime import datetime, time as dt_time, date

import yaml
import soundfile as sf
import sounddevice as sd
import aiohttp
import certifi

WS_URL = "ws://localhost:8001"
WEBHOOK_URL = "https://alerts.keryx.io/webhook/alert"
CONFIG_FILE = Path(__file__).parent / "../../voice-config.yml"

DAY_MAP = {
    "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6
}


def log(message: str):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{timestamp}] {message}")


def emergency_notify(message: str):
    """Fallback notification using macOS say command."""
    try:
        subprocess.run(["say", "-v", "Samantha", message], timeout=30)
    except Exception as e:
        log(f"Emergency notify failed: {e}")


class Config:
    def __init__(self, path: Path):
        self.announcements = []
        self.holidays = set()
        self.early_close = set()
        self.quiet_periods = []
        self.alerts_start_time = None
        self.voices = {
            "scheduled": "bm_daniel",
            "bullish": "af_heart",
            "bearish": "am_onyx",
            "default": "af_sarah"
        }
        self.load(path)

    def load(self, path: Path):
        if not path.exists():
            log(f"No config file found at {path}")
            return

        with open(path) as f:
            raw = yaml.safe_load(f)

        # Parse voices
        if "voices" in raw:
            self.voices.update(raw["voices"])

        # Parse alerts start time
        if "alerts_start_time" in raw:
            hour, minute = map(int, raw["alerts_start_time"].split(":"))
            self.alerts_start_time = dt_time(hour, minute)

        # Parse quiet periods
        for item in raw.get("quiet_periods", []) or []:
            start_h, start_m = map(int, item["start"].split(":"))
            end_h, end_m = map(int, item["end"].split(":"))
            days = [DAY_MAP[d.lower()] for d in item.get("days", ["mon", "tue", "wed", "thu", "fri"])]

            self.quiet_periods.append({
                "start": dt_time(start_h, start_m),
                "end": dt_time(end_h, end_m),
                "days": days
            })

        # Parse announcements
        for item in raw.get("announcements", []):
            hour, minute = map(int, item["time"].split(":"))
            days = [DAY_MAP[d.lower()] for d in item.get("days", ["mon", "tue", "wed", "thu", "fri"])]

            self.announcements.append({
                "time": dt_time(hour, minute),
                "message": item["message"],
                "days": days,
                "skip_holidays": item.get("skip_holidays", False),
                "skip_early_close": item.get("skip_early_close", False),
                "early_close_only": item.get("early_close_only", False),
            })

        # Parse holidays
        for d in raw.get("holidays", []):
            if isinstance(d, date):
                self.holidays.add(d)
            else:
                self.holidays.add(date.fromisoformat(str(d)))

        # Parse early close days
        for d in raw.get("early_close", []):
            if isinstance(d, date):
                self.early_close.add(d)
            else:
                self.early_close.add(date.fromisoformat(str(d)))

    def is_holiday(self, d: date) -> bool:
        return d in self.holidays

    def is_early_close(self, d: date) -> bool:
        return d in self.early_close

    def is_quiet_time(self, now: datetime) -> bool:
        """Check if current time falls within a quiet period."""
        current_time = now.time()
        weekday = now.weekday()

        for period in self.quiet_periods:
            if weekday not in period["days"]:
                continue

            start = period["start"]
            end = period["end"]

            # Handle overnight periods (e.g., 22:00 - 06:00)
            if start <= end:
                if start <= current_time <= end:
                    return True
            else:
                if current_time >= start or current_time <= end:
                    return True

        return False

    def should_announce(self, item: dict, now: datetime) -> bool:
        today = now.date()
        weekday = now.weekday()

        if weekday not in item["days"]:
            return False

        if item["skip_holidays"] and self.is_holiday(today):
            return False

        is_early = self.is_early_close(today)

        if item["early_close_only"] and not is_early:
            return False

        if item["skip_early_close"] and is_early:
            return False

        return True

    def should_suppress_alert(self, alert_text: str, now: datetime) -> bool:
        """Check if alert should be suppressed before alerts start time."""
        if not self.alerts_start_time:
            return False

        current_time = now.time()
        if current_time >= self.alerts_start_time:
            return False

        # Always allow trade notifications
        alert_lower = alert_text.lower()
        if "opened" in alert_lower or "closed" in alert_lower or "trade" in alert_lower:
            return False

        # Always allow PBR reversals
        if "pbr" in alert_lower or "reversal" in alert_lower:
            return False

        # Suppress everything else before alerts start time
        return True


# Global config
config: Config = None


async def send_announcement(message: str):
    """Send a message to the TTS webhook."""
    ssl_context = ssl.create_default_context(cafile=certifi.where())
    try:
        async with aiohttp.ClientSession() as session:
            await session.post(
                WEBHOOK_URL,
                json={"message": message, "voice": config.voices["scheduled"]},
                ssl=ssl_context
            )
        log(f"📢 Sent: {message}")
    except Exception as e:
        log(f"Failed to send announcement: {e}")


async def scheduler():
    """Triggers scheduled announcements."""
    global config
    config = Config(CONFIG_FILE)

    if not config.announcements:
        log("Scheduler: No announcements scheduled.")
        return

    log(f"Scheduler: Loaded {len(config.announcements)} announcements, "
        f"{len(config.holidays)} holidays, {len(config.early_close)} early close days, "
        f"{len(config.quiet_periods)} quiet periods")

    for item in config.announcements:
        days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
        day_str = ", ".join(days[d] for d in item["days"])
        flags = []
        if item["skip_holidays"]:
            flags.append("skip holidays")
        if item["skip_early_close"]:
            flags.append("skip early close")
        if item["early_close_only"]:
            flags.append("early close only")
        flag_str = f" ({', '.join(flags)})" if flags else ""
        log(f"  • {item['time'].strftime('%H:%M')} [{day_str}]{flag_str} - {item['message'][:30]}...")

    played_today = set()

    while True:
        now = datetime.now()
        current_time = now.time()

        # Reset at midnight and reload config
        if current_time.hour == 0 and current_time.minute == 0:
            played_today = set()
            config = Config(CONFIG_FILE)
            log("Scheduler: Reloaded config for new day")

        # Check each scheduled item
        for i, item in enumerate(config.announcements):
            if (current_time.hour == item["time"].hour and
                    current_time.minute == item["time"].minute and
                    i not in played_today):

                if config.should_announce(item, now):
                    log(f"🔔 Triggering scheduled announcement...")
                    await send_announcement(item["message"])

                played_today.add(i)

        await asyncio.sleep(30)


async def listen_and_play():
    """Connects to the WebSocket server and plays audio streams."""
    global config
    log(f"Connecting to WebSocket at {WS_URL}...")

    consecutive_failures = 0

    while True:
        try:
            async with websockets.connect(WS_URL) as websocket:
                log("Connection successful. Waiting for alerts...")
                consecutive_failures = 0  # Reset on successful connect

                while True:
                    full_payload = await websocket.recv()

                    # Check if this is a JSON message (for web UI) or binary audio
                    if isinstance(full_payload, str) or (isinstance(full_payload, bytes) and full_payload[0:1] == b'{'):
                        # JSON message - ignore (meant for web UI)
                        continue

                    # Binary audio message
                    header_len = struct.unpack('>I', full_payload[:4])[0]
                    header_bytes = full_payload[4:4 + header_len]
                    audio_bytes = full_payload[4 + header_len:]

                    header = json.loads(header_bytes.decode("utf-8"))
                    alert_text = header.get("text", "Audio received.")
                    audio_format = header.get("format", "WAV")
                    voice = header.get("voice", "unknown")

                    # Check quiet period
                    if config and config.is_quiet_time(datetime.now()):
                        log(f"🔇 Suppressed (quiet period): {alert_text}")
                        continue

                    # Check if alert should be suppressed before alerts start time
                    if config and config.should_suppress_alert(alert_text, datetime.now()):
                        log(f"🔇 Suppressed (before alerts start time): {alert_text}")
                        continue

                    log(f"--- Alert Received: {alert_text} ({audio_format}, {voice}) ---")

                    wav_io = io.BytesIO(audio_bytes)
                    data, sample_rate = sf.read(wav_io, dtype='float32')

                    log(f"Playing audio for: {alert_text}")
                    sd.play(data, samplerate=sample_rate)
                    sd.wait()

        except (ConnectionRefusedError, OSError) as e:
            consecutive_failures += 1
            log(f"Connection refused. Is the TTS service running at {WS_URL}?")

            if consecutive_failures == 3:
                emergency_notify("Keryx voice client cannot connect to server")

            log("Retrying in 5 seconds...")

        except websockets.exceptions.ConnectionClosedOK:
            log("Server closed connection gracefully. Retrying in 5 seconds...")

        except websockets.exceptions.ConnectionClosedError as e:
            log(f"Connection closed unexpectedly: {e}. Retrying in 5 seconds...")
            emergency_notify("Keryx server connection lost")

        except Exception as e:
            log(f"An unexpected error occurred: {e}")
            import traceback
            traceback.print_exc()
            emergency_notify(f"Keryx voice client error")
            log("Attempting to restart listener in 5 seconds...")

        await asyncio.sleep(5)


async def main():
    await asyncio.gather(
        listen_and_play(),
        scheduler()
    )


if __name__ == "__main__":
    try:
        emergency_notify("Keryx voice client starting")
        asyncio.run(main())
    except KeyboardInterrupt:
        log("\nClient shut down.")
    except Exception as e:
        log(f"Fatal error: {e}")
        emergency_notify(f"Keryx voice client crashed")
        raise