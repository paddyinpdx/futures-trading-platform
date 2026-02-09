"""
Consumers Package - Redis Stream consumers for alert processing.

Consumes alerts from Redis Streams (published by the webhook service)
and processes them through the existing handler pipeline.

Imports are lazy to avoid loading redis module when REDIS_URL is not configured.
"""

__all__ = ["AlertConsumer", "start_alert_consumers", "stop_alert_consumers"]


def __getattr__(name: str) -> object:
    """Lazy import for consumer components - only loads redis when actually needed."""
    exports = {"AlertConsumer", "start_alert_consumers", "stop_alert_consumers"}

    if name in exports:
        # Only import if REDIS_URL is configured (or being accessed directly for testing)
        from consumers import alert_consumer

        return getattr(alert_consumer, name)

    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
