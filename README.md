<div align="center">

<br />

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/logo-light.svg" />
  <img alt="DDD" src="docs/assets/logo-dark.svg" width="260" />
</picture>

<br />

**Backup & disaster recovery for Docker.**

[Quickstart](#quickstart) · [Why DDD](#why-ddd) · [Demos](#demos) · [Features](#features) · [Benchmarks](#benchmarks) · [Documentation](#documentation)

<br />

![Image Size](docs/assets/badge-image.svg)
![Language](docs/assets/badge-language.svg)
![Platforms](docs/assets/badge-platform.svg)
![License](docs/assets/badge-license.svg)

Single `7.16 MiB` `FROM scratch` container (`~3.4 MiB` compressed) written in pure [Blood](https://github.com/anomalyco/blood) (`0.0.30`) — full **Backup → Verify → Guided Restore** with an embedded Web UI, CLI, Prometheus metrics, and MCP server.

</div>

<br />

https://github.com/user-attachments/assets/7a6d35f2-3f82-49a8-a003-7c876d978066

<br />

> I started working on DDD last year to explore AI development and build a tailored backup tool that made backing up and restoring my Docker apps frictionless, with a few (at least to me) novel ideas. The first version was written in Python - it worked, but it was clunky. Once Blood dropped, I threw my agent at it to see what would happen. It built a tiny app that did everything Python did, only better. It feels right.
>
> I don't run many applications in Docker anymore, so I won't be keeping up with this much. This is AI-driven development, so use it cautiously - *though if AI built your Docker stack anyway, you probably won't have a problem with this*. If it finds a place in your workflow, don't hesitate to contribute or fork it.
>
> **Reliable?** Probably not. **Blood?** All of it.

> [!WARNING]
> **Blood Pre-Alpha Notice:** DDD `v0.1` is written in [Blood](https://github.com/anomalyco/blood) (`0.0.30`), an **early pre-alpha** language/compiler that is **not yet certified or production-hardened** (its cryptography and outbound `tls` are unaudited). Test your restores, keep your `age` key off-host, and do not rely on DDD as your sole backup without independent verification.

> [!TIP]
> **Setting it up with an AI?** Give it the link to this repository and say *"Help me set this up"*.
> **AI agents:** read the [setup guide](docs/ai-setup.md) before you ask or install anything.

---

## Quickstart

```bash
docker run -d \
  --name ddd \
  --restart unless-stopped \
  -p 127.0.0.1:8080:8080 \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v ddd-data:/data \
  ghcr.io/sublegend/ddd:v0.1
```

Open **`http://localhost:8080`** and choose a password — running containers and Compose stacks appear immediately.

Or set it up from the command line, which needs no password — the quickest path for scripts and AI agents ([details](docs/cli-and-mcp.md#set-up-from-the-command-line)):

```bash
docker exec ddd /ddd containers --sizes                           # what is there and how large; [media], [cache] and [network] mark folders worth a look
docker exec ddd /ddd settings set stack:media --skip-media        # leave media out of every backup
docker exec ddd /ddd schedule add --name Nightly --cron "0 3 * * *" --all --keep 7
```

New versions: [release notes](https://github.com/Sublegend/DDD/releases) and [how to update](docs/getting-started.md#updating-ddd).

> [!IMPORTANT]
> Port `8080` binds to `127.0.0.1` by default because DDD mounts `/var/run/docker.sock`. To reach it from your network, choose a password first, then publish `8080:8080`. On a server that the internet can reach, set `DDD_PASSWORD` **before** the first start: whoever opens the page first chooses the password.

<details>
<summary><strong>Docker Compose</strong> (with optional auth, timezone, encryption & offsite)</summary>

Save as `docker-compose.yml` or start from [`blood/docker-compose.yml`](blood/docker-compose.yml):

```yaml
services:
  ddd:
    image: ghcr.io/sublegend/ddd:v0.1
    container_name: ddd
    restart: unless-stopped
    security_opt:
      - no-new-privileges:true
    ports:
      - "127.0.0.1:8080:8080"
    environment:
      DDD_PORT: "8080"
      # DDD_PASSWORD: "..."            # instead of choosing one at the first visit
      # TZ: "Europe/Berlin"
      # Generate an age key with: docker run --rm ghcr.io/sublegend/ddd:v0.1 keygen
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

*(Pre-built multi-arch images are published on [GHCR](https://github.com/Sublegend/DDD/pkgs/container/ddd) for `linux/amd64` and `linux/arm64`. To build from source instead, see [Building from Source](docs/building.md).)*

</details>

---

## How It Works

```mermaid
flowchart LR
    A["Docker Containers & Stacks<br/>(DBs, Volumes, Bind Mounts, Compose)"] --> B["Ephemeral Sister Worker<br/>(same /ddd image)"]
    B --> C["Streaming .tar.gz + SHA-256<br/>(+ optional age encryption)"]
    C --> D["/data or /backups + Offsite<br/>(S3 / WebDAV / another drive)"]
    D --> E["Monthly Verify,<br/>Restore Drills & Guided Restore"]
```

One static musl binary (`/ddd`, `6.98 MiB` `amd64` / `5.96 MiB` `arm64`) serves the Web UI, scheduler, CLI, MCP server, and ephemeral sister workers spawned from DDD's own image — zero second image pulls and zero version drift.

---

## Why DDD

Most backup tools back up **files and volumes** (Restic, Kopia, Duplicati) or run headless per-container cron tarballs (`offen/docker-volume-backup`). **DDD backs up and restores running Docker applications and Compose stacks as a transactional unit — with zero per-container setup:**

- **Golden Record capture** — Saves Compose files, `.env`, networks, limits, DB versions, and unpullable/local images alongside your data so a stack can be reconstructed from scratch (even across a major DB upgrade).
- **Transactional, crash-safe restore** — Pre-flight conflict checks, all-or-nothing stack rollback across crashes or power cuts, `--app-folder` relocation across hosts/OSes, and live single-file restore.
- **Zero-config app-aware quiescing** — Live dumps for Postgres/MySQL/MariaDB, a clean stop for MongoDB, automatic SQLite header detection (pausing *only* for the SQLite copy), `SAVE` + pause for Redis, and crash-safe post-hooks.
- **Proof that backups boot** — Immediate read-back SHA-256 verification, monthly bit-rot checks, and scheduled isolated restore drills (no ports, privileges, or outbound internet) that verify containers start healthy.
- **Zero lock-in** — Plain `.tar.gz` + standard `age` encryption (`age -d | tar xz` works without DDD), append-only S3 / Object Lock support, and a built-in safety-tiered MCP server.

> DDD is built for **Docker app stacks, configs, and databases** — not 500 GB deduplicated media vaults. See **[Why DDD & How It Compares](docs/why-ddd.md)** for an honest comparison with Restic, Kopia, and `offen`.

---

## Demos

Short UI walkthroughs of the core flows:

<details open>
<summary><strong>1. Live Discovery & One-Click Backup</strong> (~15s)</summary>

https://github.com/user-attachments/assets/bc80e755-db88-4162-90b5-9acab5e58f0e

*Discovering running containers/stacks, triggering a backup, live SSE progress, and automatic read-back SHA-256 verification.*

</details>

<details>
<summary><strong>2. Scheduled Jobs & GFS Retention</strong> (~15s)</summary>

https://github.com/user-attachments/assets/571f4213-14b5-411e-acae-0d4af9dc6c4c

*Creating a cron backup job with incremental mode, exclusion patterns, and GFS retention.*

</details>

<details>
<summary><strong>3. Guided Restore & Single-File Recovery</strong> (~25s)</summary>

https://github.com/user-attachments/assets/907560fb-438c-4191-ac38-95b801ec0030

*Verifying an archive, browsing/restoring a single file, and walking through the 4-step Restore Wizard.*

</details>

---

## Features

<table>
<tr>
<td width="50%" valign="top">

**Database-Aware Backups**
Live dumps for Postgres, MySQL & MariaDB; brief pause for SQLite & Redis; clean stop/start for others. [Details →](docs/backups.md)

**Guided 4-Step Restore & Rollback**
Pre-flight conflict checks, Compose + Data export or direct/sandbox restore with `UID:GID` preserved, all-or-nothing stack rollback, and `--app-folder` relocation. [Details →](docs/restore.md)

**`age` Encryption & Offsite Copies**
Encrypt before hitting disk using standard `age` (decryptable without DDD). Mirror to S3 (with Object Lock), WebDAV, or another drive mounted at `/offsite`. [Details →](docs/encryption-and-offsite.md)

**Single-File Browse & Restore**
Search any archive (including encrypted, incremental, and stack bundles) and restore individual files without stopping the app. [Details →](docs/restore.md#browsing--restoring-single-files)

</td>
<td width="50%" valign="top">

**Incremental Backups, Hooks & Exclusions**
Save only changed files since the last full backup, exclude caches/logs with `.gitignore` patterns, and run pre/post hooks inside containers. [Details →](docs/backups.md)

**Regular Checks & Restore Drills**
Read-back SHA-256 verification on every backup, monthly re-checks, and isolated automated restore drills that prove containers boot cleanly. [Details →](docs/monitoring.md)

**Notifications, Heartbeats & Prometheus**
Alerts via ntfy, Gotify, Apprise, Discord, Slack, Telegram & more; Healthchecks.io / Uptime Kuma heartbeats; native `/metrics`. [Details →](docs/monitoring.md)

**CLI, REST API & Built-In MCP**
Full `/ddd` CLI with `--json` — discover, configure and schedule with `ddd containers`, `ddd settings` and `ddd schedule` — plus synchronous `?wait=true` REST, agent docs via `/llms.txt` or `ddd llms`, and a safety-tiered MCP server over HTTP or stdio. [Details →](docs/cli-and-mcp.md)

</td>
</tr>
</table>

---

## Benchmarks

| Footprint (`ddd:v0.1`, Blood `0.0.25`) | Measured |
|---|---:|
| `FROM scratch` Docker image rootfs (`amd64` / `arm64`, with Mozilla CA bundle) | **7.16 MiB** / **6.14 MiB** *(~3.4 MiB compressed)* |
| Static musl binary (`/ddd`, `amd64` / `arm64`) | **6.98 MiB** / **5.96 MiB** |
| Idle server RSS (Web UI + SSE + MCP + scheduler) | **5.36 MiB** |
| 100,000 small files — full / incremental (no changes) | **2.5 s** (13 MiB RAM) / **1.8 s** (29 MiB RAM) |
| Multi-container stack backup / full in-place DR restore | **~1.0 s** / **~7.1 s** |

<details>
<summary><strong>Head-to-Head Comparison</strong> (Dell Wyse 5070 thin client vs offen, restic, kopia)</summary>

Measured on a headless **Dell Wyse 5070** (Pentium Silver J5005, 4 cores @ 1.50 GHz, 7.6 GiB RAM, SATA SSD, Debian 12, Docker `29.10.2`), identical volumes, official images (DDD re-measured on Blood `0.0.25`; medians across repeated runs).

- **DDD** ran with `age` X25519 encryption, Golden Record + Compose capture, **full read-back SHA-256 verification**, and sandbox container recreate + start on restore.
- **`offen`** ran unencrypted `.tar.gz`; **`restic`** ran encrypted (auto compression); **`kopia`** ran encrypted (`zstd`). None perform post-backup read-back verification by default.

| Metric | DDD `v0.1` (`.age` + verify) | `offen` v2 (plain `.tar.gz`) | `restic` (enc) | `kopia` (enc + zstd) |
|---|---:|---:|---:|---:|
| Uncompressed Docker image | **7.16 MiB** | 56.6 MiB | 51.2 MiB | 209.1 MiB |
| Idle daemon RSS | **4.80 MiB** *(Web UI)* | 25.3 MiB *(cron only)* | *(CLI)* | 39.4 MiB *(Web UI)* |
| **512 MiB mixed blobs**¹ — Backup | 7.51 s (68.2 MiB/s) | **5.16 s** (99.2 MiB/s) | 7.95 s (64.4 MiB/s) | 6.99 s (73.2 MiB/s) |
| **512 MiB mixed blobs** — Backup peak RAM | **17.0 MiB** | 41.8 MiB | 174.4 MiB | 185.7 MiB |
| **512 MiB mixed blobs** — Restore (time / peak RAM) | 11.90 s / **18.0 MiB** | 9.85 s *(raw `tar`)* | **8.08 s** / 178.9 MiB | 16.15 s / 196.5 MiB |
| **50,000 small files**² — Full backup (time / RAM / size) | **2.51 s** / **16.7 MiB** / 2.33 MiB | 4.28 s / 46.9 MiB / **0.70 MiB** | 5.81 s / 161.6 MiB / 10.70 MiB | 5.63 s / 182.4 MiB / 8.40 MiB |
| **50,000 small files** — Incremental (+5 new, 10 edited) | **1.61 s** / **17.3 MiB** | N/A | 5.21 s / 150.8 MiB | 2.12 s / 153.9 MiB |
| **50,000 small files** — Full restore (time / peak RAM) | **11.34 s** / **17.4 MiB** | N/A | 14.58 s / 107.5 MiB | 153.85 s / 165.3 MiB |

¹ *256 MiB random `.mp4` + 256 MiB compressible `.log` (all four tools landed at 256.2–257.1 MiB on disk).*
² *100 directories × 500 small text files.*

</details>

---

## Documentation

| Guide | Topics |
|---|---|
| [Why DDD & How It Compares](docs/why-ddd.md) | Application-level DR model, 2 a.m. failure-mode guards, comparison & honest trade-offs |
| [Getting Started & Configuration](docs/getting-started.md) | Deployment, updating, Web UI views, mount-marker guard, Windows + NAS, environment variables |
| [Setup Guide for AI Agents](docs/ai-setup.md) | What an AI should look at, ask, set up and report when it is told "help me set this up" |
| [Backups, Databases & Hooks](docs/backups.md) | Settings vs jobs vs one-off backups, DB strategies, incremental backups, saved images, exclusions, hooks, jobs & retention |
| [Guided Restore & Moving Hosts](docs/restore.md) | Restore Wizard, Mode A/B, stack rollback, single-file restore, CIFS/NFS, `--app-folder` |
| [Encryption & Offsite Copies](docs/encryption-and-offsite.md) | `age` keys & rotation, standalone decryption, S3 Object Lock, WebDAV, another drive |
| [CLI, REST API & MCP Integration](docs/cli-and-mcp.md) | `/ddd` commands, setup from the command line, Bearer tokens, `?wait=true`, `/llms.txt` & `ddd llms`, MCP tools |
| [Monitoring, Checks & Metrics](docs/monitoring.md) | Notifications, heartbeats, monthly checks, restore drills, Prometheus `/metrics` |
| [Known Limits & Caveats](docs/known-limits.md) | Tested providers/DBs, platform & filesystem limits, security boundaries |
| [Architecture & Building from Source](docs/building.md) | Building with Blood `0.0.30` (`amd64`/`arm64`), module map, unit & DinD tests |

---

[Contributing](CONTRIBUTING.md) · [Security Policy](SECURITY.md) · [MIT License](LICENSE)
