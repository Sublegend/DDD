[← Back to README](../README.md) · [All Docs](README.md)

# Getting Started & Configuration

*(Pre-built multi-arch images are published on [GHCR](https://github.com/Sublegend/DDD/pkgs/container/ddd) for `linux/amd64` and `linux/arm64`. To build locally instead, see [Architecture & Building from Source](building.md).)*

## Running DDD

### Option 1: `docker run`

```bash
docker run -d \
  --name ddd \
  --restart unless-stopped \
  -p 127.0.0.1:8080:8080 \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v ddd-data:/data \
  ghcr.io/sublegend/ddd:v0.1
```

Open **`http://localhost:8080`** and choose a password — all running containers and Compose stacks appear immediately.

### Option 2: `docker compose`

Start from [`blood/docker-compose.yml`](../blood/docker-compose.yml):

```yaml
services:
  ddd:
    image: ghcr.io/sublegend/ddd:v0.1
    container_name: ddd
    restart: unless-stopped
    security_opt:
      - no-new-privileges:true
    ports:
      - "127.0.0.1:8080:8080" # localhost only; choose a password before exposing to your network
    environment:
      DDD_PORT: "8080"
      # DDD_PASSWORD: "..."            # instead of choosing one at the first visit
      # TZ: "Europe/Berlin"
      # DDD_ENCRYPTION_KEY: "AGE-SECRET-KEY-1..."
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - ddd-data:/data                 # everything DDD keeps: settings, work files and archives
      # - /mnt/nas/ddd:/backups        # optional: archives on a NAS or another drive
      # - /mnt/ssd/ddd:/staging        # optional: work files on a fast local disk
      # - /mnt/usb/ddd:/offsite        # optional: a second copy of every archive on another drive

volumes:
  ddd-data:
```

```bash
docker compose up -d
```

On boot, `/ddd serve` inspects its own container (found via `/proc/self/mountinfo`, falling back to its hostname) to auto-discover its own image and the host paths or Docker volumes mounted at `/data`, `/staging`, `/backups`, and `/offsite`. It passes exactly the mounts a job needs to its ephemeral sister workers and cleans up any orphaned `ddd-worker-*` containers, stale work files, or `.tmp` files.

---

## Storage Layout

One volume at `/data` is all DDD needs. Mount more folders to spread the work over your disks; DDD finds them by itself:

| Folder | Holds | Good place |
|---|---|---|
| `/data` | Jobs, settings, history, and indexes (`.ddd/`) | Local disk or SSD |
| `/staging` *(optional)* | Archives while they are written and checked, and database dumps | Fast local disk with room for your largest backup |
| `/backups` *(optional)* | Finished archives | NAS or large disk |
| `/offsite` *(optional)* | A second copy of every archive ([details](encryption-and-offsite.md#option-3-another-drive-offsite)) | USB disk or second NAS |

| You mount | Settings (`.ddd/`) | Work files | Archives |
|---|---|---|---|
| `/data` | `/data` | `/data/staging` | `/data/backups` |
| `/data` + `/backups` | `/data` | `/data/staging` | `/backups` |
| `/data` + `/staging` + `/backups` | `/data` | `/staging` | `/backups` |
| `/backups` only (as before v0.1.4) | `/backups` | `/backups` | `/backups` |
| `/staging` + `/backups` | `/backups` | `/staging` | `/backups` |

- **A NAS only ever gets finished archives.** DDD writes and checks each one in the work folder, then copies it over under a `.tmp` name, flushes it to disk, and gives it its real name last. It never replaces a file.
- **Each folder is watched on its own.** If `/backups` goes missing while `/data` is fine, the Web UI, jobs, and settings keep working; backups and restores are refused until the drive is back.
- **Copy of your settings:** With archives in a folder of their own, DDD keeps `ddd-config.json` (or `.json.age` with encryption) next to them, so that the drive alone is enough to rebuild. Without encryption, secrets are left out.
- DDD never backs up any of its own folders and never restores into them.
- `DDD_DATA_DIR`, `DDD_STAGING_DIR`, `DDD_BACKUP_DIR`, and `DDD_OFFSITE_DIR` override the detected folders. With only `DDD_BACKUP_DIR` set, everything stays in that one folder.

---

## Updating DDD

DDD never looks for updates by itself. New versions and their notes are on the [releases page](https://github.com/Sublegend/DDD/releases); `docker exec ddd /ddd version` shows yours.

Update while no backup or restore is running. With Compose:

```bash
docker compose pull
docker compose up -d
```

With `docker run`: `docker pull ghcr.io/sublegend/ddd:v0.1`, then `docker rm -f ddd`, and start it again with the same command as before.

- Backups, jobs, and settings live in the volumes or folders you mounted and stay. Do not remove them (`docker compose down -v` would).
- `v0.1` follows every `0.1.x` release. To stay on one version, use its full tag, such as `v0.1.1`.
- **Standalone binaries & verification:** Each GitHub Release also attaches static `ddd-linux-amd64` / `ddd-linux-arm64` binaries, `SHA256SUMS.txt`, and GitHub build provenance attestations. Verify checksums with `sha256sum -c --ignore-missing SHA256SUMS.txt`, or verify provenance with `gh attestation verify ddd-linux-amd64 -R Sublegend/DDD` (or `gh attestation verify oci://ghcr.io/sublegend/ddd:v0.1 -R Sublegend/DDD`).

### From v0.1.3 or Older: `/backups` or `/data`

**You don't have to change anything.** With only `/backups` mounted, DDD keeps everything there, exactly as before. To use the new layout, pick one:

- **Settings apart from the archives** (for backups on a NAS): keep `/backups` and add `- ddd-data:/data`. At the first start DDD copies its settings to `/data` and renames the old folder to `/backups/.ddd.migrated`. Archives stay where they are.
- **Everything in one place:** mount the same volume at `/data` instead (`- ddd-backups:/data`). DDD moves the archives into `/data/backups`, which takes no time or space, as they stay on the same disk.
- **From `/data` to a separate `/backups` later:** archives still in `/data/backups` are never moved without asking, because that can take hours. The Web UI shows how many there are and offers to move them (or `POST /api/storage/move-leftovers`).

To go back to an older version after the settings moved, stop DDD, rename `.ddd.migrated` to `.ddd`, and remove the `/data` mount. Jobs and settings you changed since are not in it.

---

## Security Defaults

- **Docker socket = root on the host.** By default, bind port `8080` to `127.0.0.1`.
- **Password at the first visit:** The web page asks for a new password (at least 8 characters) when it is first opened. Until then, DDD does nothing for anybody over the network; only `docker exec` works. DDD keeps a salted scrypt hash of it in `.ddd/login.json`. Change it under **Settings → Security & access**.
- **Forgot it?** `docker exec ddd /ddd password reset` forgets the password and logs everybody out. The next visit chooses a new one.
- **Password in the config:** `DDD_PASSWORD` or `DDD_PASSWORD_FILE` wins over the chosen one, and the page does not ask then.
- **Network exposure:** Choose a password before changing `127.0.0.1:8080:8080` to `8080:8080`. Whoever opens the page first chooses it, so set `DDD_PASSWORD` before the first start on a server that the internet can reach. Logins use `HttpOnly; SameSite=Strict` HMAC-SHA256 cookies with Origin/Host CSRF protection. For automation, set `DDD_API_TOKEN`.
- **Updating from v0.1.4 or older:** A DDD that ran without a password keeps working without one, and reminds you to choose one.
- **Host allowlist without a password:** While there is no password, DDD only answers to IP addresses and local names (`localhost`, `nas`, `nas.local`, …). Add other hostnames via `DDD_ALLOWED_HOSTS`.
- **Rate limiting:** Login attempts and invalid Bearer tokens are rate-limited per client IP (`429` after 20 invalid tokens within a minute). Behind a reverse proxy, all users share the proxy's address. Generate long random tokens (`openssl rand -hex 32`).

---

## Network Drive Mount Guard

If `/backups` (or `/data`, `/staging`, `/offsite`) is a bind mount to a NAS or external drive, a missing mount can otherwise silently fill the host's root disk:

- DDD creates a marker file `.ddd-mount-ok` in each mounted folder and refuses to write to a folder whose marker disappears. The dashboard and `/api/health` (`backups_ok: false`) report the missing mount immediately.
- **Fresh container protection:** A brand-new container does not remember the previous container's folders. Set `DDD_REQUIRE_MOUNT_MARKER=1` so even a newly created DDD container refuses to write if the drive is unmounted at startup. DDD then only marks a folder itself when it can see that it is the right one: a Docker volume, a mounted network drive, or the top folder of a drive. For any other folder, such as `/mnt/usb/ddd`, create the marker once while the drive is mounted (`touch /mnt/usb/ddd/.ddd-mount-ok`). DDD goes on without a restart.
- If a drive is unmounted *while* DDD is running, DDD itself still sees the old mount namespace while worker backups fail with an explanation — remount the drive and restart DDD.

### Windows Docker Desktop + NAS (SMB/CIFS)

A drive letter mapped to a NAS share (such as `D:\`) does not work as a bind mount (`D:\backups:/backups`). Windows maps it only for your login session, while Docker runs inside the WSL2 virtual machine, which cannot see it — the mount fails or DDD gets an empty folder that isn't on the NAS. Let Docker connect to the share itself through a named CIFS volume:

```yaml
services:
  ddd:
    environment:
      DDD_REQUIRE_MOUNT_MARKER: "1" # refuse to write unless the NAS is really there
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - ddd-data:/data
      - ddd-nas:/backups

volumes:
  ddd-data:
  ddd-nas:
    driver: local
    driver_opts:
      type: cifs
      device: "//192.168.1.10/backups/ddd" # network address, not the drive letter; the folder must exist
      o: "username=ddd,password=change-me,vers=3.0,uid=0,gid=0"
```

- DDD places its markers in both volumes itself. Docker does not start DDD while the NAS cannot be reached.
- DDD auto-discovers the volume mounted at `/backups` and passes it to its sister workers, so `DDD_BACKUP_SOURCE` isn't needed.
- Docker keeps a volume's options once it is created. To change the address or password, remove the DDD container and the volume (`docker volume rm`), then start again; files on the NAS are not touched.

---

## Embedded Web UI

Zero Node/npm build pipeline and zero external CDN assets — embedded directly inside `/ddd`.

All four tabs share one layout: each opens as a full table or overview, and selecting an item collapses the list into a left rail beside a centered inspector or editor pane. Secondary flows open in an optional third-layer drawer — such as **Restore** or **Restore files** from **Backups**, target **Backup settings** from **Jobs** or a stack service in **Docker**, and **Browse offsite** or **Change password** from **Settings**. On phones, panes and drawers open as slide-over panels.

A progress banner stays pinned at the top across all tabs whenever jobs are running or waiting. It reports live sub-step progress — real percentages for checking, bundling, and moving (as well as offsite pulls, unpacking, and leftover moves) and live byte counts during file copies and database dumps — with an expandable queue of other running or waiting jobs and per-job **Cancel**.

1. **Docker** — Live list of collapsible Compose stacks and standalone containers sorted by name, with search, `All | Running | Stopped` state filters, job membership, mount counts, database and last-backup status, one-click quick backup (bolt icon), and a centered pane toggling between **Back up** (presets, service/mount selection, quiesce and image options) and **Settings** (per-stack/per-container defaults, job membership, mount/pattern exclusions, and pre/post hooks).
2. **Backups** — Archive catalog grouped by container or stack (clicking a row opens the latest backup; the chevron, name, or count folds and unfolds older ones), filterable by job and sortable by age or size, with SHA-256 verification status, upload/unpack, **Browse offsite**, streaming download, delete, a centered inspector for the file tree (search, single-file download, **Restore files** drawer) and Golden Record / stack manifest, and the **Restore** drawer (boot safe clone, export compose & data, or restore in place with pre-flight conflict checks).
3. **Jobs** — Backup schedules using intervals (`1h`, `6h`, `24h`, `7d`, or custom intervals like `30m`) or 5-field cron (`0 3 * * *`), full or incremental mode, retention rules (keep last N or GFS daily/weekly/monthly/yearly), target selection (`All containers` or `Selected`) with quick access to each target's **Backup settings** drawer and media/cache skip prompts, retries, heartbeat URLs, pause/resume, and **Run now** (stored atomically in `/data/.ddd/`).
4. **Settings** — Organized into four groups — **Storage & offsite** (disk space, offsite copies, **Browse offsite**, config export/import), **Backups & alerts** (compression, CPU priority, default retention, notifications, periodic checksum verification & restore drills), **Security & access** (password & **Change password**, access tokens, encryption), and **System & activity** (versions and limits, recent jobs, audit log) — with a **Groups | All** toggle to browse by group or show all settings on one page.

---

## Environment Variables Reference

| Variable | Default | Description |
|---|---|---|
| `DDD_PORT` | `8080` | HTTP, Web UI, metrics, and MCP listen port |
| `DDD_DATA_DIR` | *(auto)* | Folder for `.ddd/` state: `/data` if mounted, else the backup folder |
| `DDD_STAGING_DIR` | *(auto)* | Folder for work files: `/staging` if mounted, else `/data/staging`, else the backup folder |
| `DDD_BACKUP_DIR` | *(auto)* | Folder for archives: `/backups` if mounted, else `/data/backups`. Set alone, it holds everything |
| `DDD_OFFSITE_DIR` | *(auto)* | Folder on another drive for a second copy of every archive: `/offsite` if mounted |
| `DOCKER_SOCK` | `/var/run/docker.sock` | Docker Engine Unix socket path |
| `DDD_PASSWORD` | *(unset)* | Password of the web page. Unset, somebody chooses it at the first visit |
| `DDD_PASSWORD_FILE` | *(unset)* | Read that password from a file (e.g., a Docker secret) |
| `DDD_AUTH` | *(unset)* | `off` turns the login off: everybody who can reach the port controls Docker on this computer. Only for a DDD behind a login of its own, such as a proxy. Ignored while a password or token is set |
| `DDD_API_TOKEN` | *(unset)* | Optional full-access Bearer token for REST API and `/mcp` |
| `DDD_READONLY_TOKEN` | *(unset)* | Optional read-only Bearer token (`403` on mutating REST/MCP calls; also ideal for `/metrics`) |
| `DDD_ALLOWED_HOSTS` | *(unset)* | Comma-separated hostnames allowed while there is no password |
| `DDD_REQUIRE_MOUNT_MARKER` | *(unset)* | Set to `1` on network drives so a new container does not take the empty folder below an unmounted drive for the right one: DDD only writes while `.ddd-mount-ok` exists in each mounted folder |
| `DDD_ENCRYPTION_KEY` | *(unset)* | `age` secret key (`AGE-SECRET-KEY-1…`) from `docker run --rm ghcr.io/sublegend/ddd:v0.1 keygen` or `age-keygen`. Multi-line: first key encrypts, all keys decrypt |
| `DDD_ENCRYPTION_PASSPHRASE` | *(unset)* | Encrypt/decrypt with a passphrase when no key is set; alongside a key it only decrypts |
| `DDD_ENCRYPTION_KEY_FILE`, `DDD_ENCRYPTION_PASSPHRASE_FILE` | *(unset)* | Read the key or passphrase from a file (e.g., a Docker secret) |
| `DDD_S3_BUCKET` | *(unset)* | S3-compatible bucket name for offsite copies |
| `DDD_S3_ENDPOINT` | AWS | S3 endpoint URL (e.g., `https://s3.eu-central-003.backblazeb2.com` or `http://nas.local:9000`) |
| `DDD_S3_REGION` | *(from endpoint)* | Required only when the endpoint URL does not name a region |
| `DDD_S3_PREFIX` | `ddd/` | Folder prefix inside the bucket — give each host its own (`/` uses bucket root) |
| `DDD_S3_ACCESS_KEY`, `DDD_S3_SECRET_KEY` | *(unset)* | S3 credentials (append `_FILE` to read from a file / Docker secret) |
| `DDD_WEBDAV_URL` | *(unset)* | WebDAV folder URL for offsite copies (alternative to S3); DDD creates the folder if missing |
| `DDD_WEBDAV_USER`, `DDD_WEBDAV_PASSWORD` | *(unset)* | WebDAV Basic auth credentials (append `_FILE` to read from a file / Docker secret) |
| `DDD_CA_FILE` | *(unset)* | Path inside the container to a PEM file with custom CA certificates for self-hosted `https://` servers (Mozilla's CA bundle is built in) |
| `TZ` | `UTC` | Time zone for cron schedules (e.g., `Europe/Berlin`, or a POSIX rule such as `CET-1CEST,M3.5.0,M10.5.0/3`) |
| `DDD_UMASK` | `077` | Octal umask for new files (`077` = owner only; `022` = world-readable) |
| `DDD_WORKER_MEM_LIMIT` | `512m` | Memory cap applied to spawned sister worker containers |
| `DDD_THREADS` | *(4 compress, 8 I/O)* | Optional thread cap (`1`–`32`) per worker for parallel gzip compression, read-ahead, and size scans |
| `DDD_STACK_WORKERS` | *(1 / 2 / 3 by load)* | Optional override (`1`–`8`) for how many services in a stack back up concurrently (defaults: `1` Gentle, `2` Auto, `3` Fast) |
| `DDD_WORKER_IMAGE` | *(auto-discovered)* | Override the image used for sister worker containers |
| `DDD_DATA_SOURCE`, `DDD_STAGING_SOURCE`, `DDD_BACKUP_SOURCE` | *(auto-discovered)* | Override the host path or Docker volume name of each folder that sister workers mount |

---

[← Previous: Why DDD & How It Compares](why-ddd.md) · [All Docs](README.md) · [Next: Backups, Databases & Hooks →](backups.md)
