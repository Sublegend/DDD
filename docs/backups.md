[← Back to README](../README.md) · [All Docs](README.md)

# Backups, Databases & Hooks

## Live Discovery & the Golden Record

DDD requires **zero per-container labels or sidecar scripts**. It inspects running and stopped containers directly over `/var/run/docker.sock` and groups them by Docker Compose project (`com.docker.compose.project`) alongside standalone containers.

For each container it records a **Golden Record** (`golden_record.json`) capturing mounts, ports, networks and aliases, environment variables, resource limits, tmpfs, read-only rootfs, security options, ulimits, sysctls, logging, labels, database server version, and image fingerprint — everything needed to recreate the application on a blank host, handle database major-version changes, or export a clean `docker-compose.yml` + `.env`.

---

## Settings, Jobs & One-Off Backups

Three layers decide what is backed up. Put each choice in the first one that fits:

| Layer | What it decides | Where |
|---|---|---|
| **1. Backup settings** (per stack or container) | The global defaults every backup follows: mounts and patterns to leave out, quiesce mode, image saving, hooks | The gear icon (**Backup settings**), `ddd settings set`, or `POST /api/container-settings` |
| **2. Scheduled jobs** | Inherit those defaults and define *what* to back up, *when*, and *how many* backups to keep. Exclusions set on a job apply to that job only, on top of the defaults | **Jobs**, `ddd schedule add`, or `POST /api/schedules` |
| **3. One-off backups** | Inherit the defaults too, with optional overrides for a single run | **Back up** (on the **Docker** tab), `ddd backup` / `ddd stack`, or `POST /api/backup/*` |

Leave media, downloads, and caches out in **Backup settings** rather than in a job, so manual backups skip them too.

> [!IMPORTANT]
> **"Config only" does not mean "app configs without media".**
> - **Metadata only (`config_only`)** saves just the container's metadata, Golden Record, and Compose/`.env` files. It skips **all** volumes and bind mounts, including `/config`.
> - **App configs without media:** make a **full** backup and exclude the media, download, and cache mounts in **Backup settings**.

---

## Database-Aware Backups

DDD chooses the safest strategy each database supports (and you can override it per container):

1. **PostgreSQL, MySQL, MariaDB:** Runs a logical dump of the whole server using the database's own tool while the server keeps running, plus captures the data files as a fallback. If a dump fails, the backup is marked incomplete and you are notified.
   - **PostgreSQL:** each database in the dump is a snapshot of one moment. Different databases of one server are dumped one after the other.
   - **MySQL and MariaDB:** the whole dump is a snapshot of one moment (`--single-transaction`). If there are tables of an engine without snapshots (such as MyISAM or Aria), DDD locks all tables for the dump instead: reading goes on, writing waits until it is done.
   - **Only a login for one database:** when the container does not reveal an administrator's login (for example with `MYSQL_RANDOM_ROOT_PASSWORD`, or a PostgreSQL role that is no superuser), a dump cannot have the other databases and users. DDD then stops the server briefly to copy its files, which have everything, keeps the dump of the one database as an extra, and says so in a warning.
2. **MongoDB:** `mongodump` reads one collection after the other, so its dump of a standalone server is not of one moment. DDD stops the server cleanly while copying its data files, and keeps the dump as an extra. A restore uses the files; choose `--db dump` for the dump. Replica sets are stopped and copied without a dump.
3. **Apps with SQLite files** (e.g., Sonarr, Vaultwarden, Home Assistant): Detects SQLite databases by inspecting file headers, pauses the container briefly only while copying the SQLite files aside, and copies the rest of the container's data while it runs.
4. **Databases without an online dump** (e.g., InfluxDB, Elasticsearch): Stops the container cleanly while copying its data files, then starts it again. **Redis** is asked to save first and then only paused, because stopping a Redis instance without persistence would lose in-memory data.
5. **Never interrupt:** Available as an override when uptime matters more than consistency; copies that may be inconsistent are marked with a warning.

> [!NOTE]
> Only the container being backed up is paused. If another container writes to the same SQLite file at the same time, that copy can still be damaged.

