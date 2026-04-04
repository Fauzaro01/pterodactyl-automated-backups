import argparse
import os
import sys
import time
import json
import re
import hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from urllib.parse import unquote, urlparse
from typing import Callable, Dict, List, Any, Optional

from logprise import logger
import requests

from api_request import get_traffic_stats, request, reset_traffic_stats
from config import (
    BACKUP_CONCURRENCY,
    DOWNLOAD_MAX_MBPS,
    GET_URL,
    LOCAL_BACKUP_DIR,
    MAX_RETRIES,
    POST_BACKUP_SCRIPT,
    RETENTION_DAYS_LOCAL,
    RETENTION_DAYS_REMOTE,
    ROTATE,
    RUN_SUMMARY_FILE,
    SERVERS_URL,
    SHOW_PROGRESS,
)


_DIRECT_DOWNLOAD_LOCK = Lock()
_DIRECT_DOWNLOAD_BYTES = 0


def _add_direct_download_traffic(downloaded: int) -> None:
    global _DIRECT_DOWNLOAD_BYTES
    with _DIRECT_DOWNLOAD_LOCK:
        _DIRECT_DOWNLOAD_BYTES += max(0, int(downloaded))


def _get_direct_download_traffic() -> int:
    with _DIRECT_DOWNLOAD_LOCK:
        return int(_DIRECT_DOWNLOAD_BYTES)


def _reset_direct_download_traffic() -> None:
    global _DIRECT_DOWNLOAD_BYTES
    with _DIRECT_DOWNLOAD_LOCK:
        _DIRECT_DOWNLOAD_BYTES = 0


def _sanitize_path_part(value: str) -> str:
    """Sanitize value for safe cross-platform filenames."""
    sanitized = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", str(value or "").strip())
    sanitized = re.sub(r"\s+", "_", sanitized)
    return sanitized[:120] or "unknown"


def _extract_download_url(download_payload: Dict[str, Any]) -> str:
    """Extract download URL from Pterodactyl download endpoint response."""
    attrs = download_payload.get("attributes")
    candidates = [download_payload]

    if isinstance(attrs, dict):
        candidates.append(attrs)

    for source in candidates:
        for key in ("url", "signed_url", "download_url"):
            value = source.get(key)
            if value:
                return str(value)

    raise requests.exceptions.RequestException(
        "Backup download URL not found in API response"
    )


def _resolve_filename(response: requests.Response, backup_uuid: str) -> str:
    """Resolve filename from headers or URL, fallback to uuid.zip."""
    disposition = response.headers.get("content-disposition", "")
    if "filename=" in disposition:
        filename = disposition.split("filename=")[-1].strip().strip('"')
        if filename:
            return _sanitize_path_part(filename)

    url_path_name = Path(unquote(urlparse(str(response.url)).path)).name
    if url_path_name:
        return _sanitize_path_part(url_path_name)

    return f"backup_{backup_uuid}.zip"


def _format_size(size_bytes: int) -> str:
    """Format bytes to human readable size."""
    size = float(max(0, size_bytes))
    units = ["B", "KB", "MB", "GB", "TB"]

    for unit in units:
        if size < 1024 or unit == units[-1]:
            return f"{size:.2f} {unit}"
        size /= 1024

    return f"{size_bytes} B"


def _render_progress_bar(
    completed: int,
    total: int,
    success: int,
    failed: int,
    skipped: int,
    run_started_at: float,
) -> None:
    """Render one-line progress status to stdout."""
    if total <= 0:
        return

    bar_width = 28
    ratio = min(1.0, max(0.0, completed / total))
    filled = int(bar_width * ratio)
    bar = "#" * filled + "-" * (bar_width - filled)
    remaining = max(0, total - completed)
    elapsed = time.time() - run_started_at

    api_traffic = get_traffic_stats()
    upload_bytes = int(api_traffic.get("uploaded_bytes") or 0)
    download_bytes = int(api_traffic.get("downloaded_bytes") or 0) + _get_direct_download_traffic()

    line = (
        f"\r[{bar}] {completed}/{total} "
        f"S:{success} F:{failed} Sk:{skipped} "
        f"Remaining:{remaining} "
        f"DL:{_format_size(download_bytes)} UL:{_format_size(upload_bytes)} "
        f"Elapsed:{elapsed:.1f}s"
    )

    sys.stdout.write(line)
    sys.stdout.flush()

    if completed >= total:
        sys.stdout.write("\n")
        sys.stdout.flush()


def _mb_to_human(value_mb: Any) -> str:
    """Convert MB value to human-readable string."""
    try:
        value_int = int(value_mb or 0)
    except (TypeError, ValueError):
        value_int = 0
    return _format_size(value_int * 1024 * 1024)


