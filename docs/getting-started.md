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
  -v ddd-backups:/backups \
  ghcr.io/sublegend/ddd:v0.1
```

Open **`http://localhost:8080`** — all running containers and Compose stacks appear immediately.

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
      - "127.0.0.1:8080:8080" # localhost only; set DDD_PASSWORD before exposing to your network
    environment:
      DDD_PORT: "8080"
      # DDD_PASSWORD: "change-me-to-a-strong-password"
      # TZ: "Europe/Berlin"
      # DDD_ENCRYPTION_KEY: "AGE-SECRET-KEY-1..."
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - ddd-backups:/backups

volumes:
  ddd-backups:
```

```bash
docker compose up -d
```

On boot, `/ddd serve` inspects its own container (found via `/proc/self/mountinfo`, falling back to its hostname) to auto-discover its own image and the host path or Docker volume mounted at `/backups`. It passes that exact mount to ephemeral sister workers automatically and cleans up any orphaned `ddd-worker-*` containers or stale `.tmp` files.

---

## Updating DDD

DDD never looks for updates by itself. New versions and their notes are on the [releases page](https://github.com/Sublegend/DDD/releases); `docker exec ddd /ddd version` shows yours.

Update while no backup or restore is running. With Compose:

```bash
docker compose pull
docker compose up -d
```

With `docker run`: `docker pull ghcr.io/sublegend/ddd:v0.1`, then `docker rm -f ddd`, and start it again with the same command as before.

- Backups, jobs, and settings live in the `/backups` volume or folder and stay. Do not remove it (`docker compose down -v` would).
- `v0.1` follows every `0.1.x` release. To stay on one version, use its full tag, such as `v0.1.1`.
- **Standalone binaries & verification:** Each GitHub Release also attaches static `ddd-linux-amd64` / `ddd-linux-arm64` binaries, `SHA256SUMS.txt`, and GitHub build provenance attestations. Verify checksums with `sha256sum -c --ignore-missing SHA256SUMS.txt`, or verify provenance with `gh attestation verify ddd-linux-amd64 -R Sublegend/DDD` (or `gh attestation verify oci://ghcr.io/sublegend/ddd:v0.1 -R Sublegend/DDD`).

---

## Security Defaults

- **Docker socket = root on the host.** By default, bind port `8080` to `127.0.0.1`.
- **Network exposure:** Before changing `127.0.0.1:8080:8080` to `8080:8080` (or placing DDD behind a reverse proxy), set `DDD_PASSWORD` (for browser login with `HttpOnly; SameSite=Strict` HMAC-SHA256 cookies + Origin/Host CSRF protection) and/or `DDD_API_TOKEN` for automation.
- **Host allowlist without a password:** When `DDD_PASSWORD` is unset, DDD only answers to IP addresses and local names (`localhost`, `nas`, `nas.local`, …). Add other hostnames via `DDD_ALLOWED_HOSTS`.
- **Rate limiting:** Login attempts and invalid Bearer tokens are rate-limited per client IP (`429` after 20 invalid tokens within a minute). Behind a reverse proxy, all users share the proxy's address. Generate long random tokens (`openssl rand -hex 32`).

---

## Network Drive Mount Guard

If `/backups` is a bind mount to a NAS or external drive, a missing mount can otherwise silently fill the host's root disk:

- DDD creates a marker file `.ddd-mount-ok` in `/backups` and refuses to write backups or state if that marker disappears. The dashboard and `/api/health` (`backups_ok: false`) report the missing mount immediately.
- **Fresh container protection:** A brand-new container does not remember the previous container's backup folder. Set `DDD_REQUIRE_MOUNT_MARKER=1` and create the marker once on the mounted drive (`touch /mnt/nas/backups/.ddd-mount-ok`) so even a newly created DDD container refuses to write if the drive is unmounted at startup.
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
      - ddd-nas:/backups

volumes:
  ddd-nas:
    driver: local
    driver_opts:
      type: cifs
      device: "//192.168.1.10/backups/ddd" # network address, not the drive letter; the folder must exist
      o: "username=ddd,password=change-me,vers=3.0,uid=0,gid=0"
```

- Create the marker once in that NAS folder, e.g. in PowerShell: `New-Item \\192.168.1.10\backups\ddd\.ddd-mount-ok`. Until it exists, DDD writes no backups and reports the missing mount.
- DDD auto-discovers the volume mounted at `/backups` and passes it to its sister workers, so `DDD_BACKUP_SOURCE` isn't needed.
- Docker keeps a volume's options once it is created. To change the address or password, remove the DDD container and the volume (`docker volume rm`), then start again; files on the NAS are not touched.

---

## Embedded Web UI (5 Views)

Zero Node/npm build pipeline and zero external CDN assets — embedded directly inside `/ddd`:

1. **Stacks & Containers** — Live list sorted by name, collapsible Compose stacks, search and state filters, database/volume/last-backup badges, quiesce mode selector, per-container settings, and one-click **Backup Now** / **Backup Full Stack**.
2. **Backups** — Archive catalog grouped by the job that created each archive and sortable by size and age, with SHA-256 verification badges, Golden Record & file-tree inspector (search, single-file download, targeted restore), streaming download, delete, and **Restore** launcher.
3. **Restore Wizard** — Step-by-step **Inspect → Pre-Flight → Mode A / Mode B → Live Output** with downloadable `docker-compose.yml` and `.env`.
4. **Jobs** — Backup schedules using intervals (`30m`, `6h`, `24h`, `7d`) or 5-field cron (`0 3 * * *`), retention rules (keep newest N or GFS daily/weekly/monthly/yearly), folder exclusions, next run, last good backup, pause, and edit (stored atomically in `/backups/.ddd/`).
5. **Settings** — Notifications, load profile (Gentle / Auto / Fast), regular checks & restore drills, offsite storage status, move/rebuild config export/import, disk usage, live memory metrics, and job history.

---

## Environment Variables Reference

| Variable | Default | Description |
|---|---|---|
| `DDD_PORT` | `8080` | HTTP, Web UI, metrics, and MCP listen port |
| `DDD_BACKUP_DIR` | `/backups` | Directory where archives and `.ddd/` state are stored |
| `DOCKER_SOCK` | `/var/run/docker.sock` | Docker Engine Unix socket path |
| `DDD_PASSWORD` | *(unset)* | Optional browser login password (`HttpOnly; SameSite=Strict` cookie + CSRF + rate limit) |
| `DDD_API_TOKEN` | *(unset)* | Optional full-access Bearer token for REST API and `/mcp` |
| `DDD_READONLY_TOKEN` | *(unset)* | Optional read-only Bearer token (`403` on mutating REST/MCP calls; also ideal for `/metrics`) |
| `DDD_ALLOWED_HOSTS` | *(unset)* | Comma-separated hostnames allowed when running without `DDD_PASSWORD` |
| `DDD_REQUIRE_MOUNT_MARKER` | *(unset)* | Set to `1` on network drives so DDD only writes while `.ddd-mount-ok` exists in `/backups` |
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
| `DDD_BACKUP_SOURCE` | *(auto-discovered)* | Override the host path or Docker volume name mounted at `/backups` in sister workers |

---

[← Previous: Why DDD & How It Compares](why-ddd.md) · [All Docs](README.md) · [Next: Backups, Databases & Hooks →](backups.md)
