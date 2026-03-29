import os
from pathlib import Path

from dotenv import load_dotenv

__all__ = [
    "API_KEY",
    "SEND_EMAILS",
    "GET_URL",
    "SERVERS_URL",
    "MAX_RETRIES",
    "RETRY_BACKOFF_FACTOR",
    "BACKUP_CONCURRENCY",
    "ROTATE",
    "POST_BACKUP_SCRIPT",
    "LOCAL_BACKUP_DIR",
    "DOWNLOAD_MAX_MBPS",
    "LOG_LEVEL",
]


# Environment .env
load_dotenv()


def _resolve_local_backup_dir() -> str:
    """Resolve local backup directory, with safe Windows default path."""
    env_path = (os.getenv("LOCAL_BACKUP_DIR") or "").strip()
    if env_path:
        return env_path

    if os.name == "nt":
        return str(Path.home() / "Documents" / "pterodactyl-backups")

    return ""

# API key stuff
API_KEY = os.getenv("API_KEY") or ""
GET_URL = os.getenv("GET_URL") or ""
SERVERS_URL = os.getenv("SERVERS_URL") or ""
MAX_RETRIES = int(os.getenv("MAX_RETRIES") or "5") or 5
RETRY_BACKOFF_FACTOR = int(os.getenv("RETRY_BACKOFF_FACTOR") or "0") or 1
BACKUP_CONCURRENCY = max(1, int(os.getenv("BACKUP_CONCURRENCY") or "3"))
SEND_EMAILS = (str(os.getenv("SEND_EMAILS") or "").lower() or "true") == "true"
ROTATE = (str(os.getenv("ROTATE") or "").lower() or "false") == "true"
POST_BACKUP_SCRIPT = os.getenv("POST_BACKUP_SCRIPT")  # Optional
LOCAL_BACKUP_DIR = _resolve_local_backup_dir()
DOWNLOAD_MAX_MBPS = max(0.0, float(os.getenv("DOWNLOAD_MAX_MBPS") or "0"))
LOG_LEVEL = os.getenv("LOG_LEVEL") or "ERROR"

EMAIL_SUBJECT = os.getenv("EMAIL_SUBJECT")
EMAIL_BODY = os.getenv("EMAIL_BODY")
TO_EMAIL = os.getenv("TO_EMAIL")
