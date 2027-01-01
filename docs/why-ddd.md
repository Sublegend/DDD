[← Back to README](../README.md) · [All Docs](README.md)

# Why DDD & How It Compares

Most Docker backup tools back up **files and volumes** and assume you will keep your `docker-compose.yml`, `.env`, container images, database dump scripts, and restore steps working yourself.

**DDD treats a running Docker application or Compose stack as a single, transactional unit** — from zero-config discovery and database-safe capture through verification, automated boot drills, and crash-safe restore (including onto a brand-new host).

---

## Where DDD Fits in the Ecosystem

Different backup tools solve different problems well. Knowing the boundary makes it easier to pick the right one — or pair them:

| Tool | Primary Model | Best At | Where DDD Differs |
|---|---|---|---|
| **Restic + Backrest / Kopia / Borgmatic** | Deduplicating filesystem vaults | Deep retention of large, changing file trees and 40+ cloud backends | DDD doesn't do block dedup; instead it understands Compose stacks, databases, images, networks, and full stack reconstruction with zero scripts. |
| **`offen/docker-volume-backup`** | Headless per-container cron archiver | Lightweight label-driven volume tarballs in Compose | DDD requires no container labels and adds a Web UI, database dump/SQLite awareness, pre-flight checks, and a full transactional restore engine. |
| **Proxmox Backup Server** | Hypervisor VM / LXC backups | Whole-VM disaster recovery on Proxmox | DDD works on any Docker host without hypervisor lock-in, supports single-stack and single-file restores, and relocates apps across folders or OSes. |
| **DDD** | **Docker application & stack DR appliance** | Self-verifying backup, boot drills, and guided restore of Docker stacks | Focused on containers, configs, and databases — not 500 GB media vaults. |

---

## Six Areas Where DDD Takes a Different Approach

