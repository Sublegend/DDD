[← Back to README](../README.md) · [All Docs](README.md)

# Monitoring, Checks & Metrics

## Notifications & Heartbeats

Configure notifications under **Settings**, or with `ddd alerts set --url <address>` and `ddd alerts test`, so failed, incomplete, or damaged backups speak up immediately:

- **Notification targets:** ntfy, Gotify, Apprise, Home Assistant, Discord, Slack, Mattermost, and Telegram (`http://` or `https://`, with optional credentials).
- **Heartbeats:** Each job can ping **Healthchecks.io** or an **Uptime Kuma** push monitor, alerting you when a backup fails to arrive — even if the entire host is offline.
- **Retry outbox:** Notifications and heartbeats that fail to send are retried for ~40 minutes (queued retries in memory are lost if DDD restarts).
- **Health endpoint:** `GET /api/health` returns `"backups_ok": false` whenever a scheduled backup failed/incomplete, a damaged archive is detected, a restore drill failed, offsite copying has been failing, or a mounted folder is missing.
- **Damaged settings files:** A file in `.ddd/` that cannot be decoded is kept as `<name>.damaged` and reported as a problem. While `container_settings.json` is unknown no backups are made, and while DDD cannot tell which archives must stay, nothing is pruned. While `made_by.json` or `stays_here.json` is unknown, nothing is copied offsite either. While `checks.json` is unknown, every incremental backup becomes a full one. Repair the file and give it back its name, or delete the `.damaged` file to start without its contents.

### What Is Still to Set Up

`docker exec ddd /ddd checkup` (also `GET /api/checkup` and the MCP tool `ddd_checkup`) lists what is wrong and what is still open: apps that no job covers, large folders nobody decided about, jobs that never ran, no alerts, no tested restore, no encryption, and no second copy. The **Docker** tab shows what is open as **Finish setup**, where a line can be hidden for that browser. Only real problems change `"backups_ok"` and the exit code.

---

## Regular Integrity Checks & Automated Restore Drills

### Monthly Archive Verification

Storage media can silently corrupt data over time. By default, DDD re-reads every archive once a month and checks every file against its recorded SHA-256 checksum (one archive at a time, only while no backup job is running):

- If an archive is damaged, DDD alerts you, displays a banner at the top of the Web UI, sets `"backups_ok": false`, and notes whether an offsite copy exists.
- Adjust the frequency or turn checks off under **Settings → Regular checks**.
- Stack bundles are checked where they are. Nothing is unpacked, so no extra free space is needed, and a backup folder on a network drive is only read from once.
- Opening a backup in the Web UI does not check it again: it shows when the last check was, and **Verify** starts one now.

### Automated Restore Drills

Restore drills go beyond checksum verification (disabled by default; enable a schedule or click **Test now** under **Settings → Regular checks**, or use `ddd drill set --days 30` and `ddd drill run stack:<name>`):

- DDD restores the newest backup of each container and stack as an isolated copy, loads any database dump, waits until every container becomes healthy or stays running, and then deletes all drill containers, volumes, networks, and temporary images (labeled `ddd.drill=true`, also cleaned up on startup).
- **Network & host isolation:** Drill containers have no published ports, no host bind mounts, no Docker socket access, and no outbound internet access by default (preventing a test clone from sending duplicate emails or polling queues). Apps that refuse to boot without internet access can opt into **Let the copies reach the internet** or be excluded from drills.
- Drills run sequentially and never overlap with scheduled backups (a due backup waits for the current drill to finish).
- A passing drill proves the container starts and stays healthy; it cannot validate application-level business logic.

---

## Prometheus Metrics (`GET /metrics`)

`GET /metrics` exposes Prometheus text format (compatible with Prometheus, VictoriaMetrics, Grafana Alloy, Telegraf, etc.).

Unless the login is off, `/metrics` requires a Bearer token — `DDD_READONLY_TOKEN` is built for this:

```yaml
scrape_configs:
  - job_name: ddd
    scrape_interval: 60s
    authorization:
      credentials: "<DDD_READONLY_TOKEN>"
    static_configs:
      - targets: ["nas.local:8080"]
```

*(There is no localhost bypass because reverse proxies make all traffic appear local. Only numeric gauges/counters and target names are exported — never messages, URLs, host paths, or hook commands.)*

### Exported Metrics

| Metric | Meaning |
|---|---|
| `ddd_backups_ok`, `ddd_problems` | `0` whenever anything needs attention, plus total problem count |
| `ddd_backups_total{result}` | Backups since DDD started (`ok`, `failed`, `cancelled`) |
| `ddd_last_backup_timestamp_seconds`, `ddd_last_backup_size_bytes`, `ddd_last_backup_success` | Per container and stack (`kind`, `target`) |
| `ddd_job_ok`, `ddd_job_enabled`, `ddd_job_last_run_timestamp_seconds`, `ddd_job_last_success_timestamp_seconds`, `ddd_job_next_run_timestamp_seconds` | Per scheduled job (`id`, `job`) |
| `ddd_archives`, `ddd_archives_bytes`, `ddd_backup_folder_free_bytes`, `ddd_backup_folder_mounted` | Backup folder inventory and mount status |
| `ddd_folder_mounted{folder}`, `ddd_disk_free_bytes{folders}` | Mount status of each DDD folder (`data`, `staging`, `backups`, `offsite`), and free space once per disk |
| `ddd_archive_checks{result}`, `ddd_oldest_check_timestamp_seconds` | Regular SHA-256 check counts (`good`, `damaged`, `unknown`) |
| `ddd_drill_ok`, `ddd_drill_timestamp_seconds` | Last restore drill result per container and stack |
| `ddd_offsite_enabled`, `ddd_offsite_ok`, `ddd_offsite_copied_archives`, `ddd_offsite_waiting_archives`, `ddd_offsite_waiting_bytes` | Offsite replication status |
| `ddd_work{state}`, `ddd_encryption_enabled`, `ddd_info`, `process_resident_memory_bytes`, `ddd_memory_peak_bytes` | DDD runtime status and memory |

### Example Alerting Rules

```yaml
groups:
  - name: ddd
    rules:
      - alert: BackupsNeedAttention
        expr: ddd_backups_ok == 0 or absent(ddd_backups_ok)
        for: 15m
      - alert: NoBackupForTwoDays
        expr: time() - ddd_last_backup_timestamp_seconds > 2 * 86400
```

---

[← Previous: CLI, REST API & MCP Integration](cli-and-mcp.md) · [All Docs](README.md) · [Next: Known Limits & Caveats →](known-limits.md)
