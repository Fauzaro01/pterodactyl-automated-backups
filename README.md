![image](https://github.com/Fz77z/pterodactyl-automated-backups/assets/90436534/24af539c-eee8-49de-a598-3d3ea1f1f11f)

# Pterodactyl Automated Backups

## Overview

Pterodactyl Automated Backups is a Python script that automates the process of creating backups for all servers connected to your panel. It utilizes the Pterodactyl API to initiate backups for multiple servers consecutively. In case of backup failures, it provides a retry mechanism and can send Discord webhook alerts to notify the administrator.

## Features

- **Fully-automated-backups:** Supports automated backups for all servers connected to your pterodactyl panel.
- **Reliable:** Handles backup failures and retries the process for failed servers.
- **User-friendly:** Easy to set up and use, minimal technical expertise required.
- **Discord-webhook-support:** Sends optional Discord webhook alerts to notify the administrator about backup failures.
- **Detailed-logging:** Logs backup events and errors to a file for easy troubleshooting.
- **Any-type:** Supports both s3 and filesystem backups.
- **Backup-rotation** Removes older backups when backup limit is reached (filesystem backups only).
- **Post-backup-script** Can run a custom shell script after each successful backup.
- **Local-backup-export** Can download completed backup archives into a specific local directory, grouped by server.
- **Resume-download** Continues partial backup archive downloads using HTTP Range headers when connection drops.
- **Bounded-parallelism** Processes multiple servers at once with configurable concurrency.
- **Per-download-throttle** Limits bandwidth per download to reduce load when running backups in parallel.
- **Run-summary** Prints success/failed/skipped counts, total downloaded size, and total duration to CLI.
- **Live-progress-bar** Shows one-line progress by default with remaining servers, success/failed counts, and network download/upload traffic.
- **Run-summary-json** Saves execution summary to `run_summary.json` for auditing/dashboard.
- **SHA256-integrity-check** Calculates local SHA256 archive checksum and stores checksum comparison metadata.
- **Lightweight-api-validation** Validates key API payloads (server list, backup detail, download link).
- **Detailed-server-metadata** Stores richer per-server metadata for easier auditing and troubleshooting.
- **Dry-run-mode** Simulates the backup process using `--dry-run` without creating/deleting/downloading backups.
- **Retention-policy** Supports automatic cleanup of old local and remote backups by age (`RETENTION_DAYS_LOCAL`, `RETENTION_DAYS_REMOTE`).

## Prerequisites

Before using this script, ensure that the following dependencies are installed:

# Python3

Python 3.x: This script requires Python 3.x. You can check your Python version by running python3 --version in your terminal. If Python 3.x is not installed, you can install it via:

`sudo apt update && sudo apt install python3`

# Installing Modules

If pip is not installed, you can install it via: `sudo apt install python3-pip`

1. `requests`: A Python module used for making HTTP requests.
2. `python-dotenv`: A Python module used for handling .env files.
   you can install them using pip via :<br> `pip install requests && pip install python-dotenv`

Note: The `os`, `time`, `json`, `logging`, and `http` modules are part of the Python 3 Standard Library and are included with Python by default.

## Installation

To install Automated Backups, follow these steps:

1. Clone the repository: `git clone <repo_url>`
2. Navigate to the project directory: `cd automated-backups`
3. Setup your Python environment and install dependencies (Assuming Python and pip are installed)
4. rename the example env file: `mv .env.example .env`
5. Generate a client API key on your pterodactyl panel: `Account Settings > API Credentials > Create`
6. Replace the .env placeholder values with your own configuration.
   - Optional: set `LOCAL_BACKUP_DIR` to export backup archive files to local disk.
     - If not set (Windows/Linux), default path is `$currentPath/Backups`.
   - Optional: tune `BACKUP_CONCURRENCY` (recommended 3-5).
   - Optional: set `DOWNLOAD_MAX_MBPS` (per download, `0` means unlimited).
   - Optional: set `RETENTION_DAYS_LOCAL` and `RETENTION_DAYS_REMOTE` (days, `0` disables retention).
   - Optional: set `RUN_SUMMARY_FILE` (default `run_summary.json`).
   - Optional: set `LOG_LEVEL` and `LOG_INCLUDE` to control console verbosity and show only specific logs.
   - Optional: set `SHOW_PROGRESS` (`True` by default) to enable/disable live progress bar.
7. Test the script using following command: `python3 backup.py`
   - Dry-run simulation: `python3 backup.py --dry-run`

## Local Backup Folder Structure

When `LOCAL_BACKUP_DIR` is set (or defaulted to `$currentPath/Backups`), the script will create this structure:

- `<LOCAL_BACKUP_DIR>/<server_name>_<server_id>/server_info.json`
- `<LOCAL_BACKUP_DIR>/<server_name>_<server_id>/backup_<backup_uuid>.json`
- `<LOCAL_BACKUP_DIR>/<server_name>_<server_id>/<backup-archive-file>`

`server_info.json` now contains richer details (server status, limits, container/startup info, latest backup summary, local file info, and API context), including explicit `spec` fields for database/allocation/backup limits and CPU/memory/disk resources. `backup_<backup_uuid>.json` contains metadata about the downloaded backup file, including local `archive_sha256` and checksum comparison status.

If a download is interrupted, the script retries and resumes from the partial `.part` file when the remote endpoint supports `Range` requests.

Retention behavior:

- `RETENTION_DAYS_LOCAL`: removes local files matching `backup_*` older than N days.
- `RETENTION_DAYS_REMOTE`: removes remote (panel) backups older than N days, skipping locked backups.
- Set either value to `0` to disable that retention path.

`*** Please note: Ensure the account you used to generate the panel api key does not own any of the servers you wish to be backed up. ***`

## Setting Up a Cron Job

To ensure that the script runs automatically at regular intervals, you can set up a cron job. Here's a basic example that would run the backup every day at 4am:

1. Open your crontab file: crontab -e
2. Add the following line: 0 4 \* \* \* /path/to/env/bin/python3 /path/to/your/script/backup.py

## Logging

The script logs backup events and errors to a file named backup.log. You can find this file in the same directory where the script is located. The log format includes the log level and message.

## Disclaimer

This script is provided as-is without any warranty. Use it at your own risk. The author is not responsible for any damages or losses caused by using this script.

## Support

If you encounter any issues or have questions about the application, please visit my [discord](https://discord.gg/ngnKtNdv)