### 1. The Golden Record (Not Just Volume Bytes)
Every backup captures a **Golden Record** (`golden_record.json`) alongside your volumes, bind mounts, Compose files, and `.env`: container networks and aliases, ports, limits, sysctls, security options, labels, exact database server version, and image fingerprints. That unlocks three things volume-only tools cannot do:
- **Reconstruct from nothing:** Generate a clean, downloadable `docker-compose.yml` + `.env` (Mode A) or recreate the full container/stack directly (Mode B) on an empty machine.
- **Database major-version mismatch protection:** On a host with a newer major database image, DDD pulls the exact recorded image digest (under its own tag) or automatically falls back to loading the logical dump into the newer version instead of letting the database crash on boot. See [Database & Image Version Matching](restore.md#database--image-version-matching).
- **Deleted or locally built image preservation:** In default `Auto` mode, DDD detects images that cannot be pulled from a registry (custom local builds or withdrawn tags) and bundles them inside the archive (deduplicated once per stack), while storing only digests for public images. See [Saving Container Images](backups.md#saving-container-images).

### 2. Transactional, Crash-Safe Restore & Relocation
Backup is the easy half; getting a multi-container stack cleanly back online under stress is where most workflows break.
- **Pre-flight safety checks:** Before touching live Docker state, DDD checks name and port collisions, running-container protection, missing networks, OS/architecture mismatches, CIFS/NFS share reachability, and refuses unsafe host paths or symlink escapes.
- **All-or-nothing stack rollback across crashes:** When replacing an existing stack in place, DDD holds old volume and folder data aside until *every* service unpacks, loads its database dump, and creates its container. If any service fails — or DDD loses power mid-restore — the entire stack rolls back cleanly on next startup.
- **Whole-app relocation & cross-OS moves:** Move a stack to a new directory or host with `--app-folder` (even Linux → Docker Desktop on Windows, blocking ephemeral Linux-VM paths and flagging hardcoded Compose paths).
- **Live surgical file restore:** Browse or search inside encrypted, incremental, or stack archives and put individual files back into a running container without stopping it. See [Guided Restore & Moving Hosts](restore.md).

### 3. Zero-Config, App-Aware Quiescing & Crash-Safe Hooks
No per-container labels or sidecar `pg_dump` scripts to maintain:
- **Live database dumps** for PostgreSQL, MySQL, and MariaDB using the engine's own tools (plus raw data files as fallback; a failed dump fails the backup loudly).
- **Automatic SQLite detection:** Scans mounts for SQLite file headers (Vaultwarden, Sonarr, Home Assistant, etc.), pauses the container *only* for the brief SQLite copy, and resumes for the rest.
- **Redis & non-dumpable engines:** Runs `SAVE` + pause for Redis so memory-only instances aren't wiped by a stop, and clean stop/copy/start for engines like MongoDB, InfluxDB, or Elasticsearch.
- **Persisted post-hook recovery:** Custom pre/post hooks (such as Nextcloud `maintenance:mode --on` / `--off`) track pending post-hooks on disk (`.ddd/hooks/`). If DDD is killed mid-backup, the post-hook still runs on restart so your app isn't left stuck in maintenance mode. See [Backups, Databases & Hooks](backups.md).

### 4. Built-In Verification & Automated Isolated Restore Drills
An unread archive is a hope, not a backup:
- **Immediate read-back SHA-256 verification** on every backup before it counts as good, plus monthly background scrubbing for bit rot.
- **Scheduled sandbox restore drills:** Periodically restores the latest backup of each container and stack into an isolated sandbox (no published ports, stripped host privileges/devices, no host bind mounts, and **no outbound internet by default** so a test copy can't send duplicate emails or poll production APIs), loads the database dump, confirms the container stays running/healthy, and tears everything down. See [Monitoring, Checks & Metrics](monitoring.md).

### 5. Zero-Lock-In Format & Host-Failure Safeguards
- **Standard `.tar.gz` + `age`:** No proprietary chunk repository. If you stop using DDD tomorrow, `age -d` and `tar xz` recover your data, database dumps, and Compose files with standard tools. See [Decrypting Without DDD](encryption-and-offsite.md#decrypting-without-ddd).
- **Append-only S3 & Object Lock:** Offsite backups work with least-privilege keys (`s3:ListBucket`, `s3:PutObject`, `s3:GetObject` — no delete permission on the host) and automatically upload encrypted snapshots of DDD's own jobs and settings for bare-metal rebuilds.
- **Mount-guard protection:** Refuses to write to an unmounted NAS or external drive (`.ddd-mount-ok`) instead of silently filling the host's root disk.

### 6. Native AI Agent & MCP Interface
Built into the same `FROM scratch` binary with no Node sidecar:
- **MCP JSON-RPC 2.0** over Streamable HTTP (`POST /mcp`) and stdio (`/ddd mcp`), plus `GET /llms.txt`.
- **21 safety-tiered tools** (read-only, non-destructive, and `confirm: true` destructive), secret-redacting `DDD_READONLY_TOKEN` access, synchronous `?wait=true` REST endpoints, and a full `audit.jsonl` trail. See [CLI, REST API & MCP](cli-and-mcp.md).

---

## Built Around 2 a.m. Failure Modes

Many of DDD's smaller safeguards exist specifically for things that go wrong when a box actually dies:

- **Killed mid-backup?** Pending post-hooks still fire on restart, paused containers are unpaused, and partial `.tmp` files are cleaned up.
- **Power cut mid-stack-restore?** Staged restores roll back or finish cleanly on next startup instead of leaving half-migrated volumes.
- **Docker Hub deleted an old image?** Unpullable images were already bundled inside the archive.
- **New host has Postgres 17 instead of 15?** DDD pulls the exact recorded digest or loads the logical dump into the newer server automatically.
- **NAS unmounted overnight?** The mount guard blocks writes and flips `/api/health` and `/metrics` red instead of filling `/`.
- **Testing restores in production?** Automated drills strip privileges, ports, and outbound internet so clones can't interfere with live services.

---

## Where DDD Is *Not* Trying to Win

Being explicit about trade-offs helps you combine DDD with the right complementary tools:

- **Block-level deduplication & giant media vaults:** DDD uses file-level incrementals and keeps each service's archive self-contained inside stack bundles. For 500 GB media libraries or deep retention of large mutating binary blobs, **Restic/Backrest** or **Kopia** are far more storage-efficient.
- **Cloud backend breadth:** DDD supports local storage, mounted drives, S3-compatible buckets, and WebDAV only (no SFTP or rclone's 40+ providers).
- **Production maturity & audited TLS:** DDD is `v0.1` written in early pre-alpha Blood (`0.0.30`) with an unaudited TLS 1.3 implementation. Restic, Borg, and Kopia have years of production mileage and audited crypto/TLS stacks. See [Known Limits & Caveats](known-limits.md).

---

[All Docs](README.md) · [Next: Getting Started & Configuration →](getting-started.md)
