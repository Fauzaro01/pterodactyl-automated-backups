import os
from pathlib import Path

from dotenv import load_dotenv

__all__ = [
    "API_KEY",
    "SEND_NOTIFICATIONS",
    "SEND_EMAILS",
    "DISCORD_WEBHOOK_URL",
    "NOTIFY_SUBJECT",
    "NOTIFY_BODY",
    "GET_URL",
    "SERVERS_URL",
    "MAX_RETRIES",
    "RETRY_BACKOFF_FACTOR",
    "BACKUP_CONCURRENCY",
    "ROTATE",
    "POST_BACKUP_SCRIPT",
    "LOCAL_BACKUP_DIR",
    "DOWNLOAD_MAX_MBPS",
    "RETENTION_DAYS_LOCAL",
    "RETENTION_DAYS_REMOTE",
    "RUN_SUMMARY_FILE",
    "LOG_LEVEL",
    "LOG_INCLUDE",
    "SHOW_PROGRESS",
]


# Environment .env
load_dotenv()


def _resolve_local_backup_dir() -> str:
    """Resolve local backup directory.

    If LOCAL_BACKUP_DIR is empty, default to $currentPath/Backups
    where currentPath is the directory where the script is executed.
    """
    env_path = (os.getenv("LOCAL_BACKUP_DIR") or "").strip()
    if env_path:
        return env_path

    return str(Path.cwd() / "Backups")

# API key stuff
API_KEY = os.getenv("API_KEY") or ""
GET_URL = os.getenv("GET_URL") or ""
SERVERS_URL = os.getenv("SERVERS_URL") or ""
MAX_RETRIES = int(os.getenv("MAX_RETRIES") or "5") or 5
RETRY_BACKOFF_FACTOR = int(os.getenv("RETRY_BACKOFF_FACTOR") or "0") or 1
BACKUP_CONCURRENCY = max(1, int(os.getenv("BACKUP_CONCURRENCY") or "3"))
_send_notifications_env = os.getenv("SEND_NOTIFICATIONS")
if _send_notifications_env is None:
    _send_notifications_env = os.getenv("SEND_EMAILS")
SEND_NOTIFICATIONS = (
    (str(_send_notifications_env or "").lower() or "false") == "true"
)
# Backward compatibility for older code/env naming.
SEND_EMAILS = SEND_NOTIFICATIONS

DISCORD_WEBHOOK_URL = (os.getenv("DISCORD_WEBHOOK_URL") or "").strip()
NOTIFY_SUBJECT = os.getenv("NOTIFY_SUBJECT") or os.getenv("EMAIL_SUBJECT") or "Backup Error"
NOTIFY_BODY = (
    os.getenv("NOTIFY_BODY")
    or os.getenv("EMAIL_BODY")
    or "An error occurred during backup:"
)

ROTATE = (str(os.getenv("ROTATE") or "").lower() or "false") == "true"
POST_BACKUP_SCRIPT = os.getenv("POST_BACKUP_SCRIPT")  # Optional
LOCAL_BACKUP_DIR = _resolve_local_backup_dir()
DOWNLOAD_MAX_MBPS = max(0.0, float(os.getenv("DOWNLOAD_MAX_MBPS") or "0"))
RETENTION_DAYS_LOCAL = max(0, int(os.getenv("RETENTION_DAYS_LOCAL") or "0"))
RETENTION_DAYS_REMOTE = max(0, int(os.getenv("RETENTION_DAYS_REMOTE") or "0"))
RUN_SUMMARY_FILE = os.getenv("RUN_SUMMARY_FILE") or "run_summary.json"
LOG_LEVEL = os.getenv("LOG_LEVEL") or "ERROR"
LOG_INCLUDE = os.getenv("LOG_INCLUDE") or ""
SHOW_PROGRESS = (str(os.getenv("SHOW_PROGRESS") or "").lower() or "true") == "true"