def _iso_now() -> str:
    """Current UTC timestamp in ISO8601 format."""
    return datetime.now(timezone.utc).isoformat()


def _parse_iso_datetime(value: Any) -> Optional[datetime]:
    """Parse ISO8601 timestamps from API safely."""
    if not value:
        return None

    try:
        normalized = str(value).replace("Z", "+00:00")
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt
    except (TypeError, ValueError):
        return None


def _validate_server_list_payload(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Validate lightweight schema for server list endpoint."""
    if not isinstance(payload, dict):
        raise requests.exceptions.RequestException("Server list payload is not an object")

    data = payload.get("data")
    if data is None:
        return []

    if not isinstance(data, list):
        raise requests.exceptions.RequestException("Server list 'data' is not a list")

    for i, item in enumerate(data):
        attributes = (item or {}).get("attributes") if isinstance(item, dict) else None
        if not isinstance(attributes, dict):
            raise requests.exceptions.RequestException(
                f"Invalid server item at index {i}: missing attributes"
            )

        if not attributes.get("identifier"):
            raise requests.exceptions.RequestException(
                f"Invalid server item at index {i}: missing identifier"
            )

        if "feature_limits" not in attributes or not isinstance(
            attributes.get("feature_limits"), dict
        ):
            raise requests.exceptions.RequestException(
                f"Invalid server item at index {i}: missing feature_limits"
            )

    return data


def _validate_backup_details_payload(payload: Dict[str, Any], server_id: str) -> Dict[str, Any]:
    """Validate lightweight schema for backup details endpoint."""
    if not isinstance(payload, dict):
        raise requests.exceptions.RequestException(
            f"[{server_id}] Backup details payload is not an object"
        )

    attributes = payload.get("attributes")
    if not isinstance(attributes, dict):
        raise requests.exceptions.RequestException(
            f"[{server_id}] Backup details missing 'attributes' object"
        )

    return attributes


def _validate_download_payload(payload: Dict[str, Any], server_id: str) -> None:
    """Validate lightweight schema for backup download endpoint."""
    if not isinstance(payload, dict):
        raise requests.exceptions.RequestException(
            f"[{server_id}] Download payload is not an object"
        )

    attrs = payload.get("attributes")
    has_url_root = any(payload.get(k) for k in ("url", "signed_url", "download_url"))
    has_url_attr = isinstance(attrs, dict) and any(
        attrs.get(k) for k in ("url", "signed_url", "download_url")
    )

    if not (has_url_root or has_url_attr):
        raise requests.exceptions.RequestException(
            f"[{server_id}] Download payload missing signed URL"
        )


def _calculate_sha256(file_path: Path) -> str:
    """Calculate sha256 hash for file integrity checks."""
    digest = hashlib.sha256()
    with file_path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _build_server_info_payload(
    server_attr: Dict[str, Any],
    backup_attributes: Dict[str, Any],
    archive_path: Path,
    archive_size: int,
    archive_sha256: str,
    checksum_match: Optional[bool],
    backup_uuid: str,
    server_backup_url: str,
) -> Dict[str, Any]:
    """Build detailed server metadata payload for easier troubleshooting/auditing."""
    backup_name = backup_attributes.get("name") or f"backup_{backup_uuid}"
    limits = server_attr.get("limits") or {}
    feature_limits = server_attr.get("feature_limits") or {}

    return {
        "generated_at": _iso_now(),
        "schema_version": 3,
        "source": "pterodactyl-automated-backups",
        "server": {
            "identifier": server_attr.get("identifier"),
            "name": server_attr.get("name"),
            "description": server_attr.get("description"),
            "node": server_attr.get("node"),
            "status": {
                "is_installing": server_attr.get("is_installing"),
                "is_suspended": server_attr.get("is_suspended"),
                "is_transferring": server_attr.get("is_transferring"),
            },
            "resource_limits": limits,
            "feature_limits": feature_limits,
            "spec": {
                "limits": {
                    "cpu_percent": limits.get("cpu"),
                    "memory_mb": limits.get("memory"),
                    "memory_human": _mb_to_human(limits.get("memory")),
                    "disk_mb": limits.get("disk"),
                    "disk_human": _mb_to_human(limits.get("disk")),
                    "io_weight": limits.get("io"),
                    "swap_mb": limits.get("swap"),
                    "swap_human": _mb_to_human(limits.get("swap")),
                    "threads": limits.get("threads"),
                },
                "feature_limits": {
                    "database_limit": feature_limits.get("databases"),
                    "allocation_limit": feature_limits.get("allocations"),
                    "backup_limit": feature_limits.get("backups"),
                },
            },
            "container": {
                "image": (server_attr.get("container") or {}).get("image"),
                "startup_command": (server_attr.get("container") or {}).get("startup_command"),
            },
            "created_at": server_attr.get("created_at"),
            "updated_at": server_attr.get("updated_at"),
        },
        "latest_backup": {
            "uuid": backup_uuid,
            "name": backup_name,
            "is_successful": backup_attributes.get("is_successful"),
            "is_locked": backup_attributes.get("is_locked"),
            "bytes": backup_attributes.get("bytes"),
            "size_human": _format_size(int(backup_attributes.get("bytes") or 0)),
            "checksum": backup_attributes.get("checksum"),
            "completed_at": backup_attributes.get("completed_at"),
            "created_at": backup_attributes.get("created_at"),
        },
        "local_storage": {
            "directory": str(archive_path.parent),
            "archive_file": archive_path.name,
            "archive_file_path": str(archive_path),
            "archive_size_bytes": archive_size,
            "archive_size_human": _format_size(archive_size),
            "archive_sha256": archive_sha256,
            "remote_checksum": backup_attributes.get("checksum"),
            "checksum_match": checksum_match,
        },
        "api_context": {
            "backups_url": server_backup_url,
            "download_endpoint": f"{server_backup_url}/{backup_uuid}/download",
        },
        "raw_server_attributes": server_attr,
        "raw_backup_attributes": backup_attributes,
    }


def _download_archive_with_resume(
    download_url_getter: Callable[[], str],
    archive_path: Path,
    server_id: str,
) -> int:
    """Download file with resume/retry support using HTTP Range header."""
    max_bytes_per_sec = int(DOWNLOAD_MAX_MBPS * 1024 * 1024) if DOWNLOAD_MAX_MBPS > 0 else 0
    if max_bytes_per_sec > 0:
        logger.info(
            f"[{server_id}] Download throttle active at {DOWNLOAD_MAX_MBPS:.2f} MB/s"
        )

    if archive_path.exists():
        existing = archive_path.stat().st_size
        logger.info(
            f"[{server_id}] Archive already exists ({archive_path.name}, {_format_size(existing)}), skipping download"
        )
        return existing

    partial_path = archive_path.with_suffix(archive_path.suffix + ".part")
    expected_total_size: Optional[int] = None

    for attempt in range(1, MAX_RETRIES + 1):
        download_url = download_url_getter()
        existing_size = partial_path.stat().st_size if partial_path.exists() else 0
        headers = {}
        write_mode = "wb"

        if existing_size > 0:
            headers["Range"] = f"bytes={existing_size}-"
            write_mode = "ab"

        try:
            with requests.get(
                download_url,
                stream=True,
                timeout=180,
                headers=headers,
            ) as response:
                response.raise_for_status()

                if existing_size > 0 and response.status_code == 200:
                    logger.warning(
                        f"[{server_id}] Server does not support resume for this file, restarting download from 0"
                    )
                    write_mode = "wb"
                    existing_size = 0

                if response.status_code == 206:
                    content_range = response.headers.get("content-range", "")
                    match = re.match(r"bytes\s+\d+-\d+/(\d+)", content_range)
                    if match:
                        expected_total_size = int(match.group(1))
                elif response.headers.get("content-length", "").isdigit():
                    content_length = int(response.headers["content-length"])
                    expected_total_size = existing_size + content_length

                attempt_start = time.monotonic()
                attempt_downloaded = 0

                with partial_path.open(write_mode) as file_handler:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            file_handler.write(chunk)
                            _add_direct_download_traffic(len(chunk))
                            if max_bytes_per_sec > 0:
                                attempt_downloaded += len(chunk)
                                elapsed = time.monotonic() - attempt_start
                                expected_elapsed = attempt_downloaded / max_bytes_per_sec
                                if expected_elapsed > elapsed:
                                    time.sleep(expected_elapsed - elapsed)

            current_size = partial_path.stat().st_size if partial_path.exists() else 0
            if expected_total_size and current_size < expected_total_size:
                raise requests.exceptions.RequestException(
                    f"Incomplete download: {current_size}/{expected_total_size} bytes"
                )

            partial_path.replace(archive_path)
            final_size = archive_path.stat().st_size
            logger.info(
                f"[{server_id}] Download completed: {archive_path.name} ({_format_size(final_size)})"
            )
            return final_size

        except (requests.exceptions.RequestException, OSError) as e:
            logger.warning(
                f"[{server_id}] Download attempt {attempt}/{MAX_RETRIES} failed: {e}"
            )
            if attempt == MAX_RETRIES:
                raise requests.exceptions.RequestException(
                    f"Download failed after {MAX_RETRIES} attempts"
                ) from e
            time.sleep(min(2**attempt, 30))

    raise requests.exceptions.RequestException("Unexpected download failure")


def _save_backup_locally(
    server_attr: Dict[str, Any],
    backup_uuid: str,
    backup_details: Dict[str, Any],
    server_backup_url: str,
) -> Dict[str, Any]:
    """Download backup archive and save metadata into local server folder."""
    if not LOCAL_BACKUP_DIR:
        return {"archive_size": 0, "archive_sha256": "", "checksum_match": None}

    server_id = server_attr["identifier"]
    server_name = server_attr["name"]
    safe_server_name = _sanitize_path_part(server_name)
    server_dir = Path(LOCAL_BACKUP_DIR).expanduser() / f"{safe_server_name}_{server_id}"
    server_dir.mkdir(parents=True, exist_ok=True)

    archive_path = server_dir / f"backup_{backup_uuid}.zip"
    logger.info(f"[{server_id}] Downloading backup archive to {server_dir}")

    def _get_download_url() -> str:
        payload = request(
            f"{server_backup_url}/{backup_uuid}/download",
            fetch_all_pages=False,
        )
        _validate_download_payload(payload, server_id)
        return _extract_download_url(payload)

    archive_size = _download_archive_with_resume(_get_download_url, archive_path, server_id)
    archive_sha256 = _calculate_sha256(archive_path)

    backup_attributes = backup_details.get("attributes", {})
    remote_checksum = str(backup_attributes.get("checksum") or "").strip().lower()
    checksum_match = (
        archive_sha256.lower() == remote_checksum if remote_checksum else None
    )

    server_info_payload = _build_server_info_payload(
        server_attr=server_attr,
        backup_attributes=backup_attributes,
        archive_path=archive_path,
        archive_size=archive_size,
        archive_sha256=archive_sha256,
        checksum_match=checksum_match,
        backup_uuid=backup_uuid,
        server_backup_url=server_backup_url,
    )

    server_info_path = server_dir / "server_info.json"
    with server_info_path.open("w", encoding="utf-8") as f:
        json.dump(server_info_payload, f, indent=2, ensure_ascii=False)

    metadata = {
        "server": {
            "id": server_id,
            "name": server_name,
        },
        "backup": backup_attributes,
        "archive_file": archive_path.name,
        "archive_size_bytes": archive_size,
        "archive_size_human": _format_size(archive_size),
        "archive_sha256": archive_sha256,
        "remote_checksum": backup_attributes.get("checksum"),
        "checksum_match": checksum_match,
        "server_info_file": str(server_info_path),
        "saved_at": int(time.time()),
        "saved_at_iso": _iso_now(),
    }

    metadata_path = server_dir / f"backup_{backup_uuid}.json"
    with metadata_path.open("w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2, ensure_ascii=False)

    if checksum_match is False:
        logger.warning(
            f"[{server_id}] SHA256 checksum mismatch. local={archive_sha256} remote={remote_checksum}"
        )

    logger.success(f"[{server_id}] Backup archive saved at {archive_path}")
    return {
        "archive_size": archive_size,
        "archive_sha256": archive_sha256,
        "checksum_match": checksum_match,
    }


def _wait_backup_completion(
    server_id: str,
    backup_uuid: str,
    server_backup_url: str,
) -> Dict[str, Any]:
    """Wait until backup is complete and return details."""
    logger.info(f"[{server_id}] Waiting for backup completion...")
    wait_start = time.time()
    completion_checks = 0

    while True:
        completion_checks += 1
        response = request(
            f"{server_backup_url}/{backup_uuid}",
            data={"per_page": 100},
            fetch_all_pages=False,
        )
        attributes = _validate_backup_details_payload(response, server_id)

        if attributes.get("completed_at"):
            elapsed = time.time() - wait_start
            logger.info(f"[{server_id}] Backup completed after {elapsed:.1f}s")

            if attributes.get("is_successful") is False:
                raise requests.exceptions.RequestException("Backup finished with failure")

            return response

        if completion_checks % 6 == 0:  # Log every minute
            elapsed = time.time() - wait_start
            logger.info(
                f"[{server_id}] Still waiting for backup completion ({elapsed:.1f}s elapsed)"
            )

        time.sleep(10)


def _cleanup_local_retention(retention_days: int, dry_run: bool = False) -> Dict[str, int]:
    """Delete local backup files older than retention window."""
    removed_files = 0
    reclaimed_bytes = 0

    if retention_days <= 0 or not LOCAL_BACKUP_DIR:
        return {"removed_files": 0, "reclaimed_bytes": 0}

    base_dir = Path(LOCAL_BACKUP_DIR).expanduser()
    if not base_dir.exists():
        logger.info(
            f"Local retention skipped, directory not found: {base_dir}"
        )
        return {"removed_files": 0, "reclaimed_bytes": 0}

    cutoff_ts = time.time() - (retention_days * 86400)

    for file_path in base_dir.rglob("backup_*"):
        if not file_path.is_file():
            continue

        try:
            stat = file_path.stat()
        except OSError:
            continue

        if stat.st_mtime >= cutoff_ts:
            continue

        if dry_run:
            logger.info(
                f"[DRY-RUN] Local retention would remove: {file_path} ({_format_size(stat.st_size)})"
            )
        else:
            try:
                file_path.unlink()
                logger.info(
                    f"Local retention removed: {file_path} ({_format_size(stat.st_size)})"
                )
            except OSError as e:
                logger.warning(f"Failed to remove retained file {file_path}: {e}")
                continue

        removed_files += 1
        reclaimed_bytes += int(stat.st_size)

    mode = "DRY-RUN" if dry_run else "ACTIVE"
    logger.info(
        f"Local retention ({mode}) complete | days={retention_days} | files={removed_files} | reclaimed={_format_size(reclaimed_bytes)}"
    )
    return {"removed_files": removed_files, "reclaimed_bytes": reclaimed_bytes}


def _cleanup_remote_retention(
    server: Dict[str, Any],
    retention_days: int,
    dry_run: bool = False,
) -> int:
    """Delete remote backups older than retention window for a single server."""
    if retention_days <= 0:
        return 0

    server_attr = server["attributes"]
    server_id = server_attr["identifier"]
    server_name = server_attr["name"]
    cutoff_dt = datetime.now(timezone.utc) - timedelta(days=retention_days)

    logger.info(
        f"[{server_id}] Checking remote retention for '{server_name}' ({retention_days} days)"
    )

    url = f"{SERVERS_URL}{server_id}/backups"
    response = request(url)
    backups = response.get("data") or []

    deleted = 0
    for backup in backups:
        attributes = (backup or {}).get("attributes") or {}
        backup_uuid = attributes.get("uuid")
        backup_name = attributes.get("name") or f"backup_{backup_uuid}"

        created_at = _parse_iso_datetime(attributes.get("created_at"))
        if not created_at or created_at >= cutoff_dt:
            continue

        if attributes.get("is_locked"):
            logger.info(
                f"[{server_id}] Retention skip locked backup '{backup_name}'"
            )
            continue

        delete_url = f"{SERVERS_URL}{server_id}/backups/{backup_uuid}"
        if dry_run:
            logger.info(
                f"[{server_id}] [DRY-RUN] Remote retention would delete '{backup_name}' ({backup_uuid})"
            )
        else:
            logger.info(
                f"[{server_id}] Remote retention deleting '{backup_name}' ({backup_uuid})"
            )
            request(delete_url, method="DELETE")
            time.sleep(1)

        deleted += 1

    if deleted > 0:
        mode = "would delete" if dry_run else "deleted"
        logger.info(
            f"[{server_id}] Remote retention {mode} {deleted} old backup(s)"
        )

    return deleted


def remove_old_backup(server: Dict[str, Any], dry_run: bool = False) -> int:
    """Remove older backups when limit is reached."""
    server_id = server["attributes"]["identifier"]
    backup_limit = server["attributes"]["feature_limits"]["backups"]
    server_name = server["attributes"]["name"]

    logger.info(
        f"[{server_id}] Checking backups for '{server_name}' (limit: {backup_limit})"
    )
    if backup_limit == 0:
        logger.info(
            f"[{server_id}] ==> No backups needed for this server"
        )
        return 0

    try:
        url = f"{SERVERS_URL}{server_id}/backups"
        response = request(url)
        backups = sorted(response["data"], key=lambda b: b["attributes"]["created_at"])
        backup_count = len(backups)

        if backup_count >= backup_limit:
            # Calculate how many backups to remove
            to_delete = backup_count - backup_limit + 1
            logger.info(
                f"[{server_id}] Need to remove {to_delete} backup(s) to stay under limit"
            )

            i = 0
            deleted = 0

            while to_delete > 0 and i < backup_count:
                backup = backups[i]
                backup_name = backup["attributes"]["name"]
                backup_uuid = backup["attributes"]["uuid"]
                i += 1

                if backup["attributes"]["is_locked"]:
                    logger.warning(
                        f"[{server_id}] Backup '{backup_name}' is locked, skipping"
                    )
                    continue

                url = f"{SERVERS_URL}{server_id}/backups/{backup_uuid}"
                if dry_run:
                    logger.info(
                        f"[{server_id}] [DRY-RUN] Would remove backup: '{backup_name}' (UUID: {backup_uuid})"
                    )
                else:
                    logger.info(
                        f"[{server_id}] Removing backup: '{backup_name}' (UUID: {backup_uuid})"
                    )
                    request(url, method="DELETE")
                deleted += 1
                to_delete -= 1
                if not dry_run:
                    time.sleep(2)

            if to_delete > 0:
                logger.error(
                    f"[{server_id}] Failed to delete enough backups: {to_delete} more needed, "
                    f"deleted {deleted}, {backup_count-deleted} remain"
                )
        else:
            logger.info(
                f"[{server_id}] No backups need removal ({backup_count}/{backup_limit})"
            )

        return deleted

    except requests.exceptions.RequestException as e:
        logger.error(f"[{server_id}] Error deleting backups: {e}")
        return 0


def _process_single_server(
    server: Dict[str, Any],
    index: int,
    total: int,
    dry_run: bool = False,
    retention_days_remote: int = 0,
) -> Dict[str, Any]:
    """Process a single server backup and return server result summary."""
    server_attr = server["attributes"]
    server_id = server_attr["identifier"]
    server_name = server_attr["name"]
    backup_limit = server_attr["feature_limits"]["backups"]
    started_at = time.time()

    result = {
        "server_id": server_id,
        "server_name": server_name,
        "status": "failed",
        "download_size": 0,
        "archive_sha256": "",
        "checksum_match": None,
        "error": "",
        "duration_seconds": 0.0,
        "simulated": False,
        "remote_retention_deleted": 0,
    }

    logger.info(f"[{server_id}] ({index}/{total}) Processing '{server_name}'")

    try:
        if retention_days_remote > 0:
            result["remote_retention_deleted"] = _cleanup_remote_retention(
                server,
                retention_days=retention_days_remote,
                dry_run=dry_run,
            )

        if ROTATE:
            remove_old_backup(server, dry_run=dry_run)

        if backup_limit == 0:
            logger.info(f"[{server_id}] Backup limit is 0, skipping backup")
            result["status"] = "skipped"
            return result

        if dry_run:
            result["simulated"] = True
            logger.info(
                f"[{server_id}] [DRY-RUN] Would create backup for '{server_name}'"
            )
            if LOCAL_BACKUP_DIR:
                logger.info(
                    f"[{server_id}] [DRY-RUN] Would wait backup completion and download archive to local storage"
                )
            if POST_BACKUP_SCRIPT:
                logger.info(
                    f"[{server_id}] [DRY-RUN] Would run post-backup script"
                )
            result["status"] = "success"
            return result

        url = f"{SERVERS_URL}{server_id}/backups"
        backup = request(url, method="POST", data={"per_page": 100})
        backup_uuid = backup["attributes"]["uuid"]

        logger.info(f"[{server_id}] Backup started (UUID: {backup_uuid})")

        if POST_BACKUP_SCRIPT or LOCAL_BACKUP_DIR:
            backup_details = _wait_backup_completion(server_id, backup_uuid, url)

            if LOCAL_BACKUP_DIR:
                local_save = _save_backup_locally(
                    server_attr,
                    backup_uuid,
                    backup_details,
                    url,
                )
                result["download_size"] = int(local_save.get("archive_size") or 0)
                result["archive_sha256"] = str(local_save.get("archive_sha256") or "")
                result["checksum_match"] = local_save.get("checksum_match")

            if POST_BACKUP_SCRIPT:
                logger.info(f"[{server_id}] Running post-backup script")
                run_script(server_id, backup_uuid)

        result["status"] = "success"
        logger.info(f"[{server_id}] Backup process complete")
        return result

    except requests.exceptions.RequestException as e:
        result["error"] = str(e)
        logger.error(f"[{server_id}] Error during backup: {e}")
        return result
    except Exception as e:  # defensive catch for worker thread stability
        result["error"] = str(e)
        logger.exception(f"[{server_id}] Unhandled error during backup: {e}")
        return result
    finally:
        result["duration_seconds"] = round(time.time() - started_at, 2)


def backup_servers(
    all_servers: Dict[str, Any],
    dry_run: bool = False,
    retention_days_local: int = 0,
    retention_days_remote: int = 0,
) -> Dict[str, Any]:
    """Backup all servers with bounded parallelism and return run summary."""
    if not isinstance(all_servers, dict):
        logger.warning(
            "Unexpected server list payload type from API; expected dict. Treating as empty list."
        )
        all_servers = {}

    servers = all_servers.get("data") or []
    if not isinstance(servers, list):
        logger.warning(
            "Unexpected 'data' shape in server list payload; expected list. Treating as empty list."
        )
        servers = []

    server_count = len(servers)
    started_at = time.time()

    reset_traffic_stats()
    _reset_direct_download_traffic()
    local_retention = _cleanup_local_retention(retention_days_local, dry_run=dry_run)

    if server_count == 0:
        return {
            "total_servers": 0,
            "success_count": 0,
            "failed_count": 0,
            "skipped_count": 0,
            "failed_servers": [],
            "errors": [],
            "server_results": [],
            "total_download_bytes": 0,
            "network_download_bytes": 0,
            "network_upload_bytes": 0,
            "dry_run": dry_run,
            "local_retention_removed_files": local_retention.get("removed_files", 0),
            "local_retention_reclaimed_bytes": local_retention.get("reclaimed_bytes", 0),
            "remote_retention_deleted": 0,
            "duration_seconds": 0.0,
        }

    workers = min(BACKUP_CONCURRENCY, server_count)
    logger.info(
        f"Starting backup process for {server_count} servers with concurrency={workers}"
    )

    results: List[Dict[str, Any]] = []
    completed = 0
    success = 0
    failed = 0
    skipped = 0

    if SHOW_PROGRESS:
        _render_progress_bar(0, server_count, 0, 0, 0, started_at)

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [
            executor.submit(
                _process_single_server,
                server,
                i,
                server_count,
                dry_run,
                retention_days_remote,
            )
            for i, server in enumerate(servers, 1)
        ]

        for future in as_completed(futures):
            result = future.result()
            results.append(result)
            completed += 1

            server_id = result["server_id"]
            status = result["status"]
            duration = result["duration_seconds"]

            if status == "success":
                success += 1
            elif status == "skipped":
                skipped += 1
            else:
                failed += 1

            if status == "success":
                logger.success(
                    f"[{server_id}] SUCCESS in {duration:.2f}s, downloaded {_format_size(result['download_size'])}"
                )
            elif status == "skipped":
                logger.warning(f"[{server_id}] SKIPPED in {duration:.2f}s")
            else:
                logger.error(
                    f"[{server_id}] FAILED in {duration:.2f}s | {result.get('error', 'Unknown error')}"
                )

            if SHOW_PROGRESS:
                _render_progress_bar(
                    completed,
                    server_count,
                    success,
                    failed,
                    skipped,
                    started_at,
                )

    failed_servers = [r["server_id"] for r in results if r["status"] == "failed"]
    success_count = sum(1 for r in results if r["status"] == "success")
    skipped_count = sum(1 for r in results if r["status"] == "skipped")
    failed_count = len(failed_servers)
    errors = [
        {"server_id": r["server_id"], "error": r["error"]}
        for r in results
        if r["status"] == "failed" and r.get("error")
    ]
    total_download_bytes = sum(int(r.get("download_size") or 0) for r in results)
    api_traffic = get_traffic_stats()
    network_download_bytes = int(api_traffic.get("downloaded_bytes") or 0) + _get_direct_download_traffic()
    network_upload_bytes = int(api_traffic.get("uploaded_bytes") or 0)
    remote_retention_deleted = sum(int(r.get("remote_retention_deleted") or 0) for r in results)
    duration_seconds = round(time.time() - started_at, 2)

    return {
        "total_servers": server_count,
        "success_count": success_count,
        "failed_count": failed_count,
        "skipped_count": skipped_count,
        "failed_servers": failed_servers,
        "errors": errors,
        "server_results": results,
        "total_download_bytes": total_download_bytes,
        "network_download_bytes": network_download_bytes,
        "network_upload_bytes": network_upload_bytes,
        "dry_run": dry_run,
        "local_retention_removed_files": local_retention.get("removed_files", 0),
        "local_retention_reclaimed_bytes": local_retention.get("reclaimed_bytes", 0),
        "remote_retention_deleted": remote_retention_deleted,
        "duration_seconds": duration_seconds,
    }


def _write_run_summary_json(summary: Dict[str, Any]) -> None:
    """Persist execution summary to JSON file for auditing/dashboard usage."""
    summary_payload = {
        "generated_at": _iso_now(),
        "source": "pterodactyl-automated-backups",
        "summary": {
            "total_servers": summary.get("total_servers", 0),
            "success_count": summary.get("success_count", 0),
            "failed_count": summary.get("failed_count", 0),
            "skipped_count": summary.get("skipped_count", 0),
            "dry_run": bool(summary.get("dry_run", False)),
            "total_download_bytes": summary.get("total_download_bytes", 0),
            "total_download_human": _format_size(int(summary.get("total_download_bytes", 0))),
            "network_download_bytes": summary.get("network_download_bytes", 0),
            "network_download_human": _format_size(int(summary.get("network_download_bytes", 0))),
            "network_upload_bytes": summary.get("network_upload_bytes", 0),
            "network_upload_human": _format_size(int(summary.get("network_upload_bytes", 0))),
            "local_retention_removed_files": summary.get("local_retention_removed_files", 0),
            "local_retention_reclaimed_bytes": summary.get("local_retention_reclaimed_bytes", 0),
            "local_retention_reclaimed_human": _format_size(
                int(summary.get("local_retention_reclaimed_bytes", 0))
            ),
            "remote_retention_deleted": summary.get("remote_retention_deleted", 0),
            "duration_seconds": summary.get("duration_seconds", 0),
        },
        "failed_servers": summary.get("failed_servers", []),
        "errors": summary.get("errors", []),
        "server_results": summary.get("server_results", []),
    }

    output_path = Path(RUN_SUMMARY_FILE).expanduser()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with output_path.open("w", encoding="utf-8") as f:
        json.dump(summary_payload, f, indent=2, ensure_ascii=False)

    logger.info(f"Run summary JSON saved to {output_path}")


def run_script(server_id: str, backup_uuid: str) -> None:
    """Run post-backup script and log result."""
    script_cmd = f"sh {POST_BACKUP_SCRIPT} {server_id} {backup_uuid}"
    logger.info(f"[{server_id}] Executing: {script_cmd}")

    exit_status = os.system(script_cmd)

    if exit_status > 0:
        logger.error(
            f"[{server_id}] Post-backup script failed with exit code {exit_status}"
        )
    else:
        logger.success(f"[{server_id}] Post-backup script completed successfully")


def _parse_args() -> argparse.Namespace:
    """Parse CLI arguments for runtime behavior."""
    parser = argparse.ArgumentParser(
        description="Pterodactyl automated backups"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate backup flow without creating/deleting/downloading backups",
    )
    return parser.parse_args()


if __name__ == "__main__":
    cli_args = _parse_args()

    logger.info(
        "Backup script started, "
        f"DRY_RUN={cli_args.dry_run}, "
        f"ROTATE={ROTATE}, "
        f"POST_BACKUP_SCRIPT={POST_BACKUP_SCRIPT}, "
        f"LOCAL_BACKUP_DIR={LOCAL_BACKUP_DIR}, "
        f"RETENTION_DAYS_LOCAL={RETENTION_DAYS_LOCAL}, "
        f"RETENTION_DAYS_REMOTE={RETENTION_DAYS_REMOTE}, "
        f"BACKUP_CONCURRENCY={BACKUP_CONCURRENCY}, "
        f"DOWNLOAD_MAX_MBPS={DOWNLOAD_MAX_MBPS}, "
        f"RUN_SUMMARY_FILE={RUN_SUMMARY_FILE}, "
        f"SHOW_PROGRESS={SHOW_PROGRESS}"
    )
    try:
        server_list = request(GET_URL, data={"per_page": 100, "type": "admin"})
        try:
            validated_servers = _validate_server_list_payload(server_list)
            if isinstance(server_list, dict):
                server_list["data"] = validated_servers
            else:
                server_list = {"data": validated_servers}
        except requests.exceptions.RequestException as e:
            logger.warning(
                f"Server list validation warning: {e}. No servers will be processed."
            )
            server_list = {"data": []}

        server_count = len(server_list.get("data", []))
        logger.info(f"Retrieved {server_count} servers")

        summary = backup_servers(
            server_list,
            dry_run=cli_args.dry_run,
            retention_days_local=RETENTION_DAYS_LOCAL,
            retention_days_remote=RETENTION_DAYS_REMOTE,
        )
        _write_run_summary_json(summary)
        logger.info(
            "Run summary | "
            f"Total: {summary['total_servers']} | "
            f"Success: {summary['success_count']} | "
            f"Failed: {summary['failed_count']} | "
            f"Skipped: {summary['skipped_count']} | "
            f"DryRun: {summary.get('dry_run')} | "
            f"Downloaded: {_format_size(summary['total_download_bytes'])} | "
            f"Network DL: {_format_size(summary['network_download_bytes'])} | "
            f"Network UL: {_format_size(summary['network_upload_bytes'])} | "
            f"Local Retention Removed: {summary.get('local_retention_removed_files', 0)} file(s) | "
            f"Remote Retention Deleted: {summary.get('remote_retention_deleted', 0)} backup(s) | "
            f"Duration: {summary['duration_seconds']:.2f}s"
        )

        if summary["failed_servers"]:
            logger.error(
                f"Failed server IDs: {', '.join(summary['failed_servers'])}"
            )
            exit_code = 1
            logger.warning(f"Exiting with code {exit_code} due to failed backups")
            exit(exit_code)
    except Exception as e:
        logger.exception(f"Unhandled exception in backup script: {e}")
        exit(2)
