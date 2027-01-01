[← Back to README](../README.md) · [All Docs](README.md)

# Known Limits & Caveats

DDD aims to be transparent about what has been tested and where hard boundaries exist.

## Pre-Alpha Compiler & TLS

- **Blood `0.0.30` is early pre-alpha:** DDD is written in pure [Blood](https://github.com/anomalyco/blood) (`0.0.30`), an early pre-alpha language/compiler with no backward-compatibility guarantee before 1.0 and known ownership-checker gaps; it has not yet been certified or independently audited.
- **Cryptography & outbound `https://`:** Blood's cryptography and outbound `tls` package are unaudited. Outbound `https://` requires **TLS 1.3**, and HTTP redirects are not followed.

## Filesystem, Mounts & Platforms

- **Metadata limits:** Hard links are stored as separate files. Extended attributes (xattrs), POSIX ACLs, and sparse file holes are not preserved.
- **Container writable layer:** Files written inside a container *outside* its mounted volumes or bind mounts are not included in backups.
- **Excluded files on restore:** Restoring in place replaces files inside a volume/folder while preserving files that the backup intentionally excluded. `.gitignore` negation patterns (`!`) are not supported.
- **File names that are not valid UTF-8:** Cannot be stored; the backup counts them as missed. Inside an excluded folder they survive an in-place restore, unless the backup also has files for that same folder, or they lie directly in the top level of the volume or folder. Such a restore is refused and the old contents stay.
- **Folders that ignore upper and lower case (Windows, macOS, FAT):** Cannot hold both `Makefile` and `makefile`, nor both a folder `App` and a folder `app`. A restore that meets such a pair, or an old file spelled another way that it does not replace as a whole, stops with an error; restore into a Docker volume instead.
- **System folders:** Host paths belonging to the OS or Docker (`/`, `/proc`, `/sys`, `/dev`, `/run`, `/lib/modules`, Docker's own data directory, and DDD's own `/data`, `/staging`, `/backups`, and `/offsite`) are never copied. Restores never write into system folders (such as `/etc`), Docker data, DDD's own folders, or hidden directories / `bin` under `/root` — even through host symlinks.
- **Docker Desktop on Windows:** Only Windows drives and Docker volumes persist across restarts; DDD refuses to restore into ephemeral Linux-VM paths. Database data directories from Linux hosts are placed into Docker volumes on Windows so database servers start cleanly.
- **Free space on Docker Desktop:** Docker keeps its volumes in one file on a drive of the computer and reports what that file *may* grow to (often 1 TB) as free. On Windows, DDD asks the drive itself through a short-lived helper that sees the drives read-only, and refuses or stops backups and restores when less than 512 MB are left there. On a Mac, with the Hyper-V backend, or with Docker inside your own WSL distribution, DDD cannot find out and shows the free space as unknown.
- **64-bit ARM (`linux/arm64`):** Backup, encryption, and PostgreSQL restore were verified under emulation, not yet on physical ARM hardware (such as a Raspberry Pi 4/5). 32-bit ARM is not supported.
- **Memory on large file trees:** Full backups use constant RAM, whereas restores and incremental backups keep ~0.5 KiB per file in memory. Above ~800,000 files in a single container, increase `DDD_WORKER_MEM_LIMIT`.

## Databases & Images

- **Tested SQL versions:** MySQL `8.0` / `8.4` and MariaDB `10.11` / `11` have been tested (users, views, routines, triggers, events — both dump and file restore) alongside PostgreSQL. Other MySQL/MariaDB versions are untested.
- **Unrecognized databases:** Databases DDD does not recognize are copied live unless SQLite files are detected; set **Pause** or **Stop** explicitly for them.
- **Shared SQLite files:** Only the container being backed up is paused; if another container writes to the same SQLite file concurrently, that copy may still be inconsistent.
- **Database version check:** Requires images whose tags or metadata expose a version (as official images do).
- **Single-file database restore:** Individual files of PostgreSQL, MySQL, MariaDB, or MongoDB cannot be put back into a live database directory (they can still be extracted to another folder).
- **Two databases in one volume:** If two database services of a stack keep their data in the same volume or folder and both are rebuilt from dumps, DDD refuses the restore. Use `db_source: "files"` (`--db files`) instead.
- **Saved images:** Saving an image increases each archive by the image's size (shared once inside a stack bundle). Private registries require `-v ~/.docker/config.json:/root/.docker/config.json:ro` after `docker login`; OS keychain `credsStore` entries are not readable from `config.json`.

## Backups, Retention & Time Zones

- **No block-level deduplication:** Incremental backups are file-level, and stack bundles keep each service's archive self-contained. DDD is built for Docker app stacks, configs, and databases — for 500 GB media libraries or deep retention of large mutating binary blobs, pair it with a block-deduplicating tool such as Restic or Kopia.
- **Incremental dependencies:** An incremental archive (`name_T2~T1.tar.gz`) cannot be restored without its base full archive (`name_T1.tar.gz`). Copy both when moving hosts manually, or use **Download**, which packs them into one file.
- **Retention scope:** Job retention rules only prune archives created by that same job; manual backups and older pre-job archives stay until you delete them. Archives dated more than a day in the future (from a wrong clock) also stay until that date has passed. Nothing is pruned while a restore or restore drill is running.
- **Shared stack volumes:** Copied once per referencing service in a stack bundle so any individual service can be restored standalone; unpacked only once on full-stack restore.
- **Time zone rules:** Built-in tzdata reflects 2026 rules (custom POSIX `TZ` strings also work; Morocco/Western Sahara Ramadan shifts are omitted).
- **Notification retries:** Queued notification/heartbeat retries in memory are lost on container restart.
- **Mount guard on fresh containers:** A new container has no memory of the previous backup folder; set `DDD_REQUIRE_MOUNT_MARKER=1` on network drives so an unmounted drive is caught immediately.

## Restore & Recovery

- **In-place container removal:** In-place restore requires the old container to be removed first — DDD does not delete it automatically.
- **Disk space during stack rollback:** Replacing an existing stack holds old and new data for all services simultaneously until commit. If disk space is limited, use `--if-one-fails keep` to restore services one by one. (On Docker older than v26, failed dump loads into an existing database volume do not roll back automatically.)
- **Interrupted restores:** If DDD stops mid-restore, it rolls back or completes the restore on next startup, or within minutes while it is running; if a running container still uses the files, DDD logs which container to stop. If a container has used the volumes or folders since then, or their drive is not mounted, DDD changes nothing: it keeps both the older and the newer files, and the log says how to choose.
- **Custom volume drivers:** Restored as ordinary Docker volumes unless you pre-create the custom volume beforehand (DDD prints the scrubbed `docker volume create` command).
- **Sandbox clones:** Host bind mounts and CIFS/NFS network drives become ordinary Docker volumes (unless you specify a folder), and MAC addresses are freshly assigned. (For stopped containers, Docker does not expose MAC addresses during backup.)
- **Browsing large archives:** Opening an archive's file tree for the first time scans the whole archive (then caches the listing under `.ddd/browse/`), and downloading a single file briefly requires temp space in the work folder.

## Storage Folders

- **Room for work files:** The work folder needs space for the largest archive, and for a stack its whole bundle. If it is on another disk than the archives, both need that space.
- **Changed drives while running:** A drive mounted again after DDD started may need a restart of DDD before its container sees it.
- **One-way settings move:** When `/data` is added next to an older `/backups`, the old settings stay as `/backups/.ddd.migrated` and are not kept up to date. An older DDD version ignores `/data`.
- **Settings copy:** `ddd-config.json[.age]` next to the archives is written by the running server a few seconds after a change, and only when archives have a folder of their own.
- **Restored files:** Single files you put back are unpacked next to their destination, not in the work folder, so that they can take their place at once.

## Offsite Storage

- **S3 testing status:** End-to-end backup + bring-back is tested with **MinIO**. AWS S3, Backblaze B2, and Wasabi completed TLS handshakes without full storage tests; Cloudflare R2 is untested. Test a full upload and bring-back before relying on any provider.
- **WebDAV testing status:** Tested with **Apache 2.4** (`https://`) and **Nextcloud 35** (`http://`). Hetzner Storage Box, Synology, and others are untested. Only HTTP Basic auth is supported (not Digest). Interrupted WebDAV uploads restart from zero, and reverse proxies may reject large uploads.
- **Another drive (`/offsite`):** Copies restart from zero when interrupted. DDD checks that the folder is not one of its own, but cannot tell whether it is on another physical disk. A drive that is always connected does not protect against theft, fire, or ransomware.
- **Uploads:** Run one at a time with no bandwidth cap. Offsite config snapshots accumulate until pruned (keeping the newest 50 made by this DDD when **Mirror local retention** is enabled; snapshots uploaded by v0.1.2 and older are never pruned). Archives deleted by external bucket rules will be re-uploaded while they still exist locally. If DDD is killed in the moment between finishing a backup of a local-only job and recording it, that one archive is treated like a manual backup and is copied offsite.
- **No SFTP:** Not supported (Blood has no SSH library yet).

## Security & Concurrency

- **Docker socket:** Grants root-equivalent host control. Protect DDD with a password / tokens and avoid exposing it to untrusted networks.
- **Unencrypted archives & temp files:** Without encryption, archives contain container environment variables unless `--no-secrets` is used (which scrubs recognizable secrets best-effort). During a backup, temp dumps/images/settings briefly exist unencrypted in the work folder (`/staging`, `/data/staging`, or `/backups`), browse indexes in `.ddd/` are unencrypted, and archive/container filenames remain visible. Use disk encryption if the host disk is untrusted.
- **Integrity vs authenticity:** Checksums detect corruption, not forgery by someone who can write to `/backups`. Encryption detects tampering, though anyone with the public key can craft new archives.
- **Concurrency limits:** Restores run one at a time (restore drills do not block them). Up to 6 simultaneous uploads/downloads are allowed; stalled uploads delivering under 64 KiB/min are dropped.
- **Rate limiting:** Applied per source IP (20 invalid tokens/min triggers a 1-minute cooldown). Behind a reverse proxy, all clients share the proxy's IP.

---

[← Previous: Monitoring, Checks & Metrics](monitoring.md) · [All Docs](README.md) · [Next: Architecture & Building from Source →](building.md)