> [!WARNING]
> **Mount the folder of an SQLite database, not the single file.** In WAL mode, SQLite keeps the newest changes in a second file beside the database (`app.db-wal`). With `-v /srv/app/app.db:/data/app.db`, that file is inside the container and not in the mount. DDD marks such a backup as incomplete; use `-v /srv/app:/data` instead.

**When something else interferes:** DDD checks that a container it stopped or paused stayed that way until everything was copied. If Compose, Watchtower, or a person started or unpaused it in the meantime, the backup is marked incomplete and says why. A container that keeps restarting is stopped for its backup. Files and folders that exist but cannot be read (no permission, a disconnected network drive) also make a backup incomplete.

---

## Archive Format & Verification

Each backup runs inside an ephemeral sister container (`/ddd worker backup`) spawned from DDD's own image:

- Streams volumes, bind mounts, database dumps, Golden Record, and Compose/`.env` files in a single pass into constant-RAM RFC 1952 `.tar.gz` (or `.tar.gz.age` when encrypted).
- Computes inline per-file SHA-256 checksums (`checksums.sha256`) and writes atomically (`.tmp` → final name).
- Compresses on up to four threads (configurable with `DDD_THREADS`).
- **Read-back verification:** Every new archive is read back and every checksum compared before the backup counts as good. The list of its files is saved on the way (not for encrypted backups), so browsing a new backup starts at once.
- **Stack bundles:** Services in a Compose stack back up concurrently (1 in Gentle, 2 in Auto, 3 in Fast, or `DDD_STACK_WORKERS`) and are bundled into `stack_<name>_<time>.tar` (or `.age.tar`). Shared volumes/bind mounts are included inside each referencing container's archive so any subset of services can be restored independently; on full-stack restore, each shared volume is unpacked only once.

---

## Incremental ("Small") Backups

A job (or CLI run with `--changes`) can save only files that changed since the last full backup:

- If no full backup exists yet, the first run automatically creates one.
- A changed file is stored whole; a PostgreSQL, MySQL, or MariaDB server is captured as a fresh dump of everything rather than raw data files. Settings, TLS certificates, and other files that you put into its data folder come along. (With a login for only one database, and for MongoDB, the changed data files are saved.)
- Incremental archives include the timestamp of their base full backup in their filename (e.g. `web_1798210044~1798210042.tar.gz` depends on `web_1798210042.tar.gz`).
- Retention automatically keeps a full backup for as long as any incremental backup still depends on it.
- Only full-scope backups (not config-only backups) support incremental mode.
- Every incremental builds directly on a full backup, never on another incremental. Any point in time takes at most two files.

### Moving Incremental Backups

You do not have to work out which files belong together:

- **Download** in the Web UI asks which backups to include. The full backup always comes along. All of them arrive in one plain `.tar` (`backups_<name>_<date>.tar`) with the original archives unchanged inside, so any tar program can open it too.
- **Upload** takes that file apart again and asks which backup to restore, with the newest one chosen. You can also select several single archives at once. If a full backup is missing, DDD names it, and returns to the incremental one when it has arrived.
- **Checked at once:** The backup you want to restore is checked first, then the others that came with it. **Verify** in a backup does the same for the full one and the increments that belong to it, except for those that passed their last check.
- **Copied into the backup folder by hand**, such a file shows up above the list with an **Unpack** button (or run `/ddd unpack <file>`).
- While there are incremental backups, DDD keeps a `README.txt` in the backup folder that says which files belong together, for whoever looks there without DDD.
- DDD 0.1.1 and older do not know the combined file. Open it with a tar program there and upload the archives in it one by one.

---

## Saving Container Images

Most backup tools break if a custom image isn't pushed to a registry or a tag is withdrawn from Docker Hub years later:

- **Default (Auto):** If an image cannot be pulled from a registry (custom local builds or withdrawn/delisted tags), DDD automatically saves the image inside the backup archive. Otherwise DDD records its exact digest and pulls it again on restore.
- You can switch to **Save every image** or **Save no images** per container, per backup, or per job.
- Inside a stack bundle, services sharing the same image store only one copy.
- **Private registries:** Mount your Docker credentials read-only (`-v ~/.docker/config.json:/root/.docker/config.json:ro` after `docker login`) so DDD can check digests and pull private images on restore. (Credentials stored only in a host OS `credsStore` helper are not in `config.json`.)

