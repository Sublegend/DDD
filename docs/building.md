[← Back to README](../README.md) · [All Docs](README.md)

# Architecture & Building from Source

> [!NOTE]
> DDD `v0.1` is written in pure [Blood](https://github.com/anomalyco/blood) (`0.0.30`), an **early pre-alpha** compiler/runtime. See [CONTRIBUTING.md](../CONTRIBUTING.md) for contributor guidelines and PR expectations.

## Architecture Overview

DDD compiles to a single static musl binary (`/ddd`) packaged directly `FROM scratch` alongside Mozilla's CA bundle (`blood/ca-certificates.crt`). The same binary acts as:

- **`/ddd serve`** — HTTP/1.1 + SSE server, embedded dark-mode Web UI (`web_ui.blood`), REST API, Prometheus `/metrics`, MCP JSON-RPC 2.0 server, cron/interval scheduler, retention pruner, regular check/drill runner, and offsite replicator.
- **`/ddd worker backup|restore|files|verify`** — Ephemeral sister container spawned from DDD's own image so workers never require a second image pull or drift in version.
- **`/ddd mcp`** — Stdio MCP server (communicating schedule edits to the running server via `.ddd/asks/` in the data folder).
- **`/ddd backup|stack|list|verify|restore|containers|settings|schedule|config|health|llms|version|keygen`** — Standalone CLI commands.

### Source Modules (`blood/src/`)

| Area | Modules |
|---|---|
| Entry & CLI | `main.blood`, `cli.blood`, `version.blood` |
| HTTP, UI & MCP | `server.blood`, `auth.blood`, `web_ui.blood`, `mcp.blood`, `metrics.blood` |
| Docker & POSIX | `docker_api.blood`, `posix.blood`, `storage.blood`, `mount_guard.blood` |
| Archive & Worker | `tar_gzip.blood`, `worker.blood`, `browse.blood`, `patterns.blood`, `changes.blood`, `crypt.blood` |
| Backup & Orchestration | `orchestrator.blood`, `golden_record.blood`, `databases.blood`, `images.blood`, `hooks.blood` |
| Restore & Relocation | `restore.blood`, `folders.blood`, `moving.blood`, `netdrives.blood` |
| State, Config & Care | `state.blood`, `config.blood`, `zones.blood`, `care.blood`, `notify.blood` |
| Offsite & Outbound TLS | `outbound.blood`, `offsite.blood`, `webdav.blood`, `folder_offsite.blood` |
| Tests | `tests.blood` |

---

## Prerequisites

- **Linux** (WSL2 works well — `blood/build.sh` copies sources onto native Linux ext4 at `/tmp/blood-ddd-v01` for fast incremental builds)
- **[Blood `0.0.30`](https://github.com/anomalyco/blood)** (`blood toolchain install 0.0.30`)
- `clang` (18 or newer for `arm64`), `ld.lld`, `git`, `curl`, `python3`, `tar` (with `xz`)
- **Docker** (with BuildKit) for building the container image and running drills

---

## Compiling & Building the Image

```bash
# Typecheck and ownership verification
bash blood/build.sh check

# Run all Blood unit tests (must run as a non-root user)
bash blood/build.sh test

# Compile static musl binary for amd64 -> blood/bin/amd64/ddd
bash blood/build.sh build

# Compile static musl binary for 64-bit ARM -> blood/bin/arm64/ddd
bash blood/build.sh build-arm64

# Run check + test + both amd64 and arm64 builds
bash blood/build.sh all
```

The first `amd64` or `arm64` build automatically downloads the pinned Debian musl/libgcc sysroot `.deb` packages and verifies their SHA-256 hashes (override paths or release version with `BLOOD`, `BLOOD_CC`, `BLOOD_MUSL_SYSROOT`, `DDD_BUILD_DIR`, or `DDD_VERSION` — see comments at the top of [`blood/build.sh`](../blood/build.sh)).

### Building the `FROM scratch` Docker Image

```bash
# For your current host architecture
docker build -t ddd:v0.1 -f blood/Dockerfile blood

# Multi-arch (linux/amd64 + linux/arm64; requires Docker containerd image store or --push)
docker buildx build --platform linux/amd64,linux/arm64 -t ddd:v0.1 -f blood/Dockerfile blood
```

---

## End-to-End Test Suites (`blood/drill/`)

Build a test image tagged `ddd:drill`, then run the external Docker-in-Docker suites:

```bash
docker build -t ddd:drill -f blood/Dockerfile blood

# Full backup & restore on throwaway Docker hosts
python blood/drill/restore_drill.py up
python blood/drill/restore_drill.py run
python blood/drill/restore_drill.py down

# Security checks (auth, CSRF, Zip-Slip, Slowloris, forbidden paths)
python blood/drill/attack_checks.py

# Chaos & crash-recovery checks (killing DDD/workers mid-flight)
python blood/drill/chaos_checks.py

# Edge cases (full disk, missing drive, key rotation, MySQL 8, MariaDB 11, ARM)
python blood/drill/edge_checks.py

# Web UI end-to-end checks in a real browser
node blood/drill/ui_e2e.mjs
```

### Updating CA Certificates

`blood/ca-certificates.crt` is Mozilla's trusted CA bundle from `https://curl.se/docs/caextract.html`. When refreshing it, verify the downloaded file's SHA-256 against Mozilla/curl's published checksum.

---

[← Previous: Known Limits & Caveats](known-limits.md) · [All Docs](README.md)
