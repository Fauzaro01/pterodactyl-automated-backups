import importlib
import time
import sys
from typing import List

from logprise import logger
import requests

from config import (
    DISCORD_WEBHOOK_URL,
    LOG_INCLUDE,
    LOG_LEVEL,
    NOTIFY_BODY,
    NOTIFY_SUBJECT,
    SEND_NOTIFICATIONS,
)


__all__ = ["notify_error"]


def _parse_log_include(include_value: str) -> List[str]:
    """Parse comma-separated include tokens for log filtering."""
    return [x.strip().lower() for x in include_value.split(",") if x.strip()]


LOG_INCLUDE_TOKENS = _parse_log_include(LOG_INCLUDE)


def _console_filter(record: dict) -> bool:
    """Filter console logs by LOG_INCLUDE tokens when provided."""
    if not LOG_INCLUDE_TOKENS:
        return True

    haystack = " ".join(
        [
            str(record.get("name", "")),
            str(record.get("function", "")),
            str(record.get("message", "")),
            str(record.get("level", {}).name if record.get("level") else ""),
        ]
    ).lower()

    return any(token in haystack for token in LOG_INCLUDE_TOKENS)

# Remove default sink so we can control verbosity consistently
logger.remove()

# Console handler (respects LOG_LEVEL and optional LOG_INCLUDE filter)
logger.add(
    sys.stderr,
    level=LOG_LEVEL,
    filter=_console_filter,
    format="{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | {name}:{function}:{line} - {message}",
)

# Add file handler for all logs (kept unfiltered for full history)
logger.add(
    "backup.log",
    rotation="500 KB",
    retention=15,
    level="INFO",
    format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {name}:{function}:{line} - {message}",
)

# Add file handler for errors only
logger.add(
    "backup_error.log",
    rotation="500 KB",
    retention=5,
    level="ERROR",
    format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {name}:{function}:{line} | {process} - {message}",
)

# Set global log level (filters at the sink level)
if LOG_LEVEL not in [
    "TRACE",
    "DEBUG",
    "INFO",
    "SUCCESS",
    "WARNING",
    "ERROR",
    "CRITICAL",
]:
    logger.warning(f"Invalid LOG_LEVEL {LOG_LEVEL}, defaulting to INFO")
    LOG_LEVEL = "INFO"


def notify_error(error: str = "") -> None:
    """Send error notification via Discord webhook if enabled."""
    if not SEND_NOTIFICATIONS:
        return

    if not DISCORD_WEBHOOK_URL:
        logger.error("DISCORD_WEBHOOK_URL not set, can't send Discord notification")
        return

    logger.info(
        f"Sending error notification: {error[:50]}{'...' if len(error) > 50 else ''}"
    )

    body = f"{NOTIFY_BODY}\n\n{error}".strip()
    payload = {
        "embeds": [
            {
                "title": NOTIFY_SUBJECT,
                "description": body[:4000],
                "color": 15158332,
            }
        ]
    }

    try:
        response = requests.post(DISCORD_WEBHOOK_URL, json=payload, timeout=15)
        if response.status_code not in (200, 204):
            logger.error(
                f"Failed to send Discord notification: HTTP {response.status_code} - {response.text}"
            )
    except Exception as e:
        logger.exception(f"Error sending Discord notification: {e}")


def _check_required(name: str) -> None:
    """Check that required configuration variables are set."""
    mod = importlib.import_module("config")
    if name not in mod.__dict__ or not mod.__dict__[name]:
        err_msg = (
            f"{name} environment variable missing. Please set it in your .env file."
        )
        logger.error(err_msg)
        notify_error(err_msg)
        exit(1)


# Initialize and validate configuration
logger.info(f"Initializing with log level: {LOG_LEVEL}")
if LOG_INCLUDE_TOKENS:
    logger.info(
        f"Console log include filter active: {', '.join(LOG_INCLUDE_TOKENS)}"
    )
start_time = time.time()

_check_required("API_KEY")
_check_required("GET_URL")
_check_required("SERVERS_URL")

if SEND_NOTIFICATIONS:
    logger.info("Discord notifications enabled, checking webhook configuration")
    _check_required("DISCORD_WEBHOOK_URL")
else:
    logger.info("Notifications disabled")

logger.debug(f"Initialization completed in {time.time() - start_time:.3f}s")