---

## Leaving Files Out (Exclusions)

Under a container's or stack's **Backup settings**, list `.gitignore`-style patterns (one per line), such as:

```gitignore
cache/
*.log
node_modules/
/config/Logs
```

- Excluded directories remain in the backup as **empty directories** with their original owner and mode so apps that expect the folder to exist keep working.
- On restore, files that were intentionally left out are preserved in place rather than deleted when a folder is replaced.
- Database server data directories are **never** excluded, and `.log` files belonging to LevelDB/RocksDB are protected because they contain live data.
- Negation patterns (`!`) are not supported.
- Exclusions set on a job apply to that job only, in addition to the ones in **Backup settings**.
- When creating a job, DDD flags folders that look like media, download or cache directories, or are on a network drive, and asks once whether to exclude them.

---

## Commands Around a Backup (Hooks)

For apps that need to enter maintenance mode or flush state before copying (such as Nextcloud), open the gear icon (**Backup settings**) → **Advanced** on the container:

| Hook | Example (Nextcloud) |
|---|---|
| Run before the backup | `php occ maintenance:mode --on` |
| Run after the backup | `php occ maintenance:mode --off` |

- Both run inside the container via `sh` (like `docker exec`), so the container must have a shell.
- If the **before** command fails, no backup is taken and the error is reported.
- The **after** command always runs — as soon as copying finishes, when a backup fails, when you cancel a job, and even on DDD's next startup if DDD crashed in between (tracked under `.ddd/hooks/` in `/data`).
- If the **after** command could not even be started (Docker is restarting, or the container is not running yet), it stays owed and DDD keeps trying for as long as the container exists.
- If the **after** command fails, the archive is still kept, but the job is marked incomplete so you know the app may still be in maintenance mode.
- Default timeout is 5 minutes (adjustable per container).
- Hooks are skipped for stopped containers and config-only backups. For stacks, configure hooks on the individual containers.
- Hooks are stored only in `container_settings.json` (never read from container labels) and are hidden from `DDD_READONLY_TOKEN` because commands may contain secrets.

---

## Jobs, Retention, Retries & Load Control

- **Schedules:** Create as many jobs as you need — targeting specific containers/stacks, or everything (including newly added containers). Schedule by interval (`30m`, `6h`, `24h`, `7d`) or 5-field cron (`0 3 * * *`) in `TZ`. Jobs take turns cleanly.
- **Retention:** Keep either the newest *N* backups, or use GFS rules (e.g., newest 3 + 1 per day for 7 days, 1 per week for 4 weeks, 1 per month for 12 months, 1 per year for 2 years). An archive is kept if any rule matches or if an incremental backup needs it. Retention only prunes archives created by that same job — manual backups stay until you delete them.
- **Automatic retries:** Failed containers (for instance, one being updated or a busy database) are retried automatically after 5 minutes and 15 minutes — backing up only what failed. You are notified if the final attempt fails.
- **One backup per container at a time:** A second backup of the same container waits until the first one has let go of it.
- **Containers always come back:** If Docker cannot resume a container after its backup (its port was taken, for example), the job is marked incomplete, you are notified, and DDD keeps trying until the container runs again.
- **Containers started with `--rm`** are paused even if you chose **Stop**, because Docker would delete them.
- **Cancel anytime:** Stopping a running backup unpauses/restarts any affected container and removes partial `.tmp` files.
- **Only finished archives reach the backup folder:** DDD writes and checks each archive in the work folder (`/staging` or `/data/staging`), then delivers it: a plain rename on the same disk, otherwise a copy that is flushed to disk before it gets its name. Existing files are never replaced. See [Storage Layout](getting-started.md#storage-layout).
- **Processor load:** Under **Settings**, choose **Gentle**, **Auto** (default: uses idle CPU and yields to other containers), or **Fast**.
- **Secrets scrubbing (`--no-secrets`):** Config-only or shareable backups can omit passwords from env vars, commands, health checks, labels, and URLs. For disaster recovery, keep secrets in and enable [`age` encryption](encryption-and-offsite.md) instead.

---

[← Previous: Getting Started & Configuration](getting-started.md) · [All Docs](README.md) · [Next: Guided Restore & Moving Hosts →](restore.md)
